"""A person's own AI assistant (an agent in Sarvam Cowork), let into this workspace as that person.

Each teammate connects with a key of their own, so the agent sees what their role sees and the audit log names them.
The key can read, remind and draft. It cannot approve, post or pay: ``Principal.has_fresh_step_up`` is never true for a
key, and no MCP tool does those things.

An owner may always connect. Teammates may once someone who manages security says so, because it lets business figures
leave KoshAI for the assistant's own service.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from koshai.core import security
from koshai.core.container import Container
from koshai.core.deps import Principal
from koshai.core.errors import Conflict, Forbidden
from koshai.modules.capture.service import scope

SCOPES = ("ledger.read", "approvals.read", "commerce.read", "capture.create")
KEY_DAYS = 90
KEY_NAME = "Cowork assistant"


def scopes_for(p: Principal) -> list[str]:
    return [s for s in SCOPES if p.can(s)]


async def _allowed(c: Container, p: Principal) -> bool:
    async with scope(c, p) as tx:
        return bool(await tx.fetch_val("SELECT (settings->'assistants'->>'teammates')::boolean FROM organizations WHERE id = app.current_org()"))


async def status(c: Container, p: Principal) -> dict[str, Any]:
    async with c.db.auth() as tx:
        key = await tx.fetch_one(
            "SELECT prefix, scopes, created_at, expires_at, last_used_at FROM api_keys WHERE org_id = %(o)s AND created_by = %(u)s "
            "AND kind = 'assistant' AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at > now())", {"o": p.org_id, "u": p.user_id})
        others = int(await tx.fetch_val(
            "SELECT count(*) FROM api_keys WHERE org_id = %(o)s AND created_by <> %(u)s AND kind = 'assistant' AND revoked_at IS NULL "
            "AND (expires_at IS NULL OR expires_at > now())", {"o": p.org_id, "u": p.user_id}) or 0)
    teammates, manager = await _allowed(c, p), p.can("trust.manage")
    return {"address": f"{c.settings.public_url.rstrip('/')}/api/v1/mcp", "scopes": scopes_for(p), "key": key, "key_days": KEY_DAYS,
            "teammates_allowed": teammates, "can_change": manager, "connected_teammates": others if manager else None,
            "may_connect": not p.is_auditor and bool(scopes_for(p)) and (manager or teammates)}


async def connect(c: Container, p: Principal) -> dict[str, Any]:
    if not (p.can("trust.manage") or await _allowed(c, p)):
        raise Forbidden("Ask your workspace owner to allow teammates to connect an assistant.", code="assistants_off")
    scopes = scopes_for(p)
    if not scopes:
        raise Conflict("Your role has nothing an assistant could help with.", code="nothing_to_share")
    key, expires = security.new_api_key(), datetime.now(UTC) + timedelta(days=KEY_DAYS)
    async with c.db.auth() as tx:
        await tx.execute("UPDATE api_keys SET revoked_at = now() WHERE org_id = %(o)s AND created_by = %(u)s AND kind = 'assistant' "
                         "AND revoked_at IS NULL", {"o": p.org_id, "u": p.user_id})
        row = await tx.fetch_one(
            "INSERT INTO api_keys (org_id, created_by, name, prefix, key_hash, scopes, expires_at, kind) "
            "VALUES (%(o)s, %(u)s, %(n)s, %(p)s, %(h)s, %(s)s, %(e)s, 'assistant') RETURNING id",
            {"o": p.org_id, "u": p.user_id, "n": KEY_NAME, "p": key.prefix, "h": security.token_digest(key.secret), "s": scopes, "e": expires})
    assert row is not None
    async with scope(c, p) as tx:
        await tx.audit("trust.assistant_connected", "api_key", row["id"], {"prefix": key.prefix, "scopes": scopes})
    return {"key": key.display, "scopes": scopes, "expires_at": expires}


async def disconnect(c: Container, p: Principal) -> None:
    async with c.db.auth() as tx:
        n = await tx.execute("UPDATE api_keys SET revoked_at = now() WHERE org_id = %(o)s AND created_by = %(u)s AND kind = 'assistant' "
                             "AND revoked_at IS NULL", {"o": p.org_id, "u": p.user_id})
    if n:
        async with scope(c, p) as tx:
            await tx.audit("trust.assistant_disconnected", "user", p.user_id, {})


async def allow_teammates(c: Container, p: Principal, allowed: bool) -> None:
    async with scope(c, p) as tx:
        await tx.execute("UPDATE organizations SET settings = settings || jsonb_build_object('assistants', "
                         "jsonb_build_object('teammates', %(a)s::boolean)) WHERE id = app.current_org()", {"a": allowed})
        await tx.audit("trust.assistants_allowed" if allowed else "trust.assistants_stopped", "organization", p.org_id, {})
    if not allowed:  # turning it off has to cut the access people already have
        async with c.db.auth() as tx:
            await tx.execute("UPDATE api_keys SET revoked_at = now() WHERE org_id = %(o)s AND created_by <> %(u)s AND kind = 'assistant' "
                             "AND revoked_at IS NULL", {"o": p.org_id, "u": p.user_id})
