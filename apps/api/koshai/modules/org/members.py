"""People in the workspace: who they are, what they may do, and taking that away safely.

Suspending or removing someone signs them out at once and re-routes every approval that was
waiting on them (escalation proxy, then owners) — a departure never strands a request.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

import structlog
from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.deps import Principal, container, require, tenant_tx
from koshai.core.errors import Conflict, Forbidden, Invalid
from koshai.core.mailer import Mail
from koshai.core.permissions import AUDITOR_ROLE_KEY
from koshai.modules.org import service
from koshai.modules.org.common import (
    MEMBERS_LOCK,
    controlling_count,
    like_pattern,
    notify,
    record_mode_change,
    require_human,
    split_total,
)

router = APIRouter(tags=["members"])
log = structlog.get_logger("org.members")

_LIST_SQL = (
    "SELECT m.id AS membership_id, m.user_id, u.full_name AS name, u.email, "
    "       r.id AS role_id, r.key AS role_key, r.name AS role_name, r.is_system AS role_is_system, "
    "       m.status, m.entity_scope, m.approval_limit_minor, m.expires_at, "
    "       (m.expires_at IS NOT NULL AND m.expires_at <= now()) AS expired, "
    "       (u.mfa_enrolled_at IS NOT NULL) AS mfa_enrolled, "
    "       m.invited_by, ib.full_name AS invited_by_name, m.created_at AS joined_at, m.updated_at, "
    "       EXISTS (SELECT 1 FROM role_permissions rp WHERE rp.role_id = r.id "
    "                AND rp.permission IN ('*', 'approvals.decide', 'approvals.*')) AS can_approve, "
    "       (o.escalation_proxy_user_id = m.user_id) AS is_escalation_proxy, "
    "       coalesce((SELECT jsonb_agg(jsonb_build_object('id', ps.id, 'title', ps.title, 'node_id', ps.node_id, "
    "                    'approval_limit_minor', ps.approval_limit_minor) ORDER BY ps.title) "
    "                   FROM positions ps WHERE ps.org_id = m.org_id AND ps.holder_user_id = m.user_id "
    "                    AND ps.status = 'active'), '[]'::jsonb) AS positions "
    "FROM memberships m "
    "JOIN users u ON u.id = m.user_id "
    "JOIN roles r ON r.org_id = m.org_id AND r.id = m.role_id "
    "JOIN organizations o ON o.id = m.org_id "
    "LEFT JOIN users ib ON ib.id = m.invited_by "
    "WHERE m.org_id = app.current_org() "
)


class RoleChangeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role_key: str = Field(min_length=2, max_length=41)
    expires_at: datetime | None = Field(default=None, description="Required when the new role is auditor.")


class MemberPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    approval_limit_minor: int | None = Field(default=None, ge=0, le=9_000_000_000_000_000)
    entity_scope: list[uuid.UUID] | None = Field(default=None, max_length=200)
    expires_at: datetime | None = None


class ReasonIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str | None = Field(default=None, max_length=500)


def _decorate(row: dict[str, Any], p: Principal) -> dict[str, Any]:
    row["is_me"] = row["user_id"] == p.user_id
    return row


async def _one(tx: Tx, p: Principal, user_id: uuid.UUID) -> dict[str, Any]:
    row = await tx.fetch_one(_LIST_SQL + "AND m.user_id = %(u)s", {"u": user_id})
    assert row is not None
    return _decorate(row, p)


def assert_within_own_bounds(p: Principal, *, approval_limit_minor: int | None,
                             entity_scope: list[uuid.UUID] | None) -> None:
    """ABAC twin of the role rule: you cannot hand out more reach than you have yourself."""
    if p.approval_limit_minor is not None and (
            approval_limit_minor is None or approval_limit_minor > p.approval_limit_minor):
        raise Forbidden("You cannot grant an approval limit above your own.", code="privilege_escalation",
                        details={"field": "approval_limit_minor"})
    if p.entity_scope is not None and (entity_scope is None or not set(entity_scope) <= set(p.entity_scope)):
        raise Forbidden("You cannot grant access to entities outside your own scope.", code="privilege_escalation",
                        details={"field": "entity_scope"})


@router.get("/org/members")
async def list_members(status: Literal["active", "suspended", "invited", "removed", "all"] | None = None,
                       role: str | None = None, q: str | None = None, limit: int = 100, offset: int = 0,
                       p: Principal = Depends(require("org.read")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Everyone in the workspace. Removed people are listed only when asked for."""
    rows = await tx.fetch_all(
        _LIST_SQL.replace("SELECT ", "SELECT count(*) OVER () AS total, ", 1)
        + "AND (CASE WHEN %(status)s::text IS NULL THEN m.status <> 'removed' "
          "          WHEN %(status)s = 'all' THEN true ELSE m.status = %(status)s END) "
          "AND (%(role)s::text IS NULL OR r.key = %(role)s) "
          "AND (%(q)s::text IS NULL OR u.full_name ILIKE %(q)s OR u.email ILIKE %(q)s) "
          "ORDER BY (m.status = 'active') DESC, (r.key = 'owner') DESC, u.full_name, m.created_at "
          "LIMIT %(l)s OFFSET %(o)s",
        {"status": status, "role": role, "q": like_pattern(q.strip()) if q and q.strip() else None,
         "l": max(1, min(limit, 500)), "o": max(0, offset)})
    items, total = split_total(rows)
    return {"items": [_decorate(r, p) for r in items], "total": total}


@router.get("/org/members/{user_id}")
async def get_member(user_id: uuid.UUID, p: Principal = Depends(require("org.read")),
                     tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    await service.member(tx, user_id)
    return await _one(tx, p, user_id)


@router.put("/org/members/{user_id}/role")
async def change_role(user_id: uuid.UUID, body: RoleChangeIn,
                      p: Principal = Depends(require("org.members.manage", step_up=True)),
                      tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Give a member a different role. Takes effect on their very next request."""
    require_human(p, "Changing roles")
    await tx.lock(MEMBERS_LOCK)
    await service.assert_actor_current(tx, p)
    target = await service.member(tx, user_id, lock=True)
    if target["user_id"] == p.user_id:
        raise Forbidden("You cannot change your own role. Ask another administrator.", code="self_role_change")
    service.assert_may_manage(p, target, action="change the role of")
    role = await service.role_by_key(tx, body.role_key)
    service.assert_may_grant(p, role)
    if role["id"] == target["role_id"] and "expires_at" not in body.model_fields_set:
        return await _one(tx, p, user_id)
    if role["key"] != service.OWNER_ROLE_KEY:
        await service.assert_not_last_owner(tx, target, action="change their role")

    expires_at = body.expires_at if "expires_at" in body.model_fields_set else target["expires_at"]
    service.assert_future(expires_at)
    if role["key"] == AUDITOR_ROLE_KEY:
        service.assert_auditor_window(expires_at)
    if role["key"] == service.OWNER_ROLE_KEY and (expires_at is not None or target["entity_scope"] is not None):
        raise Invalid("An owner's access cannot be time-boxed or limited to some entities. Clear those first.",
                      code="owner_must_be_unrestricted")

    before = await controlling_count(tx)
    await tx.execute(
        "UPDATE memberships SET role_id = %(r)s, expires_at = %(x)s WHERE org_id = app.current_org() AND user_id = %(u)s",
        {"r": role["id"], "x": expires_at, "u": user_id})
    rerouted = await service.after_authority_change(tx, user_id, role["permissions"])
    await tx.audit("org.member_role_changed", "member", user_id,
                   {"from": target["role_key"], "to": role["key"], "approvals_rerouted": rerouted,
                    "expires_at": expires_at.isoformat() if expires_at else None})
    await tx.emit("org.member_role_changed", {"user_id": str(user_id), "from": target["role_key"], "to": role["key"]})
    await notify(tx, kind="org.role_changed", user_id=user_id, title="Your role changed",
                 body=f"{p.full_name} changed your role to {role['name']}.", link="/settings/team")
    await record_mode_change(tx, before, cause="role_changed")
    return await _one(tx, p, user_id)


@router.patch("/org/members/{user_id}")
async def update_member(user_id: uuid.UUID, body: MemberPatch,
                        p: Principal = Depends(require("org.members.manage")),
                        tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Approval limit, entity scope and access end date (the ABAC attributes of a membership)."""
    fields = body.model_fields_set
    if not fields:
        raise Invalid("Nothing to change.")
    require_human(p, "Changing a member's access")
    await tx.lock(MEMBERS_LOCK)
    await service.assert_actor_current(tx, p)
    target = await service.member(tx, user_id, lock=True)
    service.assert_may_manage(p, target, action="change the access of")

    limit = body.approval_limit_minor if "approval_limit_minor" in fields else target["approval_limit_minor"]
    scope = (await service.assert_entities(tx, body.entity_scope) if "entity_scope" in fields
             else (list(target["entity_scope"]) if target["entity_scope"] else None))
    expires_at = body.expires_at if "expires_at" in fields else target["expires_at"]
    if {"approval_limit_minor", "entity_scope"} & fields:
        assert_within_own_bounds(p, approval_limit_minor=limit, entity_scope=scope)
    if "expires_at" in fields:
        service.assert_future(expires_at)
        if target["role_key"] == AUDITOR_ROLE_KEY:
            service.assert_auditor_window(expires_at)
    if target["role_key"] == service.OWNER_ROLE_KEY and (expires_at is not None or scope is not None):
        raise Invalid("An owner's access cannot be time-boxed or limited to some entities.",
                      code="owner_must_be_unrestricted")

    before = await controlling_count(tx)
    await tx.execute(
        "UPDATE memberships SET approval_limit_minor = %(l)s, entity_scope = %(s)s, expires_at = %(x)s "
        "WHERE org_id = app.current_org() AND user_id = %(u)s", {"l": limit, "s": scope, "x": expires_at, "u": user_id})
    rerouted = 0
    if {"approval_limit_minor", "entity_scope"} & fields:
        rerouted = await service.narrow_live_approvals(tx, user_id, limit_minor=limit, scope=scope)
    await tx.audit("org.member_access_updated", "member", user_id,
                   {"fields": sorted(fields), "approval_limit_minor": limit,
                    "entity_scope": [str(e) for e in scope] if scope else None,
                    "expires_at": expires_at.isoformat() if expires_at else None, "approvals_rerouted": rerouted})
    await tx.emit("org.member_access_updated", {"user_id": str(user_id), "fields": sorted(fields)})
    await record_mode_change(tx, before, cause="member_access_updated")
    return await _one(tx, p, user_id)


async def _depart(c: Container, tx: Tx, p: Principal, target: dict[str, Any], *, status: str, reason: str | None,
                  self_service: bool = False) -> dict[str, Any]:
    """Shared tail of suspend / remove / leave."""
    user_id: uuid.UUID = target["user_id"]
    before = await controlling_count(tx)
    await tx.execute("UPDATE memberships SET status = %(s)s WHERE org_id = app.current_org() AND user_id = %(u)s",
                     {"s": status, "u": user_id})
    detail: dict[str, Any] = {"role": target["role_key"], "reason": reason}
    if status == "removed":
        detail.update(await service.release_seats(tx, user_id))
    else:
        await service.drop_proxy_if_unfit(tx, user_id)
    detail["approvals_rerouted"] = await service.reroute_approvals(tx, user_id)
    if not self_service:
        # Everywhere, not just here: a suspended person's open tabs must stop working now.
        detail["sessions_revoked"] = await service.end_access(c, user_id, reason=f"member_{status}")
    action = "left" if self_service else status
    await tx.audit(f"org.member_{action}", "member", user_id, detail)
    await tx.emit(f"org.member_{action}", {"user_id": str(user_id), "role": target["role_key"]})
    await record_mode_change(tx, before, cause=f"member_{action}")
    return detail


@router.post("/org/members/{user_id}/suspend")
async def suspend_member(user_id: uuid.UUID, body: ReasonIn | None = None, c: Container = Depends(container),
                         p: Principal = Depends(require("org.members.manage", allow_frozen=True)),
                         tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Freeze someone's access without losing their history. Works in a frozen workspace too:
    cutting off an account is exactly what incident response needs."""
    require_human(p, "Suspending members")
    await tx.lock(MEMBERS_LOCK)
    await service.assert_actor_current(tx, p)
    target = await service.member(tx, user_id, lock=True)
    service.assert_may_manage(p, target, action="suspend")
    if target["status"] != "active":
        raise Conflict(f"This member is already {target['status']}.", code="not_active")
    await service.assert_not_last_owner(tx, target, action="suspend them")
    await _depart(c, tx, p, target, status="suspended", reason=body.reason if body else None)
    return await _one(tx, p, user_id)


@router.post("/org/members/{user_id}/reactivate")
async def reactivate_member(user_id: uuid.UUID, p: Principal = Depends(require("org.members.manage")),
                            tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    require_human(p, "Reactivating members")
    await tx.lock(MEMBERS_LOCK)
    await service.assert_actor_current(tx, p)
    target = await service.member(tx, user_id, lock=True)
    service.assert_may_manage(p, target, action="reactivate")
    if target["status"] != "suspended":
        raise Conflict(f"Only a suspended member can be reactivated; this one is {target['status']}.",
                       code="not_suspended")
    service.assert_may_grant(p, {"key": target["role_key"], "is_system": True, "permissions": target["role_permissions"]})
    before = await controlling_count(tx)
    await tx.execute("UPDATE memberships SET status = 'active' WHERE org_id = app.current_org() AND user_id = %(u)s",
                     {"u": user_id})
    await tx.audit("org.member_reactivated", "member", user_id, {"role": target["role_key"]})
    await tx.emit("org.member_reactivated", {"user_id": str(user_id), "role": target["role_key"]})
    await notify(tx, kind="org.member_reactivated", user_id=user_id, title="Your access is back",
                 body=f"{p.full_name} reactivated your access to this workspace.", link="/")
    await record_mode_change(tx, before, cause="member_reactivated")
    return await _one(tx, p, user_id)


@router.delete("/org/members/{user_id}", status_code=204)
async def remove_member(user_id: uuid.UUID, c: Container = Depends(container),
                        p: Principal = Depends(require("org.members.manage", allow_frozen=True)),
                        tx: Tx = Depends(tenant_tx, scope="function")) -> None:
    """Remove someone from the workspace. Their past work stays attributed to them; their seats
    become vacant and anything waiting on them is re-routed. They can be invited again later."""
    require_human(p, "Removing members")
    await tx.lock(MEMBERS_LOCK)
    await service.assert_actor_current(tx, p)
    target = await service.member(tx, user_id, lock=True)
    service.assert_may_manage(p, target, action="remove")
    await service.assert_not_last_owner(tx, target, action="remove them")
    await _depart(c, tx, p, target, status="removed", reason=None)


@router.post("/org/leave", status_code=204)
async def leave_workspace(c: Container = Depends(container), p: Principal = Depends(require(allow_frozen=True)),
                          tx: Tx = Depends(tenant_tx, scope="function")) -> None:
    """Leave this workspace yourself. The only owner cannot leave."""
    require_human(p, "Leaving a workspace")
    assert p.org_id is not None and p.session_id is not None
    await tx.lock(MEMBERS_LOCK)
    await service.assert_actor_current(tx, p)
    me = await service.member(tx, p.user_id, lock=True)
    await service.assert_not_last_owner(tx, me, action="leave")
    await _depart(c, tx, p, me, status="removed", reason="left", self_service=True)
    await service.detach_session(c, p.session_id, p.org_id)


@router.post("/org/members/{user_id}/reset-mfa")
async def reset_member_mfa(user_id: uuid.UUID, c: Container = Depends(container),
                           p: Principal = Depends(require("org.members.manage", step_up=True)),
                           tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Owner-assisted recovery for a member who lost their authenticator and recovery codes.
    Only for people who belong to no other workspace. They are signed out everywhere and must
    enrol a new authenticator at their next sign-in (their password is unchanged)."""
    require_human(p, "Resetting an authenticator")
    assert p.org_id is not None
    await tx.lock(MEMBERS_LOCK)
    await service.assert_actor_current(tx, p)
    target = await service.member(tx, user_id, lock=True)
    service.assert_may_manage(p, target, action="reset the authenticator of")
    revoked = await service.reset_second_factor(c, org_id=p.org_id, user_id=user_id, actor=p)
    await tx.audit("org.member_mfa_reset", "member", user_id, {"sessions_revoked": revoked})
    await tx.execute(
        "INSERT INTO security_events (org_id, kind, severity, user_id, ip, detail) "
        "VALUES (app.current_org(), 'mfa_reset_by_admin', 'medium', %(u)s, %(ip)s, jsonb_build_object('by', %(by)s::text))",
        {"u": user_id, "ip": p.ip, "by": str(p.user_id)})
    await tx.emit("org.member_mfa_reset", {"user_id": str(user_id)})
    try:
        await c.mailer.send(Mail(
            to=target["email"], subject="Your KoshAI authenticator was reset",
            body=(f"{p.full_name} reset the authenticator app on your KoshAI account.\n\n"
                  "You have been signed out everywhere. Next time you sign in with your password you will set up "
                  "an authenticator app again and receive new recovery codes.\n\n"
                  "If you did not ask for this, change your password now and tell your workspace owner.")))
    except Exception:
        # The reset has happened and is audited; a failed courtesy email must not undo the audit entry.
        log.warning("org.mfa_reset_mail_failed", user_id=str(user_id))
    return {"user_id": user_id, "mfa_reset": True, "sessions_revoked": revoked}
