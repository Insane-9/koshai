"""Inbound webhooks: verify first, parse second, record once.

Order of operations for every delivery:

1. Required headers present; timestamp inside the window (Stripe, custom) — before any DB work.
2. Resolve the tenant from the connector id (narrow SECURITY DEFINER lookup), decrypt the
   signing secret, **verify the HMAC over the raw bytes**. A bad signature is recorded as a
   security event and refused; the body is never parsed.
3. Parse JSON. In ONE transaction, under an advisory lock on (connector, event id): if the event
   id was seen, answer "duplicate"; otherwise apply the effect (``commerce.record_receipt``,
   itself idempotent per provider payment) and insert the event row. Effect and de-duplication
   commit together or not at all.
4. Object state (payment authorised → captured → refunded) only moves forward, so an older
   event arriving late is recorded as ``stale`` and changes nothing.

Formats:
* custom:   ``X-Kosh-Timestamp: <unix>`` and ``X-Kosh-Signature: sha256=<hex HMAC-SHA256(secret, "<ts>." + body)>``
* Razorpay: ``X-Razorpay-Signature: <hex HMAC-SHA256(secret, body)>``, ``X-Razorpay-Event-Id`` (de-dup id).
            No signed timestamp header exists, so the signed body's ``created_at`` must be within
            ``RAZORPAY_MAX_AGE`` (Razorpay retries for up to 24 hours).
* Stripe:   ``Stripe-Signature: t=<unix>,v1=<hex HMAC-SHA256(secret, "<t>." + body)>[,v1=...]``, 5-minute tolerance.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from koshai.core import oauth
from koshai.core.clock import today_ist
from koshai.core.container import Container
from koshai.core.db import J, Tx
from koshai.core.errors import AppError, Forbidden, Invalid, RateLimited
from koshai.modules.connectors import channels, service

WINDOW_SECONDS = 300
RAZORPAY_MAX_AGE = 25 * 3600
RATE_PER_MINUTE = 600
MAX_BODY_BYTES = 1024 * 1024
IST = timezone(timedelta(hours=5, minutes=30))


class Rejected(Forbidden):
    code = "webhook_rejected"


@dataclass(slots=True)
class Normalized:
    event_id: str
    event_type: str
    created_at: datetime | None = None
    object_type: str | None = None
    object_id: str | None = None
    state: str | None = None
    rank: int = -1
    action: str = "ignore"  # 'receipt' | 'review' | 'state' | 'ignore' | 'forward'
    amount_minor: int | None = None
    fee_minor: int = 0
    currency: str | None = None
    invoice_ref: str | None = None
    customer_ref: str | None = None
    summary: dict[str, Any] = field(default_factory=dict)
    item: channels.Item | None = None  # what goes on the transaction list


# ---------------------------------------------------------------------------------------
# Signatures (pure)
# ---------------------------------------------------------------------------------------
def _hex(secret: str, message: bytes) -> str:
    return hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


def check_timestamp(ts: int, now: float, window: int = WINDOW_SECONDS) -> None:
    if abs(int(now) - ts) > window:
        raise Rejected("Timestamp outside the replay window.", code="webhook_stale")


def parse_timestamp(value: str | None) -> int:
    if not value or not value.strip().isdigit():
        raise Rejected("Missing or malformed timestamp.", code="webhook_unsigned")
    return int(value.strip())


def verify_custom(secret: str, raw: bytes, signature: str, ts: int) -> None:
    provided = signature.strip().removeprefix("sha256=")
    if not hmac.compare_digest(_hex(secret, f"{ts}.".encode() + raw), provided):
        raise Rejected("Invalid signature.")


def verify_razorpay(secret: str, raw: bytes, signature: str) -> None:
    if not hmac.compare_digest(_hex(secret, raw), signature.strip()):
        raise Rejected("Invalid signature.")


def parse_stripe_header(header: str) -> tuple[int, list[str]]:
    ts: int | None = None
    sigs: list[str] = []
    for item in header.split(","):
        key, _, value = item.strip().partition("=")
        if key == "t" and value.isdigit():
            ts = int(value)
        elif key == "v1" and value:
            sigs.append(value)
    if ts is None or not sigs:
        raise Rejected("Malformed Stripe-Signature header.", code="webhook_unsigned")
    return ts, sigs


def verify_stripe(secret: str, raw: bytes, ts: int, sigs: list[str]) -> None:
    expected = _hex(secret, f"{ts}.".encode() + raw)
    if not any(hmac.compare_digest(expected, s) for s in sigs):
        raise Rejected("Invalid signature.")


# ---------------------------------------------------------------------------------------
# Normalisers (pure; input already authenticated)
# ---------------------------------------------------------------------------------------
def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _when(value: Any) -> datetime | None:
    stamp = _int(value)
    return datetime.fromtimestamp(stamp, tz=UTC) if stamp is not None else None


def refs(meta: Any) -> tuple[str | None, str | None]:
    if not isinstance(meta, dict):
        return None, None
    inv, cust = meta.get("koshai_invoice_id"), meta.get("koshai_customer_id")
    return (str(inv)[:64] if inv else None), (str(cust)[:64] if cust else None)


_RAZORPAY_PAYMENT = {"payment.authorized": ("authorized", 1, "state"), "payment.failed": ("failed", 2, "state"),
                     "payment.captured": ("captured", 3, "receipt"), "order.paid": ("captured", 3, "receipt")}
_STRIPE_PI = {"payment_intent.created": ("created", 0, "state"), "payment_intent.processing": ("processing", 1, "state"),
              "payment_intent.payment_failed": ("failed", 2, "state"),
              "payment_intent.succeeded": ("captured", 3, "receipt"), "charge.succeeded": ("captured", 3, "receipt"),
              "charge.refunded": ("refunded", 4, "review")}


def normalize_razorpay(payload: dict[str, Any], event_id: str) -> Normalized:
    event = str(payload.get("event") or "unknown")[:120]
    out = Normalized(event_id=event_id, event_type=event, created_at=_when(payload.get("created_at")))
    body = payload.get("payload") if isinstance(payload.get("payload"), dict) else {}
    if event in _RAZORPAY_PAYMENT:
        entity = ((body.get("payment") or {}).get("entity")) if isinstance(body.get("payment"), dict) else None
        if not isinstance(entity, dict) or not entity.get("id"):
            out.action = "review"
            out.summary = {"problem": "payment entity missing"}
            return out
        state, rank, action = _RAZORPAY_PAYMENT[event]
        out.object_type, out.object_id, out.state, out.rank, out.action = "payment", str(entity["id"])[:200], state, rank, action
        out.amount_minor = _int(entity.get("amount"))
        out.fee_minor = _int(entity.get("fee")) or 0
        out.currency = str(entity.get("currency") or "INR").upper()[:3]
        out.invoice_ref, out.customer_ref = refs(entity.get("notes"))
        out.created_at = _when(entity.get("created_at")) or out.created_at
        if out.amount_minor is not None:
            from koshai.modules.connectors import razorpay

            out.item = razorpay.payment_item({**entity, "status": state})
    elif event.startswith("refund.") or event.startswith("payment.dispute."):
        kind = "refund" if event.startswith("refund.") else "dispute"
        entity = ((body.get(kind) or {}).get("entity")) if isinstance(body.get(kind), dict) else None
        out.object_type, out.action, out.rank = kind, "review", 4
        out.state = event.split(".")[-1][:40]
        if isinstance(entity, dict):
            out.object_id = str(entity.get("id") or "")[:200] or None
            out.amount_minor = _int(entity.get("amount"))
            out.currency = str(entity.get("currency") or "INR").upper()[:3]
            if kind == "refund" and out.object_id:
                from koshai.modules.connectors import razorpay

                out.item = razorpay.refund_item(entity)
    out.summary = {"event": event, "object_id": out.object_id, "state": out.state, "amount_minor": out.amount_minor,
                   "currency": out.currency, "has_invoice_ref": bool(out.invoice_ref),
                   "has_customer_ref": bool(out.customer_ref)}
    return out


def normalize_stripe(payload: dict[str, Any]) -> Normalized:
    event = str(payload.get("type") or "unknown")[:120]
    event_id = str(payload.get("id") or "")[:200]
    if not event_id:
        raise Invalid("Stripe event has no id.", code="webhook_invalid")
    out = Normalized(event_id=event_id, event_type=event, created_at=_when(payload.get("created")))
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    obj = data.get("object") if isinstance(data.get("object"), dict) else {}
    if event in _STRIPE_PI:
        state, rank, action = _STRIPE_PI[event]
        if event.startswith("charge."):
            pi = obj.get("payment_intent") or obj.get("id")
            amount = _int(obj.get("amount_captured")) if obj.get("amount_captured") is not None else _int(obj.get("amount"))
        else:
            pi = obj.get("id")
            amount = _int(obj.get("amount_received")) if action == "receipt" else _int(obj.get("amount"))
        if not pi:
            out.action, out.summary = "review", {"problem": "payment id missing"}
            return out
        out.object_type, out.object_id, out.state, out.rank, out.action = "payment", str(pi)[:200], state, rank, action
        out.amount_minor = amount
        out.currency = str(obj.get("currency") or "").upper()[:3] or None
        out.invoice_ref, out.customer_ref = refs(obj.get("metadata"))
        if amount is not None and event != "charge.refunded":
            out.item = channels.Item(
                kind="payment", external_id=str(pi)[:200], status=state, final=state == "captured", amount_minor=amount,
                currency=out.currency or "INR", reference=str(obj.get("description") or "")[:200] or None,
                occurred_at=_when(obj.get("created")) or out.created_at or datetime.now(UTC))
    elif event.startswith(("refund.", "charge.dispute.")):
        out.object_type, out.action, out.rank = "refund" if event.startswith("refund.") else "dispute", "review", 4
        out.object_id, out.state = str(obj.get("id") or "")[:200] or None, event.split(".")[-1][:40]
        out.amount_minor = _int(obj.get("amount"))
        out.currency = str(obj.get("currency") or "").upper()[:3] or None
        if event.startswith("refund.") and out.object_id and out.amount_minor is not None:
            state = str(obj.get("status") or "pending")
            out.item = channels.Item(
                kind="refund", external_id=out.object_id, status=state, final=state == "succeeded",
                amount_minor=out.amount_minor, currency=out.currency or "INR", occurred_at=out.created_at or datetime.now(UTC),
                parent_ref=str(obj.get("payment_intent") or "")[:200] or None)
    out.summary = {"event": event, "object_id": out.object_id, "state": out.state, "amount_minor": out.amount_minor,
                   "currency": out.currency, "has_invoice_ref": bool(out.invoice_ref),
                   "has_customer_ref": bool(out.customer_ref), "livemode": bool(payload.get("livemode"))}
    return out


class TransactionIn(BaseModel):
    """What any system can send about one transaction: ``{"id": "evt-1", "transaction": {…}}``."""

    id: str = Field(min_length=1, max_length=180)
    kind: Literal["payment", "debit", "refund", "settlement"] = "payment"
    amount_minor: int = Field(gt=0, le=10**15, description="Paise, or the smallest unit of the currency")
    fee_minor: int = Field(default=0, ge=0, le=10**15)
    currency: str = Field(default="INR", pattern=r"^[A-Z]{3}$")
    status: Literal["pending", "failed", "settled"] = "settled"
    reference: str | None = Field(default=None, max_length=300)
    utr: str | None = Field(default=None, max_length=60)
    occurred_at: datetime | None = None


def normalize_custom(payload: dict[str, Any], raw: bytes) -> Normalized:
    event_id = str(payload.get("id") or payload.get("event_id") or hashlib.sha256(raw).hexdigest())[:200]
    event = str(payload.get("event") or payload.get("type") or "webhook.received")[:120]
    keys = sorted(str(k)[:40] for k in payload)[:30]
    out = Normalized(event_id=event_id, event_type=event, action="forward", summary={"event": event, "keys": keys})
    if isinstance(payload.get("transaction"), dict):
        try:
            sent = TransactionIn.model_validate(payload["transaction"])
        except ValidationError as exc:
            fields = ", ".join(sorted({str(e["loc"][0]) for e in exc.errors() if e["loc"]})) or "transaction"
            raise Invalid(f"The transaction is not valid: check {fields}.", code="transaction_invalid") from exc
        when = sent.occurred_at or datetime.now(UTC)
        out.item = channels.Item(
            kind=sent.kind, external_id=sent.id, status=sent.status, final=sent.status == "settled",
            amount_minor=sent.amount_minor, fee_minor=sent.fee_minor, currency=sent.currency, reference=sent.reference,
            utr=sent.utr, occurred_at=when if when.tzinfo else when.replace(tzinfo=IST))
        out.object_type, out.object_id = sent.kind, sent.id
        out.summary |= {"object_id": sent.id, "amount_minor": sent.amount_minor, "currency": sent.currency}
    return out


# ---------------------------------------------------------------------------------------
# Delivery
# ---------------------------------------------------------------------------------------
async def _org_for(c: Container, connector_id: uuid.UUID) -> uuid.UUID:
    async with c.db.system() as stx:
        org_id = await stx.fetch_val("SELECT app.connector_org(%(i)s)", {"i": connector_id})
    if org_id is None:
        raise Rejected("Unknown connector.")
    return org_id  # type: ignore[no-any-return]


async def _reject(c: Container, org_id: uuid.UUID, connector_id: uuid.UUID, provider: str, reason: str) -> None:
    async with c.db.tenant(org_id, actor_kind="webhook") as tx:
        await tx.execute(
            "INSERT INTO security_events (org_id, kind, severity, detail) "
            "VALUES (app.current_org(), 'webhook_rejected', 'medium', %(d)s)",
            {"d": J({"channel": provider, "connector_id": str(connector_id), "reason": reason})})


async def _secret(c: Container, org_id: uuid.UUID, connector_id: uuid.UUID, provider: str) -> str:
    async with c.db.tenant(org_id, actor_kind="webhook") as tx:
        conn = await service.load(tx, connector_id)
        if conn["provider"] != provider and not (provider == "custom_webhook" and conn["provider"] == "channel"):
            raise Rejected("This endpoint does not belong to that connector.")
        if conn["status"] == "quarantined" or await service.integrations_quarantined(tx):
            raise service.QuarantinedError("Integrations are quarantined for this workspace; retry later.")
        if conn["status"] != "active" or conn["webhook_secret_enc"] is None:
            raise Rejected("Connector is not active.", code="connector_inactive")
        secret = (await c.keyring.cipher(tx)).decrypt("connectors.webhook_secret", conn["webhook_secret_enc"])
    if not secret:
        raise Rejected("Connector has no signing secret.", code="connector_inactive")
    return secret


def _json(raw: bytes) -> dict[str, Any]:
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise Invalid("Webhook payload must be valid JSON.", code="webhook_invalid") from exc
    if not isinstance(payload, dict):
        raise Invalid("Webhook payload must be a JSON object.", code="webhook_invalid")
    return payload


async def receive(c: Container, provider: str, connector_id: uuid.UUID, raw: bytes,
                  headers: dict[str, str]) -> dict[str, Any]:
    if len(raw) > MAX_BODY_BYTES:
        raise Invalid("Webhook payload is too large.", code="webhook_too_large")
    now = time.time()
    h = {k.lower(): v for k, v in headers.items()}
    stripe_parts: tuple[int, list[str]] | None = None
    ts: int | None = None
    if provider == "custom_webhook":
        if not h.get("x-kosh-signature"):
            raise Rejected("Missing signature.", code="webhook_unsigned")
        ts = parse_timestamp(h.get("x-kosh-timestamp"))
        check_timestamp(ts, now)
    elif provider == "razorpay":
        if not h.get("x-razorpay-signature"):
            raise Rejected("Missing signature.", code="webhook_unsigned")
    elif provider == "stripe":
        stripe_parts = parse_stripe_header(h.get("stripe-signature") or "")
        check_timestamp(stripe_parts[0], now)
    else:
        raise Rejected("Unsupported provider.")
    allowed, _ = await c.limiter.hit(f"webhook:{connector_id}", RATE_PER_MINUTE, 60)
    if not allowed:
        raise RateLimited("Too many deliveries for this connector.")

    org_id = await _org_for(c, connector_id)
    secret = await _secret(c, org_id, connector_id, provider)
    try:
        if provider == "custom_webhook":
            assert ts is not None
            verify_custom(secret, raw, h["x-kosh-signature"], ts)
        elif provider == "razorpay":
            verify_razorpay(secret, raw, h["x-razorpay-signature"])
        else:
            assert stripe_parts is not None
            verify_stripe(secret, raw, *stripe_parts)
    except Rejected:
        await _reject(c, org_id, connector_id, provider, "bad_signature")
        raise

    payload = _json(raw)  # only now: the bytes are authentic
    if provider == "razorpay":
        event_id = (h.get("x-razorpay-event-id") or "").strip()[:200] or "sha256:" + hashlib.sha256(raw).hexdigest()
        event = normalize_razorpay(payload, event_id)
        created = _when(payload.get("created_at"))
        if created is None or created.timestamp() < now - RAZORPAY_MAX_AGE or created.timestamp() > now + WINDOW_SECONDS:
            await _reject(c, org_id, connector_id, provider, "stale")
            raise Rejected("Event is outside the accepted age.", code="webhook_stale")
    elif provider == "stripe":
        event = normalize_stripe(payload)
    else:
        event = normalize_custom(payload, raw)

    async with c.db.tenant(org_id, actor_kind="webhook") as tx:
        return await _apply(tx, connector_id, provider, event)


async def _apply(tx: Tx, connector_id: uuid.UUID, provider: str, event: Normalized) -> dict[str, Any]:
    await tx.lock(f"webhook:{connector_id}:{event.event_id}")
    seen = await tx.fetch_one(
        "SELECT id, status FROM inbound_webhook_events WHERE org_id = app.current_org() AND connector_id = %(c)s "
        "AND external_event_id = %(e)s", {"c": connector_id, "e": event.event_id})
    if seen is not None:
        return {"accepted": True, "duplicate": True, "external_event_id": event.event_id, "status": seen["status"]}
    conn = await service.load(tx, connector_id)
    if conn["status"] != "active":
        raise service.QuarantinedError("Connector is not accepting deliveries right now; retry later.")

    status, result, payment_id = "processed", {}, None
    stale = False
    item_id: uuid.UUID | None = None
    if event.item is not None:
        item_id = (await channels.upsert(tx, connector_id, "webhook", event.item))["id"]
    if event.object_type and event.object_id and event.state is not None:
        stale = not await _advance(tx, connector_id, event)
        result["stale_state"] = stale
    if event.action == "receipt":
        status, receipt = await receipt_for_item(tx, provider, item_id, event)
        result.update(receipt)
        payment_id = receipt.get("payment_id")
        if payment_id and event.object_id:
            await tx.execute(
                "UPDATE connector_objects SET payment_id = %(p)s WHERE org_id = app.current_org() AND connector_id = %(c)s "
                "AND object_type = %(t)s AND external_id = %(x)s",
                {"p": payment_id, "c": connector_id, "t": event.object_type, "x": event.object_id})
    elif event.action == "review":
        status = "needs_review"
    elif event.action == "state":
        status = "stale" if stale else "processed"
    elif event.action == "ignore":
        status = "ignored"

    row = await tx.fetch_one(
        "INSERT INTO inbound_webhook_events (org_id, connector_id, external_event_id, event_type, payload, status, "
        " object_type, object_id, event_created_at, payment_id, result) VALUES (app.current_org(), %(c)s, %(e)s, %(t)s, "
        " %(p)s, %(s)s, %(ot)s, %(oi)s, %(ca)s, %(pm)s, %(r)s) "
        "RETURNING id, external_event_id, event_type, status, object_type, object_id, payment_id, result, received_at",
        {"c": connector_id, "e": event.event_id, "t": event.event_type, "p": J(event.summary), "s": status,
         "ot": event.object_type, "oi": event.object_id, "ca": event.created_at, "pm": payment_id, "r": J(result)})
    assert row is not None
    await tx.audit("connectors.webhook_processed", "connector", connector_id,
                   {"provider": provider, "event_type": event.event_type, "status": status,
                    "payment_id": str(payment_id) if payment_id else None})
    await tx.emit("connector.webhook_received", {"connector_id": str(connector_id), "provider": provider,
                                                 "event_type": event.event_type, "status": status})
    return {"accepted": True, "duplicate": False, "status": status, "event": row}


async def _advance(tx: Tx, connector_id: uuid.UUID, event: Normalized) -> bool:
    """Move the provider object's state forward. False if the event is older news (out of order)."""
    current = await tx.fetch_one(
        "SELECT state_rank FROM connector_objects WHERE org_id = app.current_org() AND connector_id = %(c)s "
        "AND object_type = %(t)s AND external_id = %(x)s FOR UPDATE",
        {"c": connector_id, "t": event.object_type, "x": event.object_id})
    params = {"c": connector_id, "t": event.object_type, "x": event.object_id, "s": event.state, "r": event.rank,
              "at": event.created_at, "e": event.event_id, "a": event.amount_minor, "cur": event.currency}
    if current is None:
        await tx.execute(
            "INSERT INTO connector_objects (org_id, connector_id, object_type, external_id, state, state_rank, state_at, "
            " last_event_id, amount_minor, currency) VALUES (app.current_org(), %(c)s, %(t)s, %(x)s, %(s)s, %(r)s, %(at)s, "
            " %(e)s, %(a)s, %(cur)s)", params)
        return True
    if event.rank <= current["state_rank"]:
        return False
    await tx.execute(
        "UPDATE connector_objects SET state = %(s)s, state_rank = %(r)s, state_at = %(at)s, last_event_id = %(e)s, "
        "amount_minor = coalesce(%(a)s, amount_minor), currency = coalesce(%(cur)s, currency) "
        "WHERE org_id = app.current_org() AND connector_id = %(c)s AND object_type = %(t)s AND external_id = %(x)s",
        params)
    return True


def _uuid(value: str | None) -> uuid.UUID | None:
    if not value:
        return None
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


async def receipt_for_item(tx: Tx, provider: str, item_id: uuid.UUID | None, event: Normalized) -> tuple[str, dict[str, Any]]:
    """Record a captured payment that names its KoshAI invoice or customer, unless someone already recorded it."""
    if item_id is not None:
        known = await tx.fetch_one("SELECT payment_id, proposal_id FROM channel_items WHERE org_id = app.current_org() "
                                   "AND id = %(i)s FOR UPDATE", {"i": item_id})
        if known and known["payment_id"]:
            return "processed", {"payment_id": str(known["payment_id"])}
        if known and known["proposal_id"]:
            return "processed", {"reason": "already_recorded"}
    status, out = await _receipt(tx, provider, event)
    if item_id is not None and out.get("payment_id"):
        await channels.link_payment(tx, item_id, out["payment_id"])
    return status, out


async def _receipt(tx: Tx, provider: str, event: Normalized) -> tuple[str, dict[str, Any]]:
    """Hand a captured payment to commerce. Business refusals park the event for review (and are not retried)."""
    if event.amount_minor is None or event.amount_minor <= 0:
        return "failed", {"reason": "invalid_amount"}
    if event.currency != "INR":
        return "needs_review", {"reason": "foreign_currency_needs_rate"}
    invoice_id, customer_id = _uuid(event.invoice_ref), _uuid(event.customer_ref)
    if invoice_id is None and customer_id is None:
        return "unmatched", {"reason": "no_koshai_reference"}
    try:
        from koshai.modules.commerce import payments
    except ImportError:
        return "needs_review", {"reason": "commerce_not_installed"}
    received = (event.created_at or datetime.now(UTC)).astimezone(IST).date()
    try:
        async with tx.conn.transaction():  # savepoint: a refusal must not undo the de-dup record
            payment = await payments.record_receipt(
                tx, idempotency_key=f"{provider}:payment:{event.object_id}", amount_minor=event.amount_minor,
                received_on=received if isinstance(received, date) else today_ist(), customer_id=customer_id,
                invoice_id=invoice_id, currency="INR", fee_minor=min(event.fee_minor, event.amount_minor - 1),
                reference=(event.object_id or "")[:100], method="gateway", account="gateway_clearing", principal=None)
    except AppError as exc:
        return "unmatched", {"reason": exc.code, "message": exc.message[:200]}
    return "processed", {"payment_id": str(payment["id"]), "payment_status": payment.get("status")}


# ---------------------------------------------------------------------------------------
# Razorpay's app-wide webhook (for accounts connected by sign-in)
# ---------------------------------------------------------------------------------------
async def receive_razorpay_app(c: Container, raw: bytes, headers: dict[str, str]) -> dict[str, Any]:
    """One endpoint for every connected merchant: the signed body names the account it is about."""
    secret = c.settings.razorpay_webhook_secret
    if secret is None or not secret.get_secret_value():
        raise oauth.NotSetUp("The Razorpay app webhook is not set up on this server.")
    if len(raw) > MAX_BODY_BYTES:
        raise Invalid("Webhook payload is too large.", code="webhook_too_large")
    h = {k.lower(): v for k, v in headers.items()}
    if not h.get("x-razorpay-signature"):
        raise Rejected("Missing signature.", code="webhook_unsigned")
    verify_razorpay(secret.get_secret_value(), raw, h["x-razorpay-signature"])
    payload = _json(raw)
    now = time.time()
    created = _when(payload.get("created_at"))
    if created is None or not now - RAZORPAY_MAX_AGE <= created.timestamp() <= now + WINDOW_SECONDS:
        raise Rejected("Event is outside the accepted age.", code="webhook_stale")
    account = str(payload.get("account_id") or "")[:120]
    event_id = (h.get("x-razorpay-event-id") or "").strip()[:200] or "sha256:" + hashlib.sha256(raw).hexdigest()
    async with c.db.system() as stx:
        targets = await stx.fetch_all("SELECT org_id, connector_id FROM app.connectors_for_account('razorpay', %(a)s)",
                                      {"a": account})
    delivered = 0
    for target in targets:
        async with c.db.tenant(target["org_id"], actor_kind="webhook") as tx:
            conn = await service.load(tx, target["connector_id"])
            if payload.get("event") == "account.app.authorization_revoked":
                await tx.execute(
                    "UPDATE connectors SET credentials_enc = NULL, status = 'needs_reauth', "
                    "last_error = 'KoshAI was disconnected in the Razorpay dashboard.' "
                    "WHERE org_id = app.current_org() AND id = %(i)s AND status = 'active'", {"i": target["connector_id"]})
                await tx.audit("connectors.razorpay_revoked", "connector", target["connector_id"], {})
                delivered += 1
                continue
            if conn["status"] == "quarantined" or await service.integrations_quarantined(tx):
                raise service.QuarantinedError("Integrations are quarantined for this workspace; retry later.")
            if conn["status"] != "active":
                continue
            await _apply(tx, target["connector_id"], "razorpay", normalize_razorpay(payload, event_id))
            delivered += 1
    return {"accepted": True, "delivered": delivered}
