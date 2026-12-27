"""Membership, role and invitation rules shared by the org routers.

Two planes are involved and they are kept apart:

* **Tenant plane** (``Tx`` from ``tenant_tx``): memberships, roles, the audit trail. Every rule
  about *who may change whom* is decided here, under the workspace's ``MEMBERS_LOCK``.
* **Identity plane** (``c.db.auth()``): invitations, sessions, second factors. Tenant-facing SQL
  cannot reach these tables at all; the functions at the bottom of this file are the only
  org-module code that does.

Authority rules (enforced by ``assert_may_manage`` / ``assert_may_grant``):

1. Only an owner may grant the owner role or act on an owner.
2. Nobody may hand out, or act on, a role that holds permissions they do not hold themselves.
3. Nobody changes their own role, suspends or removes themselves through the admin routes.
4. A workspace always keeps one active owner (also enforced by a database trigger).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from koshai.core import security
from koshai.core.container import Container
from koshai.core.db import J, Tx
from koshai.core.deps import Principal
from koshai.core.errors import Conflict, Forbidden, Invalid, NotFound
from koshai.core.mailer import Mail
from koshai.modules.approvals import engine as approvals
from koshai.modules.identity import service as identity
from koshai.modules.org.common import clean_header, grants_approval, missing_permissions, notify, split_total

OWNER_ROLE_KEY = "owner"
INVITATION_DAYS = 7
AUDITOR_MAX_DAYS = 90

_ROLE_SQL = (
    "SELECT r.id, r.key, r.name, r.description, r.is_system, "
    "       coalesce((SELECT array_agg(rp.permission ORDER BY rp.permission) FROM role_permissions rp "
    "                  WHERE rp.role_id = r.id), '{}') AS permissions "
    "FROM roles r WHERE r.org_id = app.current_org() AND r.archived_at IS NULL "
)

_MEMBER_SQL = (
    "SELECT m.id AS membership_id, m.user_id, m.status, m.entity_scope, m.approval_limit_minor, m.expires_at, "
    "       m.role_id, r.key AS role_key, r.name AS role_name, u.full_name, u.email, "
    "       coalesce((SELECT array_agg(rp.permission) FROM role_permissions rp WHERE rp.role_id = r.id), '{}') "
    "         AS role_permissions "
    "FROM memberships m JOIN roles r ON r.org_id = m.org_id AND r.id = m.role_id JOIN users u ON u.id = m.user_id "
    "WHERE m.org_id = app.current_org() AND m.user_id = %(u)s "
)


def now() -> datetime:
    return datetime.now(UTC)


# ---------------------------------------------------------------------------------------
# Tenant plane: lookups
# ---------------------------------------------------------------------------------------


async def role_by_key(tx: Tx, key: str) -> dict[str, Any]:
    role = await tx.fetch_one(_ROLE_SQL + "AND r.key = %(k)s", {"k": key})
    if role is None:
        raise Invalid(f"There is no role '{key}' in this workspace.", code="unknown_role", details={"field": "role_key"})
    return role


async def role_by_id(tx: Tx, role_id: uuid.UUID, *, lock: bool = False) -> dict[str, Any]:
    role = await tx.fetch_one(_ROLE_SQL + "AND r.id = %(i)s" + (" FOR UPDATE OF r" if lock else ""), {"i": role_id})
    if role is None:
        raise NotFound("Role not found.")
    return role


async def member(tx: Tx, user_id: uuid.UUID, *, lock: bool = False) -> dict[str, Any]:
    """A current or suspended member. People who were removed are treated as not found."""
    row = await tx.fetch_one(_MEMBER_SQL + ("FOR UPDATE OF m" if lock else ""), {"u": user_id})
    if row is None or row["status"] == "removed":
        raise NotFound("Member not found.")
    return row


async def active_owner_count(tx: Tx) -> int:
    return int(await tx.fetch_val(
        "SELECT count(*) FROM memberships m JOIN roles r ON r.org_id = m.org_id AND r.id = m.role_id "
        "WHERE m.org_id = app.current_org() AND m.status = 'active' AND r.key = %(k)s AND r.is_system",
        {"k": OWNER_ROLE_KEY}) or 0)


async def assert_entities(tx: Tx, entity_scope: list[uuid.UUID] | None) -> list[uuid.UUID] | None:
    """Normalise an entity scope: None or [] = every entity; otherwise live entities of this workspace."""
    if not entity_scope:
        return None
    wanted = sorted(set(entity_scope), key=str)
    rows = await tx.fetch_all(
        "SELECT id FROM entities WHERE org_id = app.current_org() AND status = 'active' AND id = ANY (%(i)s)",
        {"i": wanted})
    if len(rows) != len(wanted):
        raise Invalid("The entity scope names an entity that does not exist or is archived.",
                      code="invalid_entity_scope", details={"field": "entity_scope"})
    return wanted


def assert_auditor_window(expires_at: datetime | None) -> None:
    """External auditors are always time-boxed: an end date, in the future, at most 90 days out."""
    if expires_at is None:
        raise Invalid("Auditor access is time-boxed: give it an end date (at most 90 days from now).",
                      code="auditor_expiry_required", details={"field": "expires_at"})
    if expires_at > now() + timedelta(days=AUDITOR_MAX_DAYS, minutes=5):
        raise Invalid(f"Auditor access can last at most {AUDITOR_MAX_DAYS} days. Extend it later if the audit runs on.",
                      code="auditor_expiry_too_long", details={"field": "expires_at"})


def assert_future(expires_at: datetime | None) -> None:
    if expires_at is not None:
        if expires_at.tzinfo is None:
            raise Invalid("Give the end date with a time zone (ISO 8601).", details={"field": "expires_at"})
        if expires_at <= now():
            raise Invalid("The end date must be in the future.", code="expiry_in_past", details={"field": "expires_at"})


# ---------------------------------------------------------------------------------------
# Tenant plane: authority
# ---------------------------------------------------------------------------------------


def assert_may_grant(p: Principal, role: dict[str, Any]) -> None:
    """May ``p`` hand this role to someone (invite, role change)?"""
    if role["key"] == OWNER_ROLE_KEY and role["is_system"] and p.role_key != OWNER_ROLE_KEY:
        raise Forbidden("Only an owner can make someone an owner.", code="owner_required")
    beyond = missing_permissions(p.permissions, role["permissions"])
    if beyond:
        raise Forbidden("You cannot grant a role that holds permissions you do not have yourself.",
                        code="privilege_escalation", details={"permissions": beyond})


def assert_may_manage(p: Principal, target: dict[str, Any], *, action: str) -> None:
    """May ``p`` act on this member at all (change role, suspend, remove, reset MFA ...)?"""
    if target["user_id"] == p.user_id:
        raise Forbidden(f"You cannot {action} yourself. Ask another administrator.", code="self_action")
    if target["role_key"] == OWNER_ROLE_KEY and p.role_key != OWNER_ROLE_KEY:
        raise Forbidden("Only an owner can change another owner's access.", code="owner_required")
    beyond = missing_permissions(p.permissions, target["role_permissions"])
    if beyond:
        raise Forbidden("This member's role holds permissions you do not have, so you cannot change their access.",
                        code="insufficient_authority", details={"permissions": beyond})


async def assert_actor_current(tx: Tx, p: Principal) -> None:
    """Call right after taking ``MEMBERS_LOCK``. The principal was resolved before the lock; if a
    competing request has since demoted, suspended or re-scoped the caller, their authority is
    stale and the action must not go through on it."""
    row = await tx.fetch_one(
        "SELECT m.status, (m.expires_at IS NOT NULL AND m.expires_at <= now()) AS expired, r.key, "
        "       coalesce((SELECT array_agg(rp.permission) FROM role_permissions rp WHERE rp.role_id = r.id), '{}') "
        "         AS permissions "
        "FROM memberships m JOIN roles r ON r.org_id = m.org_id AND r.id = m.role_id "
        "WHERE m.org_id = app.current_org() AND m.user_id = %(u)s", {"u": p.user_id})
    current = (row is not None and row["status"] == "active" and not row["expired"] and row["key"] == p.role_key
               and frozenset(row["permissions"]) == p.permissions)
    if not current:
        raise Conflict("Your own access changed a moment ago. Reload and try again.", code="access_changed")


async def assert_not_last_owner(tx: Tx, target: dict[str, Any], *, action: str) -> None:
    if target["role_key"] == OWNER_ROLE_KEY and target["status"] == "active" and await active_owner_count(tx) <= 1:
        raise Conflict(f"This is the only owner. Make someone else an owner before you {action}.",
                       code="last_owner")


# ---------------------------------------------------------------------------------------
# Tenant plane: side effects of losing access or approval authority
# ---------------------------------------------------------------------------------------


async def reroute_approvals(tx: Tx, user_id: uuid.UUID) -> int:
    """Take a person off every live approval step and make sure nothing is left stranded.

    The engine re-routes to the escalation proxy, then the owners. One case has nobody left: the
    workspace has shrunk back to a single approver who is also the submitter. Those requests are
    flagged to the submitter, who can withdraw and resubmit (it then self-approves in solo mode).
    """
    rerouted = await approvals.reroute_for_departed(tx, user_id)
    stranded = await tx.fetch_all(
        "SELECT r.id, r.title, r.submitted_by FROM approval_steps s JOIN approval_requests r ON r.id = s.request_id "
        "WHERE s.org_id = app.current_org() AND s.status = 'active' AND r.status = 'pending' "
        "AND cardinality(s.approver_ids) = 0")
    for request in stranded:
        await notify(tx, kind="approval.stranded", severity="warning", user_id=request["submitted_by"],
                     title="Nobody is left to approve this",
                     body=f"“{request['title']}” has no eligible approver any more. Withdraw it and submit it again.",
                     link=f"/approvals/{request['id']}")
        await tx.audit("approval.stranded", "approval_request", request["id"], {"departed": str(user_id)})
    return rerouted


async def narrow_live_approvals(tx: Tx, user_id: uuid.UUID, *, limit_minor: int | None,
                                scope: list[uuid.UUID] | None) -> int:
    """An approval limit was lowered or an entity scope narrowed: take the person off the live
    steps they are no longer entitled to sign, and hand those to the proxy / owners if nobody else
    is left. (The engine resolves limits when a step is activated; this keeps a later tightening
    from being ignored for requests already in flight.)"""
    if limit_minor is None and scope is None:
        return 0
    steps = await tx.fetch_all(
        "SELECT s.id, s.approver_ids, r.id AS rid, r.title, r.submitted_by "
        "FROM approval_steps s JOIN approval_requests r ON r.id = s.request_id "
        "WHERE s.org_id = app.current_org() AND s.status = 'active' AND r.status = 'pending' "
        "AND %(u)s = ANY (s.approver_ids) "
        "AND ((%(limit)s::bigint IS NOT NULL AND r.amount_minor > %(limit)s) "
        "  OR (%(scope)s::uuid[] IS NOT NULL AND r.entity_id IS NOT NULL AND NOT (r.entity_id = ANY (%(scope)s)))) "
        "FOR UPDATE OF s", {"u": user_id, "limit": limit_minor, "scope": scope})
    for step in steps:
        remaining = [a for a in step["approver_ids"] if a != user_id]
        if not remaining:
            remaining = await approvals._fallback(tx, {step["submitted_by"], user_id})
            for approver in remaining:
                await notify(tx, kind="approval.pending", user_id=approver, title="Approval re-routed to you",
                             body=step["title"], link=f"/approvals/{step['rid']}")
        await tx.execute("UPDATE approval_steps SET approver_ids = %(a)s WHERE id = %(i)s",
                         {"a": remaining, "i": step["id"]})
        await tx.audit("approval.rerouted", "approval_request", step["rid"],
                       {"narrowed": str(user_id), "now": [str(a) for a in remaining]})
        if not remaining:
            await notify(tx, kind="approval.stranded", severity="warning", user_id=step["submitted_by"],
                         title="Nobody is left to approve this",
                         body=f"“{step['title']}” has no eligible approver any more. Withdraw it and submit it again.",
                         link=f"/approvals/{step['rid']}")
    return len(steps)


async def release_seats(tx: Tx, user_id: uuid.UUID) -> dict[str, int]:
    """A member is gone for good: vacate their positions, unit ownerships, proxy role and delegations."""
    positions = await tx.execute(
        "UPDATE positions SET holder_user_id = NULL WHERE org_id = app.current_org() AND holder_user_id = %(u)s",
        {"u": user_id})
    units = await tx.execute(
        "UPDATE org_nodes SET owner_user_id = NULL WHERE org_id = app.current_org() AND owner_user_id = %(u)s",
        {"u": user_id})
    await drop_proxy_if_unfit(tx, user_id)
    delegations = await tx.execute(
        "UPDATE delegations SET revoked_at = now() WHERE org_id = app.current_org() AND revoked_at IS NULL "
        "AND ends_at > now() AND (from_user_id = %(u)s OR to_user_id = %(u)s)", {"u": user_id})
    return {"positions_vacated": positions, "units_released": units, "delegations_revoked": delegations}


async def drop_proxy_if_unfit(tx: Tx, user_id: uuid.UUID) -> bool:
    """The escalation proxy must be able to approve; clear the setting when they no longer can."""
    cleared = await tx.execute(
        "UPDATE organizations SET escalation_proxy_user_id = NULL WHERE id = app.current_org() "
        "AND escalation_proxy_user_id = %(u)s AND NOT app.is_controlling_member(%(u)s)", {"u": user_id})
    if cleared:
        await tx.audit("org.escalation_proxy_cleared", "organization", tx.ctx.org_id, {"user_id": str(user_id)})
        await notify(tx, kind="org.escalation_proxy_cleared", severity="warning", audience_permission="org.manage",
                     title="The escalation proxy was cleared", link="/settings/approvals",
                     body="The person set as escalation proxy can no longer approve. Overdue and orphaned "
                          "approvals now fall to the owners until you pick someone else.")
    return bool(cleared)


async def after_authority_change(tx: Tx, user_id: uuid.UUID, new_permissions: list[str]) -> int:
    """After a role change (or a role edit): if the person can no longer approve, re-route what waits on them."""
    if grants_approval(new_permissions):
        return 0
    await drop_proxy_if_unfit(tx, user_id)
    return await reroute_approvals(tx, user_id)


# ---------------------------------------------------------------------------------------
# Identity plane: invitations
# ---------------------------------------------------------------------------------------

_INVITATION_COLUMNS = (
    "i.id, i.org_id, i.email_normalized AS email, i.role_id, r.key AS role_key, r.name AS role_name, "
    "i.entity_scope, i.membership_expires_at, i.approval_limit_minor, i.invited_by, u.full_name AS invited_by_name, "
    "i.created_at, i.expires_at, i.accepted_at, i.revoked_at, "
    "CASE WHEN i.accepted_at IS NOT NULL THEN 'accepted' WHEN i.revoked_at IS NOT NULL THEN 'revoked' "
    "     WHEN i.expires_at <= now() THEN 'expired' ELSE 'pending' END AS status"
)
_INVITATION_FROM = "FROM invitations i JOIN roles r ON r.id = i.role_id JOIN users u ON u.id = i.invited_by "


async def create_invitation(c: Container, *, org_id: uuid.UUID, email: str, role_id: uuid.UUID,
                            entity_scope: list[uuid.UUID] | None, approval_limit_minor: int | None,
                            membership_expires_at: datetime | None, invited_by: uuid.UUID) -> tuple[dict[str, Any], str]:
    """Store a new invitation (replacing any pending one for the same address). Returns (row, token);
    only the SHA-256 of the token is kept, so the emailed link is the one and only copy."""
    token = security.new_token()
    async with c.db.auth() as atx:
        await atx.execute(
            "UPDATE invitations SET revoked_at = now() WHERE org_id = %(o)s AND email_normalized = %(e)s "
            "AND accepted_at IS NULL AND revoked_at IS NULL", {"o": org_id, "e": email})
        created = await atx.fetch_one(
            "INSERT INTO invitations (org_id, email_normalized, role_id, entity_scope, membership_expires_at, "
            " approval_limit_minor, token_hash, invited_by, expires_at) "
            "VALUES (%(o)s, %(e)s, %(r)s, %(s)s, %(x)s, %(a)s, %(h)s, %(by)s, now() + make_interval(days => %(d)s)) "
            "RETURNING id",
            {"o": org_id, "e": email, "r": role_id, "s": entity_scope, "x": membership_expires_at,
             "a": approval_limit_minor, "h": security.token_digest(token), "by": invited_by, "d": INVITATION_DAYS})
        assert created is not None
        row = await atx.fetch_one(
            f"SELECT {_INVITATION_COLUMNS} {_INVITATION_FROM} WHERE i.id = %(i)s", {"i": created["id"]})
        assert row is not None
    return row, token


async def list_invitations(c: Container, org_id: uuid.UUID, status: str | None, *, limit: int,
                           offset: int) -> tuple[list[dict[str, Any]], int]:
    async with c.db.auth() as atx:
        rows = await atx.fetch_all(
            f"SELECT x.*, count(*) OVER () AS total FROM (SELECT {_INVITATION_COLUMNS} "  # noqa: S608
            f"{_INVITATION_FROM} WHERE i.org_id = %(o)s) x "
            "WHERE (%(s)s::text IS NULL OR x.status = %(s)s) ORDER BY x.created_at DESC LIMIT %(l)s OFFSET %(off)s",
            {"o": org_id, "s": status, "l": limit, "off": offset})
    return split_total(rows)


async def pending_invitations_for_role(c: Container, org_id: uuid.UUID, role_id: uuid.UUID) -> int:
    async with c.db.auth() as atx:
        return int(await atx.fetch_val(
            "SELECT count(*) FROM invitations WHERE org_id = %(o)s AND role_id = %(r)s AND accepted_at IS NULL "
            "AND revoked_at IS NULL AND expires_at > now()", {"o": org_id, "r": role_id}) or 0)


async def revoke_invitation(c: Container, org_id: uuid.UUID, invitation_id: uuid.UUID) -> dict[str, Any]:
    async with c.db.auth() as atx:
        row = await atx.fetch_one(
            f"SELECT {_INVITATION_COLUMNS} {_INVITATION_FROM} "
            "WHERE i.id = %(i)s AND i.org_id = %(o)s FOR UPDATE OF i", {"i": invitation_id, "o": org_id})
        if row is None:
            raise NotFound("Invitation not found.")
        if row["status"] == "accepted":
            raise Conflict("This invitation was already accepted. Remove the member instead.", code="invitation_used")
        if row["status"] == "pending":
            await atx.execute("UPDATE invitations SET revoked_at = now() WHERE id = %(i)s", {"i": invitation_id})
        return row


async def rotate_invitation(c: Container, org_id: uuid.UUID, invitation_id: uuid.UUID) -> tuple[dict[str, Any], str]:
    """Re-send: issue a fresh token and a fresh 7 days. The link from the earlier email stops working."""
    token = security.new_token()
    async with c.db.auth() as atx:
        row = await atx.fetch_one(
            f"SELECT {_INVITATION_COLUMNS} {_INVITATION_FROM} "
            "WHERE i.id = %(i)s AND i.org_id = %(o)s FOR UPDATE OF i", {"i": invitation_id, "o": org_id})
        if row is None:
            raise NotFound("Invitation not found.")
        if row["status"] in ("accepted", "revoked"):
            raise Conflict(f"This invitation was already {row['status']}. Send a new one.",
                           code=f"invitation_{'used' if row['status'] == 'accepted' else 'revoked'}")
        fresh = await atx.fetch_one(
            "UPDATE invitations SET token_hash = %(h)s, expires_at = now() + make_interval(days => %(d)s) "
            "WHERE id = %(i)s RETURNING expires_at",
            {"h": security.token_digest(token), "d": INVITATION_DAYS, "i": invitation_id})
        assert fresh is not None
        row["expires_at"], row["status"] = fresh["expires_at"], "pending"
    return row, token


async def find_invitation(c: Container, token: str) -> dict[str, Any] | None:
    """Look an invitation up by its emailed token (no lock; used to explain and to pre-check)."""
    async with c.db.auth() as atx:
        return await atx.fetch_one(
            f"SELECT {_INVITATION_COLUMNS}, o.name AS org_name, o.status AS org_status "
            f"{_INVITATION_FROM} JOIN organizations o ON o.id = i.org_id WHERE i.token_hash = %(h)s",
            {"h": security.token_digest(token)})


def assert_invitation_usable(invitation: dict[str, Any] | None) -> dict[str, Any]:
    if invitation is None or invitation["org_status"] == "offboarded":
        raise NotFound("This invitation link is not valid. Ask for a new one.", code="invitation_invalid")
    status = invitation["status"]
    if status == "accepted":
        raise Conflict("This invitation has already been used.", code="invitation_used")
    if status == "revoked":
        raise Conflict("This invitation was withdrawn. Ask for a new one.", code="invitation_revoked", status=410)
    if status == "expired":
        raise Conflict("This invitation has expired. Ask for a new one.", code="invitation_expired", status=410)
    return invitation


async def consume_invitation(c: Container, invitation_id: uuid.UUID, *, user_id: uuid.UUID,
                             session_id: uuid.UUID) -> None:
    """Mark the invitation used and move the caller's session into the workspace — atomically, and
    only if the invitation is still pending (the row lock makes the token single-use under races)."""
    async with c.db.auth() as atx:
        row = await atx.fetch_one(
            "SELECT accepted_at, revoked_at, expires_at <= now() AS expired, org_id FROM invitations "
            "WHERE id = %(i)s FOR UPDATE", {"i": invitation_id})
        if row is None:
            raise NotFound("This invitation link is not valid. Ask for a new one.", code="invitation_invalid")
        if row["accepted_at"] is not None:
            raise Conflict("This invitation has already been used.", code="invitation_used")
        if row["revoked_at"] is not None:
            raise Conflict("This invitation was withdrawn. Ask for a new one.", code="invitation_revoked", status=410)
        if row["expired"]:
            raise Conflict("This invitation has expired. Ask for a new one.", code="invitation_expired", status=410)
        await atx.execute("UPDATE invitations SET accepted_at = now() WHERE id = %(i)s", {"i": invitation_id})
        await atx.execute("UPDATE sessions SET org_id = %(o)s WHERE id = %(s)s AND user_id = %(u)s",
                          {"o": row["org_id"], "s": session_id, "u": user_id})
        # The link reached their inbox: that is proof they control the address.
        await atx.execute("UPDATE users SET email_verified_at = coalesce(email_verified_at, now()) WHERE id = %(u)s",
                          {"u": user_id})


async def send_invitation_email(c: Container, invitation: dict[str, Any], token: str, *, org_name: str,
                                inviter_name: str) -> None:
    link = f"{c.settings.public_url.rstrip('/')}/invite/accept?token={token}"
    lines = [
        f"{inviter_name} invited you to join “{org_name}” on KoshAI as {invitation['role_name']}.",
        "",
        f"Accept within {INVITATION_DAYS} days:",
        link,
        "",
        "Sign in — or create your account — with this email address. Every sign-in needs an authenticator "
        "app (Google Authenticator, Authy, 1Password ...), which you will set up on the way in.",
    ]
    if invitation["membership_expires_at"] is not None:
        lines += ["", f"Your access will end on {invitation['membership_expires_at']:%d %b %Y}."]
    lines += ["", "This link works once. If you were not expecting it, you can ignore this email."]
    await c.mailer.send(Mail(
        to=invitation["email"],
        subject=clean_header(f"{inviter_name} invited you to {org_name} on KoshAI"),
        body="\n".join(lines)))


# ---------------------------------------------------------------------------------------
# Identity plane: sessions and second factors
# ---------------------------------------------------------------------------------------


async def end_access(c: Container, user_id: uuid.UUID, *, reason: str) -> int:
    """Sign a person out everywhere (suspension / removal)."""
    return await identity.revoke_sessions(c, user_id, reason=reason)


async def detach_session(c: Container, session_id: uuid.UUID, org_id: uuid.UUID) -> None:
    """After leaving a workspace, the session no longer points at it."""
    async with c.db.auth() as atx:
        await atx.execute("UPDATE sessions SET org_id = NULL WHERE id = %(s)s AND org_id = %(o)s",
                          {"s": session_id, "o": org_id})


async def reset_second_factor(c: Container, *, org_id: uuid.UUID, user_id: uuid.UUID, actor: Principal) -> int:
    """Owner-assisted recovery for someone who lost their authenticator AND their recovery codes.

    Refused when the person belongs to any other workspace: one workspace's admin must never be
    able to weaken the lock on another workspace's data. Clears TOTP and recovery codes and signs
    the person out everywhere; their password still works and the next sign-in asks for a new
    authenticator. Returns the number of sessions revoked.
    """
    async with c.db.auth() as atx:
        elsewhere = await atx.fetch_val(
            "SELECT count(*) FROM memberships m JOIN organizations o ON o.id = m.org_id "
            "WHERE m.user_id = %(u)s AND m.org_id <> %(o)s AND m.status <> 'removed' AND o.status <> 'offboarded'",
            {"u": user_id, "o": org_id})
        if elsewhere:
            raise Conflict(
                "This person also belongs to another workspace, so their authenticator cannot be reset from here. "
                "They can sign in with a recovery code, or contact KoshAI support.",
                code="member_in_other_workspaces")
        secrets = await atx.fetch_one("SELECT user_id FROM user_secrets WHERE user_id = %(u)s FOR UPDATE", {"u": user_id})
        if secrets is None:
            raise NotFound("Member not found.")
        await atx.execute(
            "UPDATE user_secrets SET totp_secret_enc = NULL, totp_pending_enc = NULL, totp_last_step = NULL, "
            "updated_at = now() WHERE user_id = %(u)s", {"u": user_id})
        await atx.execute("DELETE FROM recovery_codes WHERE user_id = %(u)s", {"u": user_id})
        await atx.execute("UPDATE users SET mfa_enrolled_at = NULL, second_lock_asked_at = NULL WHERE id = %(u)s", {"u": user_id})
        await atx.execute(
            "UPDATE auth_challenges SET consumed_at = now() WHERE user_id = %(u)s AND consumed_at IS NULL", {"u": user_id})
        revoked = await atx.execute(
            "UPDATE sessions SET revoked_at = now(), revoked_reason = 'mfa_reset' "
            "WHERE user_id = %(u)s AND revoked_at IS NULL", {"u": user_id})
        await atx.execute(
            "INSERT INTO login_events (user_id, event, success, ip, detail) "
            "VALUES (%(u)s, 'mfa.reset_by_admin', true, %(ip)s, %(d)s)",
            {"u": user_id, "ip": actor.ip, "d": J({"by": str(actor.user_id), "org_id": str(org_id)})})
    return revoked
