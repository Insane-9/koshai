"""Connector registry: providers, encrypted credentials and webhook secrets, sync runs.

Secrets (OAuth/API tokens, webhook signing secrets) are encrypted with the tenant cipher and
are never returned, logged or audited; responses only say whether one is set. A generated
webhook secret is shown exactly once, in the response that created it.
"""

from __future__ import annotations

import json
import secrets
import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, SecretStr, field_validator

from koshai.core.container import Container
from koshai.core.db import J, Tx
from koshai.core.deps import Principal
from koshai.core.errors import AppError, Conflict, Invalid, NotFound

Provider = Literal["tally", "zoho_books", "razorpay", "stripe", "notion", "custom_webhook", "channel"]

# What each provider does. ``webhook``: has a signed inbound endpoint. ``token``: needs a stored
# credential to work. ``oauth``: the credential comes from an OAuth flow this deployment must register.
PROVIDERS: dict[str, dict[str, Any]] = {
    "custom_webhook": {"webhook": "/api/v1/inbound/{id}", "token": False, "oauth": False},
    "channel": {"webhook": "/api/v1/inbound/{id}", "token": False, "oauth": False},
    "razorpay": {"webhook": "/api/v1/hooks/razorpay/{id}", "token": False, "oauth": False},
    "stripe": {"webhook": "/api/v1/hooks/stripe/{id}", "token": False, "oauth": False, "secret_required": True},
    "notion": {"webhook": None, "token": True, "oauth": False},
    "zoho_books": {"webhook": None, "token": True, "oauth": True},
    "tally": {"webhook": None, "token": False, "oauth": False},
}

_COLUMNS = ("id, provider, display_name, status, config, checkpoint, last_sync_at, last_error, created_by, created_at, "
            "updated_at, auth_kind, account_ref, account_id, (csv_mapping IS NOT NULL) AS has_csv_mapping, (credentials_enc IS NOT NULL) AS has_credentials, "
            "(webhook_secret_enc IS NOT NULL) AS has_webhook_secret")


class NotConfigured(AppError):
    status, code = 503, "connector_not_configured"


class QuarantinedError(AppError):
    status, code = 503, "integrations_quarantined"


def _config(value: dict[str, Any]) -> dict[str, Any]:
    if len(json.dumps(value)) > 4000:
        raise ValueError("config is too large")
    for key in value:
        if any(word in key.lower() for word in ("secret", "token", "password", "key")):
            raise ValueError("Put credentials in the credentials endpoint, not in config.")
    return value


class ConnectorIn(BaseModel):
    provider: Provider
    display_name: str = Field(min_length=1, max_length=120)
    config: dict[str, Any] = Field(default_factory=dict)
    webhook_secret: SecretStr | None = Field(default=None, min_length=16, max_length=256)
    token: SecretStr | None = Field(default=None, min_length=8, max_length=4096)

    @field_validator("config")
    @classmethod
    def _check_config(cls, value: dict[str, Any]) -> dict[str, Any]:
        return _config(value)


class ConnectorPatch(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=120)
    config: dict[str, Any] | None = None
    enabled: bool | None = None

    @field_validator("config")
    @classmethod
    def _check_config(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        return value if value is None else _config(value)


class CredentialsIn(BaseModel):
    token: SecretStr = Field(min_length=8, max_length=4096)
    refresh_token: SecretStr | None = Field(default=None, min_length=8, max_length=4096)
    expires_at: datetime | None = None


class WebhookSecretIn(BaseModel):
    secret: SecretStr | None = Field(default=None, min_length=16, max_length=256)


def present(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    hook = PROVIDERS.get(out["provider"], {}).get("webhook")
    out["webhook_path"] = hook.format(id=out["id"]) if hook else None
    return out


async def integrations_quarantined(tx: Tx) -> bool:
    """Trust's containment switch (``trust.connectors_quarantined``). Safe when the audit module is absent."""
    if not await tx.fetch_val("SELECT to_regclass('public.containment_actions') IS NOT NULL"):
        return False
    last = await tx.fetch_val(
        "SELECT action FROM containment_actions WHERE org_id = app.current_org() "
        "AND action IN ('quarantine_connectors', 'release_connectors') ORDER BY id DESC LIMIT 1")
    return last == "quarantine_connectors"


def _encrypt_credentials(cipher: Any, token: str, refresh: str | None = None, expires_at: datetime | None = None) -> bytes:
    blob = {"token": token, "refresh_token": refresh, "expires_at": expires_at.isoformat() if expires_at else None}
    return cipher.encrypt("connectors.credentials", json.dumps(blob))  # type: ignore[no-any-return]


async def credentials(c: Container, tx: Tx, connector: dict[str, Any]) -> dict[str, Any] | None:
    if connector["credentials_enc"] is None:
        return None
    raw = (await c.keyring.cipher(tx)).decrypt("connectors.credentials", connector["credentials_enc"])
    return json.loads(raw) if raw else None


async def create_connector(c: Container, tx: Tx, p: Principal, body: ConnectorIn) -> dict[str, Any]:
    spec = PROVIDERS[body.provider]
    if spec.get("secret_required") and body.webhook_secret is None:
        raise Invalid("Paste the signing secret the provider shows for this endpoint.", code="webhook_secret_required")
    if not spec["webhook"] and body.webhook_secret is not None:
        raise Invalid("This provider does not send webhooks.", code="unexpected_webhook_secret")
    cipher = await c.keyring.cipher(tx)
    generated: str | None = None
    secret_enc: bytes | None = None
    if spec["webhook"]:
        if body.webhook_secret is not None:
            secret_enc = cipher.encrypt("connectors.webhook_secret", body.webhook_secret.get_secret_value())
        else:
            generated = f"whin_{secrets.token_urlsafe(32)}"
            secret_enc = cipher.encrypt("connectors.webhook_secret", generated)
    creds_enc = _encrypt_credentials(cipher, body.token.get_secret_value()) if body.token is not None else None
    status = "needs_reauth" if spec["token"] and creds_enc is None else "active"
    if await integrations_quarantined(tx):
        status = "quarantined"
    row = await tx.fetch_one(
        "INSERT INTO connectors (org_id, provider, display_name, status, config, credentials_enc, webhook_secret_enc, "  # noqa: S608 - constant column list
        " created_by) VALUES (app.current_org(), %(prov)s, %(dn)s, %(st)s, %(cfg)s, %(cred)s, %(sec)s, %(u)s) "
        f"RETURNING {_COLUMNS}",
        {"prov": body.provider, "dn": body.display_name, "st": status, "cfg": J(body.config), "cred": creds_enc,
         "sec": secret_enc, "u": p.user_id})
    assert row is not None
    await tx.audit("connectors.created", "connector", row["id"],
                   {"provider": body.provider, "status": status, "has_credentials": creds_enc is not None})
    out = present(row)
    if generated is not None:
        out["webhook_secret"] = generated  # shown once
    return out


async def list_connectors(tx: Tx) -> dict[str, Any]:
    rows = await tx.fetch_all(f"SELECT {_COLUMNS} FROM connectors WHERE org_id = app.current_org() "  # noqa: S608
                              "ORDER BY created_at DESC")
    return {"items": [present(r) for r in rows], "total": len(rows)}


async def load(tx: Tx, connector_id: uuid.UUID, *, lock: bool = False) -> dict[str, Any]:
    row = await tx.fetch_one(
        "SELECT * FROM connectors WHERE org_id = app.current_org() AND id = %(i)s" + (" FOR UPDATE" if lock else ""),  # noqa: S608 - constant column list
        {"i": connector_id})
    if row is None:
        raise NotFound("Connector not found.")
    return row


async def get_connector(tx: Tx, connector_id: uuid.UUID) -> dict[str, Any]:
    await load(tx, connector_id)
    row = await tx.fetch_one(f"SELECT {_COLUMNS} FROM connectors WHERE org_id = app.current_org() "  # noqa: S608
                             "AND id = %(i)s", {"i": connector_id})
    assert row is not None
    return present(row)


async def update_connector(tx: Tx, p: Principal, connector_id: uuid.UUID, body: ConnectorPatch) -> dict[str, Any]:
    conn = await load(tx, connector_id, lock=True)
    status = conn["status"]
    if body.enabled is not None:
        if status == "quarantined":
            raise Conflict("Integrations are quarantined. Release them from the trust console.",
                           code="connector_quarantined")
        if body.enabled is False:
            status = "disabled"
        elif status == "disabled":
            needs = (PROVIDERS[conn["provider"]]["token"] or conn["auth_kind"]) and conn["credentials_enc"] is None
            status = "needs_reauth" if needs else "active"
    await tx.execute(
        "UPDATE connectors SET display_name = %(dn)s, config = %(cfg)s, status = %(st)s "
        "WHERE org_id = app.current_org() AND id = %(i)s",
        {"dn": body.display_name or conn["display_name"], "cfg": J(body.config if body.config is not None else conn["config"]),
         "st": status, "i": connector_id})
    await tx.audit("connectors.updated", "connector", connector_id,
                   {"status": status, "renamed": body.display_name is not None, "config_changed": body.config is not None})
    return await get_connector(tx, connector_id)


async def set_credentials(c: Container, tx: Tx, p: Principal, connector_id: uuid.UUID, body: CredentialsIn) -> dict[str, Any]:
    conn = await load(tx, connector_id, lock=True)
    if not PROVIDERS[conn["provider"]]["token"]:
        raise Invalid("This provider does not use stored credentials.", code="credentials_not_used")
    cipher = await c.keyring.cipher(tx)
    enc = _encrypt_credentials(cipher, body.token.get_secret_value(),
                               body.refresh_token.get_secret_value() if body.refresh_token else None, body.expires_at)
    status = conn["status"] if conn["status"] in ("quarantined", "disabled") else "active"
    await tx.execute("UPDATE connectors SET credentials_enc = %(c)s, status = %(s)s, last_error = NULL "
                     "WHERE org_id = app.current_org() AND id = %(i)s", {"c": enc, "s": status, "i": connector_id})
    await tx.audit("connectors.credentials_set", "connector", connector_id,
                   {"has_refresh_token": body.refresh_token is not None, "status": status})
    return await get_connector(tx, connector_id)


async def clear_credentials(tx: Tx, p: Principal, connector_id: uuid.UUID) -> dict[str, Any]:
    conn = await load(tx, connector_id, lock=True)
    status = conn["status"] if conn["status"] in ("quarantined", "disabled") else (
        "needs_reauth" if PROVIDERS[conn["provider"]]["token"] else conn["status"])
    await tx.execute("UPDATE connectors SET credentials_enc = NULL, status = %(s)s "
                     "WHERE org_id = app.current_org() AND id = %(i)s", {"s": status, "i": connector_id})
    await tx.audit("connectors.credentials_cleared", "connector", connector_id, {"status": status})
    return await get_connector(tx, connector_id)


async def set_webhook_secret(c: Container, tx: Tx, p: Principal, connector_id: uuid.UUID,
                             body: WebhookSecretIn) -> dict[str, Any]:
    conn = await load(tx, connector_id, lock=True)
    spec = PROVIDERS[conn["provider"]]
    if not spec["webhook"]:
        raise Invalid("This provider does not send webhooks.", code="unexpected_webhook_secret")
    if spec.get("secret_required") and body.secret is None:
        raise Invalid("Paste the signing secret the provider shows for this endpoint.", code="webhook_secret_required")
    generated = None if body.secret is not None else f"whin_{secrets.token_urlsafe(32)}"
    value = body.secret.get_secret_value() if body.secret is not None else generated
    assert value is not None
    cipher = await c.keyring.cipher(tx)
    await tx.execute("UPDATE connectors SET webhook_secret_enc = %(s)s WHERE org_id = app.current_org() AND id = %(i)s",
                     {"s": cipher.encrypt("connectors.webhook_secret", value), "i": connector_id})
    await tx.audit("connectors.webhook_secret_rotated", "connector", connector_id, {"generated": generated is not None})
    out = await get_connector(tx, connector_id)
    if generated:
        out["webhook_secret"] = generated
    return out


async def oauth_start(tx: Tx, connector_id: uuid.UUID) -> dict[str, Any]:
    conn = await load(tx, connector_id)
    if not PROVIDERS[conn["provider"]]["oauth"]:
        raise Invalid("This provider does not use OAuth.", code="oauth_not_used")
    raise NotConfigured(
        "OAuth for this provider is not configured in this deployment (no client registered). "
        "Paste an access token with the credentials endpoint instead.", code="oauth_not_configured")


async def list_sync_runs(tx: Tx, connector_id: uuid.UUID) -> dict[str, Any]:
    await load(tx, connector_id)
    rows = await tx.fetch_all(
        "SELECT * FROM connector_sync_runs WHERE org_id = app.current_org() AND connector_id = %(c)s "
        "ORDER BY started_at DESC LIMIT 50", {"c": connector_id})
    return {"items": rows, "total": len(rows)}


async def list_events(tx: Tx, connector_id: uuid.UUID, *, limit: int = 50, offset: int = 0) -> dict[str, Any]:
    await load(tx, connector_id)
    rows = await tx.fetch_all(
        "SELECT id, external_event_id, event_type, status, object_type, object_id, event_created_at, payment_id, "
        " payload AS summary, result, received_at, count(*) OVER () AS total FROM inbound_webhook_events "
        "WHERE org_id = app.current_org() AND connector_id = %(c)s ORDER BY received_at DESC "
        "LIMIT %(l)s OFFSET %(o)s", {"c": connector_id, "l": max(1, min(limit, 200)), "o": max(0, offset)})
    total = int(rows[0]["total"]) if rows else 0
    for row in rows:
        row.pop("total", None)
    return {"items": rows, "total": total}


async def record_run(tx: Tx, connector_id: uuid.UUID, status: str, *, items: int = 0, error: str | None = None,
               checkpoint: dict[str, Any] | None = None) -> dict[str, Any]:
    run = await tx.fetch_one(
        "INSERT INTO connector_sync_runs (org_id, connector_id, direction, status, items_processed, checkpoint_after, "
        " error, finished_at) VALUES (app.current_org(), %(c)s, 'import', %(s)s, %(n)s, %(cp)s, %(e)s, now()) RETURNING *",
        {"c": connector_id, "s": status, "n": items, "cp": J(checkpoint) if checkpoint is not None else None,
         "e": error})
    assert run is not None
    await tx.audit("connectors.sync_run", "connector", connector_id, {"status": status, "items": items})
    return run


async def run_sync(c: Container, tx: Tx, p: Principal, connector_id: uuid.UUID) -> dict[str, Any]:
    conn = await load(tx, connector_id, lock=True)
    if conn["status"] == "quarantined" or await integrations_quarantined(tx):
        raise Conflict("Connector is quarantined.", code="connector_quarantined")
    if conn["status"] == "disabled":
        raise Conflict("Connector is disabled.", code="connector_disabled")
    provider = conn["provider"]
    spec = PROVIDERS[provider]
    if spec["token"] and conn["credentials_enc"] is None:
        await tx.execute("UPDATE connectors SET status = 'needs_reauth' WHERE org_id = app.current_org() AND id = %(i)s",
                         {"i": connector_id})
        return await record_run(tx, connector_id, "needs_reauth", error="Credentials are not configured.")
    if provider == "notion":
        from koshai.modules.connectors import notes

        creds = await credentials(c, tx, conn)
        assert creds is not None
        try:
            found = await notes.notion_items(str(creds["token"]))
        except notes.NotionAuthError:
            await tx.execute("UPDATE connectors SET status = 'needs_reauth', last_error = %(e)s "
                             "WHERE org_id = app.current_org() AND id = %(i)s",
                             {"e": "Notion refused the token.", "i": connector_id})
            return await record_run(tx, connector_id, "needs_reauth", error="Notion refused the token.")
        except notes.NotionUnavailable as exc:
            await tx.execute("UPDATE connectors SET last_error = %(e)s WHERE org_id = app.current_org() AND id = %(i)s",
                             {"e": exc.message[:500], "i": connector_id})
            return await record_run(tx, connector_id, "failed", error=exc.message[:1000])
        created = await notes.store_items(tx, p, found, source="notion", connector_id=connector_id)
        await tx.execute("UPDATE connectors SET last_sync_at = now(), last_error = NULL, checkpoint = %(cp)s "
                         "WHERE org_id = app.current_org() AND id = %(i)s",
                         {"cp": J({"pages": len({f.source_ref for f in found})}), "i": connector_id})
        return await record_run(tx, connector_id, "completed", items=created)
    if provider == "zoho_books":
        return await record_run(tx, connector_id, "not_configured",
                          error="Zoho Books API sync is not configured; use the Zoho Books CSV export.")
    # Push-only (webhooks) and export-only (Tally) providers have nothing to pull.
    await tx.execute("UPDATE connectors SET last_sync_at = now() WHERE org_id = app.current_org() AND id = %(i)s",
                     {"i": connector_id})
    return await record_run(tx, connector_id, "completed", checkpoint=conn["checkpoint"] or {})
