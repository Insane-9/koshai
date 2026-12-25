"""Plugin registry and signed outbound webhooks.

Sandbox model: a plugin never runs inside KoshAI. Its only way *in* is a scoped API key that
goes through the normal API (so tenant RLS, permissions and rate limits all apply); its only
way *out* is the one HTTPS endpoint in its manifest, reached through :mod:`.netguard`.

Signature (documented in docs/PLUGINS.md)::

    X-Kosh-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256(secret, f"{t}.{raw body}")>
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import time
import uuid
from typing import Annotated, Any

import structlog
from pydantic import BaseModel, ConfigDict, Field

from koshai.core import jsonio
from koshai.core.container import Container
from koshai.core.db import J, Tx
from koshai.core.deps import Principal
from koshai.core.errors import Conflict, Forbidden, Invalid, NotFound
from koshai.core.permissions import PERMISSIONS
from koshai.modules.identity import service as identity
from koshai.modules.platform import netguard
from koshai.modules.platform.catalogue import (
    EVENT_NAME,
    PLUGIN_FORBIDDEN_PREFIXES,
    PLUGIN_GRANTABLE_SCOPES,
    plugin_scope_for_event,
)

log = structlog.get_logger("platform.plugins")

DELIVER_JOB = "platform.deliver_webhook"
RETRY_DELAYS: tuple[int, ...] = (30, 120, 600, 3600, 21600)  # seconds before attempts 2..6
MAX_ATTEMPTS = 6
SUSPEND_AFTER_FAILURES = 10  # consecutive failed attempts across deliveries
SIGNATURE_TOLERANCE_SECONDS = 300
SECRET_FIELD = "platform_plugins.signing_secret"  # noqa: S105 - a field name, not a secret
PUBLIC_COLUMNS = (
    "id, name, display_name, version, publisher, homepage, description, scopes, events, endpoint_url, status, "
    "suspended_reason, suspended_at, api_key_id, api_key_prefix, consecutive_failures, installed_by, installed_at, "
    "updated_at")


class Manifest(BaseModel):
    """What a plugin declares about itself. Everything it will ever be able to do is here."""

    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{1,48}[a-z0-9]$")]
    display_name: Annotated[str, Field(min_length=1, max_length=80)]
    version: Annotated[str, Field(pattern=r"^[0-9A-Za-z][0-9A-Za-z.+\-]{0,39}$")]
    publisher: Annotated[str, Field(min_length=1, max_length=120)]
    endpoint_url: Annotated[str, Field(min_length=10, max_length=500)]
    scopes: Annotated[list[str], Field(max_length=30)] = Field(default_factory=list)
    events: Annotated[list[str], Field(max_length=50)] = Field(default_factory=list)
    description: Annotated[str, Field(max_length=1000)] | None = None
    homepage: Annotated[str, Field(max_length=300, pattern=r"^https://")] | None = None


def check_manifest(manifest: Manifest) -> dict[str, Any]:
    """Static validation. Returns the consent summary shown before installing."""
    scopes = list(dict.fromkeys(manifest.scopes))
    events = list(dict.fromkeys(manifest.events))
    unknown = [s for s in scopes if s not in PERMISSIONS]
    if unknown:
        raise Invalid("The plugin asks for scopes that do not exist.", code="unknown_scope", details={"scopes": unknown})
    forbidden = [s for s in scopes if s.startswith(PLUGIN_FORBIDDEN_PREFIXES)]
    if forbidden:
        raise Forbidden("Security and membership administration is never available to plugins.",
                        code="scope_not_grantable", details={"scopes": forbidden})
    not_grantable = [s for s in scopes if s not in PLUGIN_GRANTABLE_SCOPES]
    if not_grantable:
        raise Forbidden(
            "Plugins can read and can create capture drafts for review. They cannot be granted write access.",
            code="scope_not_grantable", details={"scopes": not_grantable})
    for event in events:
        if not EVENT_NAME.fullmatch(event):
            raise Invalid(f"'{event}' is not an event type.", code="invalid_event")
        needed = plugin_scope_for_event(event)
        if needed is None:
            raise Forbidden(f"Events of type '{event}' are never delivered to plugins.", code="event_not_deliverable",
                            details={"event": event})
        if needed not in scopes:
            raise Invalid(f"Subscribing to '{event}' requires the scope '{needed}'.", code="event_outside_scopes",
                          details={"event": event, "required_scope": needed})
    try:
        netguard.parse_url(manifest.endpoint_url)
    except netguard.BlockedDestination as exc:
        raise Invalid(str(exc), code="ssrf_blocked") from exc
    return {
        "name": manifest.name, "display_name": manifest.display_name, "version": manifest.version,
        "publisher": manifest.publisher, "homepage": manifest.homepage, "endpoint_url": manifest.endpoint_url,
        "requested_scopes": [{"scope": s, "description": PERMISSIONS[s]} for s in scopes],
        "events": [{"type": e, "required_scope": plugin_scope_for_event(e)} for e in events],
    }


async def _vet_endpoint(url: str) -> None:
    try:
        await netguard.vet(url)
    except netguard.BlockedDestination as exc:
        raise Invalid(str(exc), code="ssrf_blocked") from exc


def new_signing_secret() -> str:
    return f"whsec_{secrets.token_urlsafe(32)}"


def sign(secret: str, timestamp: int, body: bytes) -> str:
    mac = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={mac}"


def verify_signature(secret: str, header: str, body: bytes, *, now: float | None = None,
                     tolerance: int = SIGNATURE_TOLERANCE_SECONDS) -> bool:
    """Reference verifier (the same algorithm plugins implement)."""
    parts = dict(p.split("=", 1) for p in header.split(",") if "=" in p)
    try:
        timestamp = int(parts.get("t", ""))
    except ValueError:
        return False
    if abs((now if now is not None else time.time()) - timestamp) > tolerance:
        return False
    expected = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, parts.get("v1", ""))


# ---------------------------------------------------------------------------------------
# Payload minimisation: ids and amounts, never free text or personal data
# ---------------------------------------------------------------------------------------

_DENY_KEY = re.compile(r"name|email|phone|mobile|pan|gstin|aadhaar|account_no|account_number|ifsc|bank|address|"
                       r"narration|memo|note|text|title|description|token|secret|password|comment|reason|body", re.I)
_SAFE_STRING = re.compile(r"[A-Za-z0-9_.:\-]{1,64}\Z")
_STRING_KEY = re.compile(r"(^|_)(id|type|kind|status|date|at|on|currency|role|source|outcome|preset|code|key|tag|for)$")


def minimal_payload(payload: Any, *, _depth: int = 0) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if not isinstance(payload, dict):
        return out
    for key, value in list(payload.items())[:60]:
        name = str(key)
        if _DENY_KEY.search(name):
            continue
        if isinstance(value, bool) or value is None or isinstance(value, int):
            out[name] = value
        elif isinstance(value, str):
            if _STRING_KEY.search(name) and _SAFE_STRING.match(value):
                out[name] = value
        elif isinstance(value, dict) and _depth < 2:
            inner = minimal_payload(value, _depth=_depth + 1)
            if inner:
                out[name] = inner
        elif isinstance(value, list) and _STRING_KEY.search(name.rstrip("s")):
            out[name] = [v for v in value[:20] if (isinstance(v, int) and not isinstance(v, bool))
                         or (isinstance(v, str) and _SAFE_STRING.match(v))]
    return out


# ---------------------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------------------


async def get_plugin(tx: Tx, plugin_id: uuid.UUID, *, lock: bool = False) -> dict[str, Any]:
    row = await tx.fetch_one(
        f"SELECT {PUBLIC_COLUMNS} FROM platform_plugins WHERE org_id = app.current_org() AND id = %(i)s "  # noqa: S608
        f"AND status <> 'uninstalled' {'FOR UPDATE' if lock else ''}", {"i": plugin_id})
    if row is None:
        raise NotFound("Plugin not found.")
    return row


async def list_plugins(tx: Tx) -> dict[str, Any]:
    rows = await tx.fetch_all(
        f"SELECT {PUBLIC_COLUMNS} FROM platform_plugins WHERE org_id = app.current_org() "  # noqa: S608
        "AND status <> 'uninstalled' ORDER BY installed_at DESC")
    return {"items": rows, "total": len(rows)}


def _session_only(p: Principal) -> None:
    if p.session_id is None or p.api_key_id is not None:
        raise Forbidden("Plugins are managed from an interactive session, not with an API key.", code="session_required")


async def _mint_key(c: Container, p: Principal, manifest_name: str, scopes: list[str]) -> dict[str, Any]:
    return await identity.create_api_key(c, p, name=f"plugin:{manifest_name}"[:80], scopes=scopes, expires_at=None)


def _tenant(c: Container, p: Principal) -> Any:
    assert p.org_id is not None
    return c.db.tenant(p.org_id, p.user_id, actor_kind=p.actor_kind, request_id=p.request_id, request_ip=p.ip,
                       session_id=p.session_id)


async def install(c: Container, p: Principal, manifest: Manifest, confirm_scopes: list[str] | None) -> dict[str, Any]:
    """Install = consent to the requested scopes + mint the key and the signing secret (both shown once)."""
    _session_only(p)
    summary = check_manifest(manifest)
    scopes = [s["scope"] for s in summary["requested_scopes"]]
    events = [e["type"] for e in summary["events"]]
    if confirm_scopes is None or sorted(set(confirm_scopes)) != sorted(scopes):
        raise Conflict("Review and confirm exactly the scopes this plugin requests.", code="scope_confirmation_required",
                       details={"requested_scopes": summary["requested_scopes"], "events": summary["events"]})
    await _vet_endpoint(manifest.endpoint_url)
    async with _tenant(c, p) as tx:
        await tx.lock("platform.plugins")
        if await tx.fetch_val("SELECT 1 FROM platform_plugins WHERE org_id = app.current_org() AND name = %(n)s "
                              "AND status <> 'uninstalled'", {"n": manifest.name}):
            raise Conflict("That plugin is already installed.", code="plugin_exists")
        key = await _mint_key(c, p, manifest.name, scopes)  # refuses scopes the installer does not hold
        try:
            secret = new_signing_secret()
            cipher = await c.keyring.cipher(tx)
            row = await tx.fetch_one(
                "INSERT INTO platform_plugins (org_id, name, display_name, version, publisher, homepage, description, "  # noqa: S608
                " manifest, scopes, events, endpoint_url, api_key_id, api_key_prefix, signing_secret_enc, installed_by) "
                "VALUES (app.current_org(), %(n)s, %(dn)s, %(v)s, %(pub)s, %(hp)s, %(desc)s, %(man)s, %(sc)s, %(ev)s, "
                f" %(url)s, %(kid)s, %(kp)s, %(sec)s, %(u)s) RETURNING {PUBLIC_COLUMNS}",
                {"n": manifest.name, "dn": manifest.display_name, "v": manifest.version, "pub": manifest.publisher,
                 "hp": manifest.homepage, "desc": manifest.description, "man": J(manifest.model_dump(mode="json")),
                 "sc": scopes, "ev": events, "url": manifest.endpoint_url, "kid": key["id"], "kp": key["prefix"],
                 "sec": cipher.encrypt(SECRET_FIELD, secret), "u": p.user_id})
            assert row is not None
            await tx.audit("platform.plugin_installed", "platform_plugin", row["id"],
                           {"name": manifest.name, "version": manifest.version, "publisher": manifest.publisher,
                            "scopes": scopes, "events": events, "endpoint_host": netguard.parse_url(manifest.endpoint_url)[0],
                            "api_key_prefix": key["prefix"]})
        except BaseException:
            await identity.revoke_api_key(c, p.org_id, key["id"])  # type: ignore[arg-type]
            raise
    return {**row, "api_key": key["key"], "signing_secret": secret,
            "notice": "Store the API key and the signing secret now. They are not shown again."}


async def _revoke_key(c: Container, org_id: Any, key_id: Any) -> None:
    if key_id is not None:
        await identity.revoke_api_key(c, org_id, key_id)


async def suspend(c: Container, tx: Tx, plugin_id: uuid.UUID, reason: str) -> dict[str, Any]:
    """Stop deliveries and revoke the key at once. Used by people, by repeated failures and by quarantine."""
    plugin = await get_plugin(tx, plugin_id, lock=True)
    if plugin["status"] == "suspended":
        return plugin
    await _revoke_key(c, tx.ctx.org_id, plugin["api_key_id"])
    row = await tx.fetch_one(
        "UPDATE platform_plugins SET status = 'suspended', suspended_reason = %(r)s, suspended_at = now() "  # noqa: S608
        f"WHERE org_id = app.current_org() AND id = %(i)s RETURNING {PUBLIC_COLUMNS}",
        {"r": reason[:300], "i": plugin_id})
    assert row is not None
    await tx.execute(
        "UPDATE platform_webhook_deliveries SET status = 'cancelled', finished_at = now(), last_error = 'plugin suspended' "
        "WHERE org_id = app.current_org() AND plugin_id = %(i)s AND status = 'pending'", {"i": plugin_id})
    await tx.execute(
        "INSERT INTO notifications (org_id, audience_permission, kind, severity, title, body, link) "
        "VALUES (app.current_org(), 'platform.plugins.manage', 'platform.plugin_suspended', 'warning', %(t)s, %(b)s, "
        " '/workflows')",
        {"t": f"Plugin {plugin['display_name']} was suspended"[:200],
         "b": f"Reason: {reason[:200]}. Its API key has been revoked and deliveries have stopped."})
    await tx.audit("platform.plugin_suspended", "platform_plugin", plugin_id, {"name": plugin["name"], "reason": reason[:300]})
    await tx.emit("platform.plugin_suspended", {"plugin_id": str(plugin_id), "reason": reason.split(":")[0][:40]})
    return row


async def suspend_all(c: Container, tx: Tx, reason: str) -> int:
    rows = await tx.fetch_all("SELECT id FROM platform_plugins WHERE org_id = app.current_org() AND status = 'active'")
    for row in rows:
        await suspend(c, tx, row["id"], reason)
    return len(rows)


async def resume(c: Container, p: Principal, plugin_id: uuid.UUID) -> dict[str, Any]:
    """Re-activate: a brand-new key (the old one stays revoked) and a clean failure counter."""
    _session_only(p)
    async with _tenant(c, p) as tx:
        plugin = await get_plugin(tx, plugin_id, lock=True)
        if plugin["status"] != "suspended":
            raise Conflict("Only a suspended plugin can be resumed.", code="not_suspended")
        await _vet_endpoint(plugin["endpoint_url"])
        key = await _mint_key(c, p, plugin["name"], list(plugin["scopes"]))
        try:
            row = await tx.fetch_one(
                "UPDATE platform_plugins SET status = 'active', suspended_reason = NULL, suspended_at = NULL, "  # noqa: S608
                " consecutive_failures = 0, api_key_id = %(k)s, api_key_prefix = %(p)s "
                f"WHERE org_id = app.current_org() AND id = %(i)s RETURNING {PUBLIC_COLUMNS}",
                {"k": key["id"], "p": key["prefix"], "i": plugin_id})
            assert row is not None
            await tx.audit("platform.plugin_resumed", "platform_plugin", plugin_id,
                           {"name": plugin["name"], "api_key_prefix": key["prefix"]})
        except BaseException:
            await identity.revoke_api_key(c, p.org_id, key["id"])  # type: ignore[arg-type]
            raise
    return {**row, "api_key": key["key"], "notice": "Store the new API key now. It is not shown again."}


async def rotate_secret(c: Container, tx: Tx, plugin_id: uuid.UUID) -> dict[str, Any]:
    plugin = await get_plugin(tx, plugin_id, lock=True)
    secret = new_signing_secret()
    cipher = await c.keyring.cipher(tx)
    await tx.execute("UPDATE platform_plugins SET signing_secret_enc = %(s)s WHERE org_id = app.current_org() AND id = %(i)s",
                     {"s": cipher.encrypt(SECRET_FIELD, secret), "i": plugin_id})
    await tx.audit("platform.plugin_secret_rotated", "platform_plugin", plugin_id, {"name": plugin["name"]})
    return {"id": plugin_id, "signing_secret": secret, "notice": "Store the signing secret now. It is not shown again."}


async def uninstall(c: Container, tx: Tx, plugin_id: uuid.UUID) -> None:
    plugin = await get_plugin(tx, plugin_id, lock=True)
    await _revoke_key(c, tx.ctx.org_id, plugin["api_key_id"])
    await tx.execute(
        "UPDATE platform_plugins SET status = 'uninstalled', signing_secret_enc = NULL, uninstalled_at = now() "
        "WHERE org_id = app.current_org() AND id = %(i)s", {"i": plugin_id})
    await tx.execute(
        "UPDATE platform_webhook_deliveries SET status = 'cancelled', finished_at = now(), last_error = 'plugin uninstalled' "
        "WHERE org_id = app.current_org() AND plugin_id = %(i)s AND status = 'pending'", {"i": plugin_id})
    await tx.audit("platform.plugin_uninstalled", "platform_plugin", plugin_id, {"name": plugin["name"]})


# ---------------------------------------------------------------------------------------
# Deliveries
# ---------------------------------------------------------------------------------------


async def _queue(tx: Tx, plugin_id: Any, *, origin: str, event_type: str, payload: dict[str, Any],
                 event_id: int | None = None, dedupe_key: str | None = None, replay_of: Any = None) -> uuid.UUID | None:
    row = await tx.fetch_one(
        "INSERT INTO platform_webhook_deliveries (org_id, plugin_id, origin, event_id, event_type, payload, dedupe_key, "
        " replay_of, max_attempts) VALUES (app.current_org(), %(p)s, %(o)s, %(e)s, %(t)s, %(pl)s, %(dk)s, %(r)s, %(m)s) "
        "ON CONFLICT DO NOTHING RETURNING id",
        {"p": plugin_id, "o": origin, "e": event_id, "t": event_type, "pl": J(payload), "dk": dedupe_key,
         "r": replay_of, "m": MAX_ATTEMPTS})
    if row is None:
        return None
    await tx.enqueue(DELIVER_JOB, {"delivery_id": str(row["id"])}, dedupe_key=f"{row['id']}:1", max_attempts=3)
    return row["id"]  # type: ignore[no-any-return]


async def fan_out_event(tx: Tx, event_id: int, event_type: str, payload: dict[str, Any]) -> int:
    """Queue one delivery per active plugin that subscribed to this event and still holds its scope."""
    needed = plugin_scope_for_event(event_type)
    if needed is None:
        return 0
    rows = await tx.fetch_all(
        "SELECT id FROM platform_plugins WHERE org_id = app.current_org() AND status = 'active' "
        "AND %(t)s = ANY (events) AND %(s)s = ANY (scopes)", {"t": event_type, "s": needed})
    queued = 0
    for row in rows:
        if await _queue(tx, row["id"], origin="event", event_type=event_type, payload=minimal_payload(payload),
                        event_id=event_id, dedupe_key=f"event:{event_id}"):
            queued += 1
    return queued


def workflow_webhook_scope(trigger_event: str) -> str | None:
    """What a plugin must hold to receive a workflow's webhook about ``trigger_event``."""
    return "platform.workflows.read" if trigger_event in ("schedule", "platform.schedule_fired") \
        else plugin_scope_for_event(trigger_event)


async def queue_workflow_delivery(tx: Tx, plugin_id: uuid.UUID, *, trigger_event: str, run_id: Any, workflow_id: Any,
                                  step_id: str, event_id: int, data: dict[str, Any]) -> uuid.UUID:
    plugin = await tx.fetch_one(
        "SELECT id, status, scopes FROM platform_plugins WHERE org_id = app.current_org() AND id = %(i)s", {"i": plugin_id})
    if plugin is None or plugin["status"] != "active":
        raise Invalid("The plugin is not installed or is suspended.", code="plugin_unavailable")
    needed = workflow_webhook_scope(trigger_event)
    if needed is None or needed not in plugin["scopes"]:
        raise Forbidden("That plugin's scopes do not cover this workflow's trigger event.", code="event_outside_scopes",
                        details={"required_scope": needed})
    payload = {"workflow_id": str(workflow_id), "run_id": str(run_id), "step_id": step_id,
               "trigger": {"event_id": event_id, "type": trigger_event}, "data": minimal_payload(data)}
    delivery = await _queue(tx, plugin_id, origin="workflow", event_type="workflow.webhook", payload=payload,
                            event_id=event_id, dedupe_key=f"run:{run_id}:{step_id}")
    if delivery is None:
        delivery = await tx.fetch_val(
            "SELECT id FROM platform_webhook_deliveries WHERE org_id = app.current_org() AND plugin_id = %(p)s "
            "AND dedupe_key = %(d)s", {"p": plugin_id, "d": f"run:{run_id}:{step_id}"})
    return delivery  # type: ignore[no-any-return]


async def queue_test(tx: Tx, plugin_id: uuid.UUID) -> dict[str, Any]:
    plugin = await get_plugin(tx, plugin_id)
    if plugin["status"] != "active":
        raise Conflict("The plugin is suspended.", code="plugin_suspended")
    delivery = await _queue(tx, plugin_id, origin="test", event_type="platform.ping", payload={"ping": True})
    await tx.audit("platform.webhook_test_queued", "platform_plugin", plugin_id, {"delivery_id": str(delivery)})
    return {"delivery_id": delivery}


async def replay(tx: Tx, delivery_id: uuid.UUID) -> dict[str, Any]:
    original = await tx.fetch_one(
        "SELECT d.*, p.status AS plugin_status FROM platform_webhook_deliveries d "
        "JOIN platform_plugins p ON p.org_id = d.org_id AND p.id = d.plugin_id "
        "WHERE d.org_id = app.current_org() AND d.id = %(i)s", {"i": delivery_id})
    if original is None:
        raise NotFound("Delivery not found.")
    if original["plugin_status"] != "active":
        raise Conflict("The plugin is not active.", code="plugin_suspended")
    if original["status"] == "pending":
        raise Conflict("That delivery is still in progress.", code="delivery_pending")
    new_id = await _queue(tx, original["plugin_id"], origin="replay", event_type=original["event_type"],
                          payload=dict(original["payload"] or {}), event_id=original["event_id"], replay_of=delivery_id)
    await tx.audit("platform.webhook_replayed", "platform_webhook_delivery", delivery_id, {"new_delivery_id": str(new_id)})
    return await get_delivery(tx, new_id)  # type: ignore[arg-type]


async def list_deliveries(tx: Tx, plugin_id: uuid.UUID, *, status: str | None, limit: int, offset: int) -> dict[str, Any]:
    await get_plugin(tx, plugin_id)
    rows = await tx.fetch_all(
        "SELECT id, plugin_id, origin, event_id, event_type, status, attempts, max_attempts, next_attempt_at, "
        " last_status_code, last_error, replay_of, created_at, finished_at, count(*) OVER () AS total "
        "FROM platform_webhook_deliveries WHERE org_id = app.current_org() AND plugin_id = %(p)s "
        "AND (%(s)s::text IS NULL OR status = %(s)s) ORDER BY created_at DESC, id LIMIT %(l)s OFFSET %(o)s",
        {"p": plugin_id, "s": status, "l": limit, "o": offset})
    total = rows[0]["total"] if rows else 0
    for row in rows:
        row.pop("total")
    return {"items": rows, "total": total}


async def get_delivery(tx: Tx, delivery_id: uuid.UUID) -> dict[str, Any]:
    row = await tx.fetch_one(
        "SELECT id, plugin_id, origin, event_id, event_type, payload, status, attempts, max_attempts, next_attempt_at, "
        " last_status_code, last_error, replay_of, created_at, finished_at FROM platform_webhook_deliveries "
        "WHERE org_id = app.current_org() AND id = %(i)s", {"i": delivery_id})
    if row is None:
        raise NotFound("Delivery not found.")
    row["attempt_log"] = await tx.fetch_all(
        "SELECT attempt_no, at, outcome, status_code, error, duration_ms, host(resolved_ip) AS resolved_ip "
        "FROM platform_webhook_attempts WHERE org_id = app.current_org() AND delivery_id = %(i)s ORDER BY attempt_no",
        {"i": delivery_id})
    return row


def build_body(delivery: dict[str, Any], org_id: Any) -> bytes:
    return jsonio.dumps({
        "id": str(delivery["id"]), "type": delivery["event_type"], "workspace_id": str(org_id),
        "created_at": delivery["created_at"].isoformat(), "event_id": delivery["event_id"],
        "data": delivery["payload"] or {},
    }, sort_keys=True)


async def deliver(c: Container, org_id: Any, delivery_id: uuid.UUID) -> str:
    """One attempt: claim → HTTP outside any transaction → record. Returns the delivery status."""
    async with c.db.tenant(org_id, actor_kind="system") as tx:
        delivery = await tx.fetch_one(
            "SELECT * FROM platform_webhook_deliveries WHERE org_id = app.current_org() AND id = %(i)s "
            "FOR UPDATE SKIP LOCKED", {"i": delivery_id})
        if delivery is None or delivery["status"] != "pending":
            return "skipped"
        if await tx.fetch_val("SELECT status FROM organizations WHERE id = app.current_org()") != "active":
            return "deferred"  # frozen workspace: nothing leaves; the resume job re-queues it
        plugin = await tx.fetch_one(
            "SELECT id, status, endpoint_url, signing_secret_enc FROM platform_plugins "
            "WHERE org_id = app.current_org() AND id = %(p)s", {"p": delivery["plugin_id"]})
        if plugin is None or plugin["status"] != "active" or plugin["signing_secret_enc"] is None:
            await tx.execute("UPDATE platform_webhook_deliveries SET status = 'cancelled', finished_at = now(), "
                             "last_error = 'plugin not active' WHERE id = %(i)s", {"i": delivery_id})
            return "cancelled"
        secret = (await c.keyring.cipher(tx)).decrypt(SECRET_FIELD, plugin["signing_secret_enc"])
        assert secret is not None
        attempt = delivery["attempts"] + 1
        await tx.execute("UPDATE platform_webhook_deliveries SET attempts = %(a)s WHERE id = %(i)s",
                         {"a": attempt, "i": delivery_id})
    body = build_body(delivery, org_id)
    result = await netguard.post(plugin["endpoint_url"], body, {
        "Content-Type": "application/json", "User-Agent": "KoshAI-Webhooks/1.0",
        "X-Kosh-Signature": sign(secret, int(time.time()), body), "X-Kosh-Delivery": str(delivery_id),
        "X-Kosh-Event": delivery["event_type"], "X-Kosh-Attempt": str(attempt)})
    del secret
    async with c.db.tenant(org_id, actor_kind="system") as tx:
        await tx.execute(
            "INSERT INTO platform_webhook_attempts (org_id, delivery_id, attempt_no, outcome, status_code, error, "
            " duration_ms, resolved_ip) VALUES (app.current_org(), %(d)s, %(n)s, %(o)s, %(s)s, %(e)s, %(ms)s, %(ip)s)",
            {"d": delivery_id, "n": attempt, "o": result.outcome, "s": result.status_code,
             "e": (result.error or "")[:500] or None, "ms": result.duration_ms, "ip": result.ip})
        if result.ok:
            await tx.execute(
                "UPDATE platform_webhook_deliveries SET status = 'delivered', finished_at = now(), next_attempt_at = NULL, "
                "last_status_code = %(s)s, last_error = NULL WHERE id = %(i)s", {"s": result.status_code, "i": delivery_id})
            await tx.execute("UPDATE platform_plugins SET consecutive_failures = 0 WHERE org_id = app.current_org() "
                             "AND id = %(p)s AND consecutive_failures <> 0", {"p": plugin["id"]})
            return "delivered"
        failures = int(await tx.fetch_val(
            "UPDATE platform_plugins SET consecutive_failures = consecutive_failures + 1 "
            "WHERE org_id = app.current_org() AND id = %(p)s RETURNING consecutive_failures", {"p": plugin["id"]}) or 0)
        final = attempt >= delivery["max_attempts"]
        delay = RETRY_DELAYS[min(attempt - 1, len(RETRY_DELAYS) - 1)]
        await tx.execute(
            "UPDATE platform_webhook_deliveries SET status = %(st)s, last_status_code = %(s)s, last_error = %(e)s, "
            "finished_at = CASE WHEN %(f)s THEN now() END, "
            "next_attempt_at = CASE WHEN %(f)s THEN NULL ELSE now() + make_interval(secs => %(d)s) END WHERE id = %(i)s",
            {"st": "failed" if final else "pending", "s": result.status_code, "e": (result.error or "")[:500] or None,
             "f": final, "d": delay, "i": delivery_id})
        log.warning("webhook.attempt_failed", delivery=str(delivery_id), attempt=attempt, outcome=result.outcome,
                    status=result.status_code)
        if failures >= SUSPEND_AFTER_FAILURES:
            await suspend(c, tx, plugin["id"], f"delivery_failures: {failures} consecutive failed attempts")
            return "failed"
        if not final:
            await tx.enqueue(DELIVER_JOB, {"delivery_id": str(delivery_id)}, delay_seconds=delay,
                             dedupe_key=f"{delivery_id}:{attempt + 1}", max_attempts=3)
        return "failed" if final else "pending"


async def requeue_due(tx: Tx) -> int:
    """Safety net (and the path out of a frozen workspace): re-queue pending deliveries that are overdue."""
    rows = await tx.fetch_all(
        "SELECT id, attempts FROM platform_webhook_deliveries WHERE org_id = app.current_org() AND status = 'pending' "
        "AND next_attempt_at <= now() - interval '1 minute' ORDER BY next_attempt_at LIMIT 200")
    for row in rows:
        await tx.enqueue(DELIVER_JOB, {"delivery_id": str(row["id"])}, dedupe_key=f"{row['id']}:r{row['attempts']}",
                         max_attempts=3)
    return len(rows)
