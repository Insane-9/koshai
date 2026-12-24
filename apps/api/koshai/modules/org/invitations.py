"""Inviting people, and the moment a solo workspace becomes a team.

The emailed link carries a random 256-bit token; only its SHA-256 is stored, it works once and
for seven days. Accepting needs a signed-in account (password + authenticator, like every
session) whose email is the invited address — forwarding the link to someone else does not
let them in. The moment a second approver joins, dual control applies to everything submitted
from then on; nothing is migrated.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, EmailStr, Field, StringConstraints

from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.deps import Principal, client_ip, container, current_principal, require, tenant_tx
from koshai.core.errors import Conflict, Forbidden, Invalid, RateLimited, Unavailable
from koshai.core.permissions import AUDITOR_ROLE_KEY
from koshai.modules.identity import service as identity
from koshai.modules.org import service
from koshai.modules.org.common import (
    MEMBERS_LOCK,
    controlling_count,
    is_privileged,
    notify,
    record_mode_change,
    require_human,
    require_step_up,
)
from koshai.modules.org.members import assert_within_own_bounds

router = APIRouter(tags=["members"])

Token = Annotated[str, StringConstraints(strip_whitespace=True, min_length=20, max_length=200)]
INVITES_PER_HOUR = 60


class InvitationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    role_key: str = Field(min_length=2, max_length=41)
    entity_scope: list[uuid.UUID] | None = Field(default=None, max_length=200)
    approval_limit_minor: int | None = Field(default=None, ge=0, le=9_000_000_000_000_000)
    expires_at: datetime | None = Field(
        default=None, description="When the member's access ends. Required for auditors (max 90 days).")


class TokenIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: Token


def _public(invitation: dict[str, Any]) -> dict[str, Any]:
    return {key: invitation[key] for key in (
        "id", "email", "role_id", "role_key", "role_name", "entity_scope", "membership_expires_at",
        "approval_limit_minor", "invited_by", "invited_by_name", "created_at", "expires_at", "accepted_at",
        "revoked_at", "status")}


async def _throttle(c: Container, key: str, limit: int, window: int) -> None:
    allowed, retry = await c.limiter.hit(key, limit, window)
    if not allowed:
        raise RateLimited("Too many attempts. Please wait a moment.", details={"retry_after": retry})


@router.get("/org/invitations")
async def list_invitations(status: Literal["pending", "accepted", "revoked", "expired", "all"] = "pending",
                           limit: int = 100, offset: int = 0, c: Container = Depends(container),
                           p: Principal = Depends(require("org.members.manage"))) -> dict[str, Any]:
    assert p.org_id is not None
    rows, total = await service.list_invitations(
        c, p.org_id, None if status == "all" else status, limit=max(1, min(limit, 500)), offset=max(0, offset))
    return {"items": [_public(r) for r in rows], "total": total}


@router.post("/org/invitations", status_code=201)
async def invite_member(body: InvitationIn, c: Container = Depends(container),
                        p: Principal = Depends(require("org.members.manage")),
                        tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Invite someone by email. The token is emailed to them and never returned by the API."""
    require_human(p, "Inviting members")
    assert p.org_id is not None
    email = identity.normalize_email(body.email)
    # No workspace lock here (the email is sent inside this request); a fresh read of the
    # inviter's own access is enough to stop an invitation riding on authority just taken away.
    await service.assert_actor_current(tx, p)
    role = await service.role_by_key(tx, body.role_key)
    service.assert_may_grant(p, role)
    scope = await service.assert_entities(tx, body.entity_scope)
    assert_within_own_bounds(p, approval_limit_minor=body.approval_limit_minor, entity_scope=scope)
    service.assert_future(body.expires_at)
    if role["key"] == AUDITOR_ROLE_KEY:
        service.assert_auditor_window(body.expires_at)
    if role["key"] == service.OWNER_ROLE_KEY and (body.expires_at is not None or scope is not None):
        raise Invalid("An owner's access cannot be time-boxed or limited to some entities.",
                      code="owner_must_be_unrestricted")
    if role["key"] == AUDITOR_ROLE_KEY or is_privileged(role["permissions"]):
        # Letting an outsider read the books, or handing out administrative power, is sensitive.
        require_step_up(c, p, "Confirm with your authenticator app to send this invitation.")

    existing = await tx.fetch_val(
        "SELECT m.status FROM memberships m JOIN users u ON u.id = m.user_id "
        "WHERE m.org_id = app.current_org() AND u.email_normalized = %(e)s", {"e": email})
    if existing == "active":
        raise Conflict("That person is already a member of this workspace.", code="already_member")
    if existing == "suspended":
        raise Conflict("That person is a suspended member. Reactivate them instead of inviting them again.",
                       code="member_suspended")
    await _throttle(c, f"invite:{p.org_id}", INVITES_PER_HOUR, 3600)

    invitation, token = await service.create_invitation(
        c, org_id=p.org_id, email=email, role_id=role["id"], entity_scope=scope,
        approval_limit_minor=body.approval_limit_minor, membership_expires_at=body.expires_at, invited_by=p.user_id)
    await tx.audit("org.member_invited", "invitation", invitation["id"],
                   {"email": email, "role": role["key"], "approval_limit_minor": body.approval_limit_minor,
                    "entity_scope": [str(e) for e in scope] if scope else None,
                    "membership_expires_at": body.expires_at.isoformat() if body.expires_at else None})
    await tx.emit("org.member_invited", {"invitation_id": str(invitation["id"]), "role": role["key"]})
    try:
        await service.send_invitation_email(c, invitation, token, org_name=p.org_name or "your workspace",
                                            inviter_name=p.full_name)
    except Exception as exc:
        # An invitation nobody received is worse than none: withdraw it and say so.
        await service.revoke_invitation(c, p.org_id, invitation["id"])
        raise Unavailable("The invitation email could not be sent. Nothing was created; please try again.",
                          code="mail_unavailable") from exc
    return _public(invitation)


@router.post("/org/invitations/{invitation_id}/resend")
async def resend_invitation(invitation_id: uuid.UUID, c: Container = Depends(container),
                            p: Principal = Depends(require("org.members.manage")),
                            tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Email a fresh link (new token, new seven days). The earlier link stops working."""
    require_human(p, "Inviting members")
    assert p.org_id is not None
    await _throttle(c, f"invite:{p.org_id}", INVITES_PER_HOUR, 3600)
    invitation, token = await service.rotate_invitation(c, p.org_id, invitation_id)
    await tx.audit("org.invitation_resent", "invitation", invitation_id, {"email": invitation["email"]})
    try:
        await service.send_invitation_email(c, invitation, token, org_name=p.org_name or "your workspace",
                                            inviter_name=p.full_name)
    except Exception as exc:
        raise Unavailable("The invitation email could not be sent. Please try again.", code="mail_unavailable") from exc
    return _public(invitation)


@router.delete("/org/invitations/{invitation_id}", status_code=204)
async def revoke_invitation(invitation_id: uuid.UUID, c: Container = Depends(container),
                            p: Principal = Depends(require("org.members.manage", allow_frozen=True)),
                            tx: Tx = Depends(tenant_tx, scope="function")) -> None:
    require_human(p, "Withdrawing invitations")
    assert p.org_id is not None
    invitation = await service.revoke_invitation(c, p.org_id, invitation_id)
    await tx.audit("org.invitation_revoked", "invitation", invitation_id,
                   {"email": invitation["email"], "was": invitation["status"]})


# --- the invited person's side ---------------------------------------------------------------


@router.post("/invitations/preview")
async def preview_invitation(body: TokenIn, request: Request, c: Container = Depends(container)) -> dict[str, Any]:
    """What the invite page shows before sign-in. Possession of the emailed token is the only
    credential here, so the answer is deliberately small and changes nothing."""
    await _throttle(c, f"invite-preview:{client_ip(request) or 'unknown'}", 30, 60)
    invitation = service.assert_invitation_usable(await service.find_invitation(c, body.token))
    return {"workspace": invitation["org_name"], "role": invitation["role_name"],
            "invited_by": invitation["invited_by_name"], "email": invitation["email"],
            "expires_at": invitation["expires_at"], "membership_expires_at": invitation["membership_expires_at"]}


@router.post("/invitations/accept")
async def accept_invitation(body: TokenIn, c: Container = Depends(container),
                            p: Principal = Depends(current_principal)) -> dict[str, Any]:
    """Join the workspace. The caller may currently be in another workspace or in none; their
    session is switched to the one they just joined."""
    if p.session_id is None or p.api_key_id is not None:
        raise Forbidden("Invitations are accepted from a signed-in session.", code="interactive_session_required")
    await _throttle(c, f"invite-accept:{p.user_id}", 20, 300)
    invitation = await service.find_invitation(c, body.token)
    if invitation is not None and invitation["email"] != identity.normalize_email(p.email):
        # Checked before anything else is revealed about the invitation.
        raise Forbidden("This invitation was sent to a different email address. Sign in with that address to accept it.",
                        code="invitation_email_mismatch")
    invitation = service.assert_invitation_usable(invitation)
    if invitation["org_status"] != "active":
        raise Forbidden("This workspace is frozen pending a security review and cannot take new members right now.",
                        code="workspace_frozen", status=423)
    if invitation["membership_expires_at"] is not None and invitation["membership_expires_at"] <= service.now():
        # The access window it offered (e.g. a time-boxed audit) is already over.
        raise Conflict("The access this invitation offered has already ended. Ask for a new one.",
                       code="invitation_expired", status=410)
    org_id: uuid.UUID = invitation["org_id"]

    # Connection order is always tenant plane -> identity plane (same as every other org route).
    async with c.db.tenant(org_id, p.user_id, actor_kind="user", request_id=p.request_id, request_ip=p.ip,
                           session_id=p.session_id) as tx:
        await tx.lock(MEMBERS_LOCK)
        before = await controlling_count(tx)
        existing = await tx.fetch_one(
            "SELECT id, status FROM memberships WHERE org_id = app.current_org() AND user_id = %(u)s FOR UPDATE",
            {"u": p.user_id})
        params = {"u": p.user_id, "r": invitation["role_id"], "s": invitation["entity_scope"],
                  "l": invitation["approval_limit_minor"], "x": invitation["membership_expires_at"],
                  "by": invitation["invited_by"]}
        if existing is None:
            await tx.execute(
                "INSERT INTO memberships (org_id, user_id, role_id, status, entity_scope, approval_limit_minor, "
                " expires_at, invited_by) VALUES (app.current_org(), %(u)s, %(r)s, 'active', %(s)s, %(l)s, %(x)s, %(by)s)",
                params)
        elif existing["status"] == "active":
            raise Conflict("You are already a member of this workspace.", code="already_member")
        elif existing["status"] == "suspended":
            raise Forbidden("Your access to this workspace is suspended. Ask an administrator to reactivate it.",
                            code="member_suspended")
        else:  # previously removed (or a stale 'invited' row): the new invitation defines their access
            await tx.execute(
                "UPDATE memberships SET role_id = %(r)s, status = 'active', entity_scope = %(s)s, "
                "approval_limit_minor = %(l)s, expires_at = %(x)s, invited_by = %(by)s "
                "WHERE org_id = app.current_org() AND user_id = %(u)s", params)
        await tx.audit("org.member_joined", "member", p.user_id,
                       {"invitation_id": str(invitation["id"]), "role": invitation["role_key"],
                        "rejoined": existing is not None, "invited_by": str(invitation["invited_by"])})
        await tx.emit("org.member_joined", {"user_id": str(p.user_id), "role": invitation["role_key"],
                                            "invitation_id": str(invitation["id"])})
        await notify(tx, kind="org.member_joined", user_id=invitation["invited_by"], severity="success",
                     title=f"{p.full_name} joined", link="/settings/team",
                     body=f"{p.full_name} accepted your invitation and is now {invitation['role_name']}.")
        mode = await record_mode_change(tx, before, cause="member_joined")
        # Last step before commit: burn the token and move the session. If the invitation was
        # used or withdrawn in the meantime this raises and the membership above is rolled back.
        await service.consume_invitation(c, invitation["id"], user_id=p.user_id, session_id=p.session_id)
    return {"workspace": {"id": org_id, "name": invitation["org_name"]}, "role": invitation["role_key"],
            "membership_expires_at": invitation["membership_expires_at"], "mode_changed_to": mode}
