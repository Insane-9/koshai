"""Razorpay: read payments, refunds and settlements through its API.

Two ways in, one importer:

* **Sign in with Razorpay** (OAuth, read-only scope). Needs this deployment to be a Razorpay Technology Partner.
* **The merchant's own API key.** Works today, with nothing to register.

The importer walks forward in seven-day windows and saves its place after each one, so an interrupted run
continues where it stopped. The last week is always read again, because payments change after they are made
(captured, refunded, settled). Everything is keyed by Razorpay's ids, so reading twice stores once.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import httpx
import structlog
from pydantic import BaseModel, Field, SecretStr, field_validator

from koshai.core import oauth
from koshai.core.container import Container
from koshai.core.db import J, Tx
from koshai.core.deps import Principal
from koshai.core.errors import AppError, Conflict, Invalid
from koshai.modules.connectors import channels, service
from koshai.modules.connectors.channels import Item

log = structlog.get_logger("connectors.razorpay")

FIRST_IMPORT_DAYS = 90
WINDOW = timedelta(days=7)
OVERLAP = timedelta(days=7)
RENEW_BEFORE_SECONDS = 7 * 86400  # tokens last about 90 days
BUDGET_SECONDS = 40.0  # one run; a longer import continues in the next job
MAX_PAGES = 50
SYNC_JOB = "connectors.razorpay_sync"
FIELD = "connectors.credentials"
IST = timezone(timedelta(hours=5, minutes=30))
_PAYMENT_FINAL = {"captured", "refunded"}


class KeyIn(BaseModel):
    display_name: str = Field(default="Razorpay", min_length=1, max_length=120)
    key_id: str = Field(min_length=10, max_length=60)
    key_secret: SecretStr = Field(min_length=8, max_length=200)

    @field_validator("key_id")
    @classmethod
    def _shape(cls, value: str) -> str:
        value = value.strip()
        if not re.fullmatch(r"rzp_(live|test)_[A-Za-z0-9]+", value):
            raise ValueError("A Razorpay key ID starts with rzp_live_ or rzp_test_.")
        return value


# ---------------------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------------------
class Api:
    def __init__(self, base_url: str, creds: dict[str, Any]) -> None:
        self._base, self._creds = base_url, creds
        self._client: httpx.AsyncClient | None = None

    async def __aenter__(self) -> Api:
        self._client = oauth.http()
        return self

    async def __aexit__(self, *_: Any) -> None:
        if self._client:
            await self._client.aclose()

    async def get(self, path: str, params: dict[str, int]) -> list[dict[str, Any]]:
        assert self._client is not None
        auth: Any = None
        headers = {}
        if self._creds["kind"] == "api_key":
            auth = httpx.BasicAuth(self._creds["key_id"], self._creds["key_secret"])
        else:
            headers["Authorization"] = f"Bearer {self._creds['access_token']}"
        try:
            response = await self._client.get(f"{self._base}/v1/{path}", params=params, headers=headers, auth=auth)
        except httpx.HTTPError as exc:
            raise oauth.Unreachable("Razorpay could not be reached. Try again in a minute.") from exc
        if response.status_code == 401:
            raise oauth.Refused("Razorpay refused the stored sign-in or key.")
        if response.status_code == 403:
            raise oauth.Refused("Razorpay does not allow this sign-in or key to read payments.")
        if response.status_code >= 400:
            raise oauth.Unreachable(f"Razorpay could not answer ({response.status_code}). Try again in a minute.")
        try:
            items = response.json().get("items")
        except (ValueError, AttributeError) as exc:
            raise oauth.Unreachable("Razorpay returned an unreadable answer.") from exc
        return [i for i in items or [] if isinstance(i, dict)]

    async def all(self, path: str, params: dict[str, int], *, count: int = 100) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for page in range(MAX_PAGES):
            items = await self.get(path, {**params, "count": count, "skip": page * count})
            out.extend(items)
            if len(items) < count:
                return out
        raise oauth.Unreachable("Razorpay returned more transactions than one run can read. Narrow the period.",
                                code="too_many_transactions")


# ---------------------------------------------------------------------------------------
# Rows (pure)
# ---------------------------------------------------------------------------------------
def _int(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _reference(entity: dict[str, Any]) -> str | None:
    """Only what helps to recognise the payment: the merchant's own description. No payer details."""
    text = str(entity.get("description") or "").strip()
    return text[:200] or None


def payment_item(e: dict[str, Any]) -> Item:
    status = str(e.get("status") or "created")
    return Item(kind="payment", external_id=str(e["id"]), status=status, final=status in _PAYMENT_FINAL,
                amount_minor=_int(e.get("amount")), fee_minor=_int(e.get("fee")), tax_minor=_int(e.get("tax")),
                currency=str(e.get("currency") or "INR").upper()[:3], method=str(e.get("method") or "") or None,
                reference=_reference(e), settlement_ref=e.get("settlement_id"),
                occurred_at=channels.from_epoch(e.get("created_at")))


def refund_item(e: dict[str, Any]) -> Item:
    status = str(e.get("status") or "pending")
    return Item(kind="refund", external_id=str(e["id"]), status=status, final=status == "processed",
                amount_minor=_int(e.get("amount")), currency=str(e.get("currency") or "INR").upper()[:3],
                parent_ref=e.get("payment_id"), occurred_at=channels.from_epoch(e.get("created_at")))


def settlement_item(e: dict[str, Any]) -> Item:
    status = str(e.get("status") or "created")
    return Item(kind="settlement", external_id=str(e["id"]), status=status, final=status == "processed",
                amount_minor=_int(e.get("amount")), fee_minor=_int(e.get("fees")), tax_minor=_int(e.get("tax")),
                utr=str(e.get("utr") or "") or None, occurred_at=channels.from_epoch(e.get("created_at")))


# ---------------------------------------------------------------------------------------
# Connecting
# ---------------------------------------------------------------------------------------
async def _save(c: Container, tx: Tx, p: Principal, *, name: str, auth_kind: str, account_ref: str, creds: dict[str, Any],
                connector_id: uuid.UUID | None = None) -> tuple[dict[str, Any], bool]:
    """Create the connection, or renew the one that already exists for this Razorpay account."""
    existing = await tx.fetch_val(
        "SELECT id FROM connectors WHERE org_id = app.current_org() AND provider = 'razorpay' AND account_ref = %(a)s",
        {"a": account_ref})
    if connector_id is not None and existing is not None and existing != connector_id:
        raise Conflict("You signed in to a different Razorpay account that is already connected.", code="wrong_account")
    target = existing or connector_id
    out: dict[str, Any]
    if target is None:
        out = await service.create_connector(c, tx, p, service.ConnectorIn(provider="razorpay", display_name=name))
        target = out["id"]
    else:
        conn = await service.load(tx, target, lock=True)
        if conn["account_ref"] not in (None, account_ref):
            raise Conflict("That is a different Razorpay account. Add it as a new connection.", code="wrong_account")
        if conn["status"] == "quarantined":
            raise Conflict("Integrations are quarantined. Release them from the trust console.", code="connector_quarantined")
    cipher = await c.keyring.cipher(tx)
    await tx.execute(
        "UPDATE connectors SET credentials_enc = %(c)s, auth_kind = %(k)s, account_ref = %(a)s, last_error = NULL, "
        "status = CASE WHEN status = 'quarantined' THEN status ELSE 'active' END "
        "WHERE org_id = app.current_org() AND id = %(i)s",
        {"c": cipher.encrypt(FIELD, json.dumps(creds)), "k": auth_kind, "a": account_ref, "i": target})
    await tx.audit("connectors.razorpay_connected", "connector", target, {"auth": auth_kind, "renewed": existing is not None})
    await tx.enqueue(SYNC_JOB, {"connector_id": str(target)}, dedupe_key=str(target), max_attempts=3)
    fresh = await service.get_connector(tx, target)
    if existing is None and connector_id is None and out.get("webhook_secret") and auth_kind == "api_key":
        fresh["webhook_secret"] = out["webhook_secret"]  # shown once; optional, for instant updates
    return fresh, existing is not None or connector_id is not None


async def connect_key(c: Container, p: Principal, body: KeyIn) -> dict[str, Any]:
    creds = {"kind": "api_key", "key_id": body.key_id, "key_secret": body.key_secret.get_secret_value()}
    async with Api(c.settings.razorpay_api_url, creds) as api:
        try:
            await api.get("payments", {"count": 1})
        except oauth.Refused as exc:
            raise Invalid("Razorpay did not accept this key. Check the key ID and secret.", code="key_refused") from exc
    async with scope(c, p) as tx:
        out, _ = await _save(c, tx, p, name=body.display_name.strip() or "Razorpay", auth_kind="api_key",
                             account_ref=body.key_id, creds=creds)
    return out


async def connect_oauth(c: Container, p: Principal, tokens: oauth.Tokens, *, name: str | None,
                        connector_id: uuid.UUID | None) -> dict[str, Any]:
    if not tokens.account_id:
        raise oauth.Refused("Razorpay did not say which account was connected. Please try again.")
    async with scope(c, p) as tx:
        out, renewed = await _save(c, tx, p, name=name or "Razorpay", auth_kind="oauth", account_ref=tokens.account_id,
                                   creds={"kind": "oauth", **tokens.dump()}, connector_id=connector_id)
    return {"kind": "channel", "id": out["id"], "name": out["display_name"], "renewed": renewed}


def scope(c: Container, p: Principal) -> Any:
    assert p.org_id is not None
    return c.db.tenant(p.org_id, p.user_id, actor_kind=p.actor_kind, request_id=p.request_id, request_ip=p.ip,
                       session_id=p.session_id)


async def disconnect(c: Container, p: Principal, connector_id: uuid.UUID) -> dict[str, Any]:
    """Forget the sign-in (and tell Razorpay). Imported transactions stay."""
    async with scope(c, p) as tx:
        conn = await service.load(tx, connector_id, lock=True)
        creds = await service.credentials(c, tx, conn)
        await tx.execute("UPDATE connectors SET credentials_enc = NULL, webhook_secret_enc = NULL, status = 'disabled', "
                         "last_error = NULL WHERE org_id = app.current_org() AND id = %(i)s", {"i": connector_id})
        await tx.audit("connectors.disconnected", "connector", connector_id, {"provider": conn["provider"]})
        out = await service.get_connector(tx, connector_id)
    revoked = False
    if creds and creds.get("kind") == "oauth" and oauth.is_set_up(c.settings, "razorpay"):
        revoked = await oauth.revoke(oauth.provider(c.settings, "razorpay"), oauth.Tokens.load(creds))
    return {**out, "revoked": revoked}


# ---------------------------------------------------------------------------------------
# Importing
# ---------------------------------------------------------------------------------------
async def _fresh_credentials(c: Container, org_id: uuid.UUID, connector_id: uuid.UUID) -> dict[str, Any]:
    """Stored credentials, renewed first when close to expiry. Razorpay's refresh token works once, so the
    renewal holds the row and commits on its own."""
    async with c.db.tenant(org_id) as tx:
        conn = await service.load(tx, connector_id, lock=True)
        creds = await service.credentials(c, tx, conn)
        if creds is None or "kind" not in creds:
            raise oauth.Refused("This Razorpay connection has no sign-in. Connect it again.")
        if creds["kind"] == "oauth":
            tokens = oauth.Tokens.load(creds)
            if not tokens.fresh_for(RENEW_BEFORE_SECONDS):
                tokens = await oauth.refresh(oauth.provider(c.settings, "razorpay"), tokens)
                creds = {"kind": "oauth", **tokens.dump()}
                cipher = await c.keyring.cipher(tx)
                await tx.execute("UPDATE connectors SET credentials_enc = %(c)s WHERE org_id = app.current_org() "
                                 "AND id = %(i)s", {"c": cipher.encrypt(FIELD, json.dumps(creds)), "i": connector_id})
    return creds


async def _store(tx: Tx, connector_id: uuid.UUID, entity: dict[str, Any], item: Item) -> bool:
    from koshai.modules.connectors import webhooks

    saved = await channels.upsert(tx, connector_id, "api", item)
    if item.kind == "payment" and item.final:
        invoice_ref, customer_ref = webhooks.refs(entity.get("notes"))
        if invoice_ref or customer_ref:
            await webhooks.receipt_for_item(tx, "razorpay", saved["id"], webhooks.Normalized(
                event_id=item.external_id, event_type="payment.imported", created_at=item.occurred_at,
                object_type="payment", object_id=item.external_id, amount_minor=item.amount_minor,
                fee_minor=item.fee_minor, currency=item.currency, invoice_ref=invoice_ref, customer_ref=customer_ref))
    return bool(saved["created"])


async def sync(c: Container, org_id: uuid.UUID, connector_id: uuid.UUID, *, days: int = FIRST_IMPORT_DAYS) -> dict[str, Any]:
    """Import what is new. Returns the sync run, plus ``more`` when the time budget ended before today."""
    async with c.db.tenant(org_id) as tx:
        conn = await service.load(tx, connector_id)
        if conn["status"] == "quarantined" or await service.integrations_quarantined(tx):
            raise Conflict("Integrations are quarantined.", code="connector_quarantined")
        if conn["status"] == "disabled":
            raise Conflict("This connection is turned off.", code="connector_disabled")
    checkpoint = conn["checkpoint"] or {}
    now = datetime.now(UTC)
    begin = now - timedelta(days=days)
    if checkpoint.get("until"):
        begin = datetime.fromisoformat(checkpoint["until"]) - OVERLAP
    started, stored, until, more = time.monotonic(), 0, begin, False
    try:
        creds = await _fresh_credentials(c, org_id, connector_id)
        async with Api(c.settings.razorpay_api_url, creds) as api:
            while until < now:
                if time.monotonic() - started > BUDGET_SECONDS:
                    more = True
                    break
                end = min(until + WINDOW, now)
                period = {"from": int(until.timestamp()), "to": int(end.timestamp())}
                paid = await api.all("payments", period)
                refunds = await api.all("refunds", period)
                settled = await api.all("settlements/", period)
                days_paid = {channels.from_epoch(s.get("created_at")).astimezone(IST).date() for s in settled}
                links: dict[str, tuple[str, str | None]] = {}
                for day in sorted(days_paid):
                    for line in await api.all("settlements/recon/combined",
                                              {"year": day.year, "month": day.month, "day": day.day}, count=1000):
                        if line.get("type") == "payment" and line.get("entity_id") and line.get("settlement_id"):
                            links[str(line["entity_id"])] = (str(line["settlement_id"]), line.get("settlement_utr"))
                async with c.db.tenant(org_id) as tx:
                    for kind, entities in ((payment_item, paid), (refund_item, refunds), (settlement_item, settled)):
                        for entity in entities:
                            if entity.get("id"):
                                stored += await _store(tx, connector_id, entity, kind(entity))
                    for external_id, (settlement, utr) in links.items():
                        await tx.execute(
                            "UPDATE channel_items SET settlement_ref = %(s)s, utr = coalesce(utr, %(u)s) "
                            "WHERE org_id = app.current_org() AND connector_id = %(c)s AND kind = 'payment' "
                            "AND external_id = %(x)s", {"s": settlement, "u": utr, "c": connector_id, "x": external_id})
                    await tx.execute(
                        "UPDATE connectors SET checkpoint = %(cp)s, last_sync_at = now(), last_error = NULL "
                        "WHERE org_id = app.current_org() AND id = %(i)s",
                        {"cp": J({"until": end.isoformat()}), "i": connector_id})
                until = end
    except (oauth.Refused, oauth.NotSetUp) as exc:
        return await _stopped(c, org_id, connector_id, "needs_reauth", exc, stored)
    except AppError as exc:
        return await _stopped(c, org_id, connector_id, "failed", exc, stored)
    async with c.db.tenant(org_id) as tx:
        run = await service.record_run(tx, connector_id, "completed", items=stored, checkpoint={"until": until.isoformat()})
    return {**run, "more": more}


async def _stopped(c: Container, org_id: uuid.UUID, connector_id: uuid.UUID, status: str, exc: AppError,
                   stored: int) -> dict[str, Any]:
    async with c.db.tenant(org_id) as tx:
        await tx.execute(
            "UPDATE connectors SET last_error = %(e)s, status = CASE WHEN %(r)s AND status = 'active' THEN 'needs_reauth' "
            "ELSE status END WHERE org_id = app.current_org() AND id = %(i)s",
            {"e": exc.message[:500], "r": status == "needs_reauth", "i": connector_id})
        run = await service.record_run(tx, connector_id, status, items=stored, error=exc.message[:1000])
    log.info("razorpay.sync_stopped", status=status, code=exc.code)
    return {**run, "more": False}
