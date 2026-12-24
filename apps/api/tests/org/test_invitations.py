"""Invitations and the solo -> team graduation, through the real invite + accept flow."""

from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import UTC, datetime, timedelta

import pytest

from tests.helpers import API
from tests.org.util import LINES, age_step_up, audit_actions, emailed_token, error_code, invite, join


def _in(days: int) -> str:
    return (datetime.now(UTC) + timedelta(days=days)).isoformat()


async def test_solo_founder_graduates_to_a_team_the_moment_a_second_approver_accepts(world):
    founder = await world.founder()
    assert (await founder.ok("get", "/org"))["mode"] == "solo"
    alone = await founder.journal(LINES)
    assert alone["status"] == "posted" and alone["resolution"] == "solo_self_approved"

    cfo = await world.user("Meera CFO")
    invitation, token = await invite(world, founder, cfo.email, "finance_manager")
    assert invitation["status"] == "pending" and invitation["role_key"] == "finance_manager"
    # The token exists only in the email. The API never returns it; the database holds its SHA-256.
    assert token not in json.dumps(invitation) and "token" not in invitation
    stored = world.sql("SELECT token_hash FROM invitations WHERE id = %s", (invitation["id"],))[0][0]
    assert bytes(stored) == hashlib.sha256(token.encode()).digest()
    assert token not in str(world.sql("SELECT to_jsonb(i)::text FROM invitations i WHERE id = %s", (invitation["id"],)))

    # An open invitation changes nothing: still solo, still self-approving.
    assert (await founder.ok("get", "/org"))["mode"] == "solo"
    assert (await founder.journal(LINES))["status"] == "posted"
    assert (await founder.ok("get", "/org/invitations"))["total"] == 1

    # The invite page can show who is inviting, before sign-in, from the token alone.
    preview = await world.client().post(f"{API}/invitations/preview", json={"token": token})
    assert preview.status_code == 200 and preview.json()["workspace"] == "Acme Labs"
    assert preview.json()["role"] == "Finance manager" and preview.json()["invited_by"] == founder.name

    assert cfo.org_id is None
    joined = await cfo.ok("post", "/invitations/accept", {"token": token})
    assert joined["mode_changed_to"] == "team" and joined["role"] == "finance_manager"
    session = await cfo.refresh_session()   # the same session now lives in the new workspace
    assert cfo.org_id == founder.org_id and session["role"] == "finance_manager"

    workspace = await founder.ok("get", "/org")
    assert workspace["mode"] == "team" and workspace["counts"]["members"] == 2
    assert (await founder.ok("get", "/org/invitations"))["total"] == 0

    # From now on the founder's own journal waits for the other person.
    proposal = await founder.journal(LINES)
    assert proposal["status"] == "pending" and proposal["resolution"] == "default_dual_control"
    rid = proposal["approval_request_id"]
    own = await founder.post(f"/approvals/{rid}/decide", {"decision": "approve", "version": 1})
    assert own.status_code == 403
    assert world.sql("SELECT count(*) FROM journal_entries WHERE org_id = %s", (founder.org_id,))[0][0] == 2
    done = await cfo.ok("post", f"/approvals/{rid}/decide", {"decision": "approve", "version": 1})
    assert done["status"] == "approved"
    assert (await founder.ok("get", f"/ledger/proposals/{proposal['id']}"))["status"] == "posted"

    actions = audit_actions(world, founder)
    for expected in ("org.member_invited", "org.member_joined", "org.mode_changed"):
        assert expected in actions, expected
    mode = world.sql("SELECT detail FROM audit_log WHERE org_id = %s AND action = 'org.mode_changed'", (founder.org_id,))
    assert mode[0][0]["from"] == "solo" and mode[0][0]["to"] == "team"
    events = {r[0] for r in world.sql("SELECT type FROM events WHERE org_id = %s", (founder.org_id,))}
    assert {"org.member_invited", "org.member_joined", "org.mode_changed"} <= events
    kinds = [n["kind"] for n in (await founder.ok("get", "/notifications"))["items"]]
    assert "org.member_joined" in kinds and "org.mode_changed" in kinds
    assert world.sql("SELECT email_verified_at IS NOT NULL FROM users WHERE id = %s", (cfo.user_id,))[0][0]


@pytest.mark.security
async def test_invitation_only_works_for_the_invited_email_and_only_once(world):
    founder = await world.founder()
    invitee = await world.user("Ravi Invitee")
    stranger = await world.user("Mallory Stranger")
    _, token = await invite(world, founder, invitee.email, "accountant")

    # A forwarded or stolen link is useless to anyone else — and tells them nothing.
    wrong = await stranger.post("/invitations/accept", {"token": token})
    assert wrong.status_code == 403 and error_code(wrong) == "invitation_email_mismatch"
    assert invitee.email not in wrong.text and "Acme" not in wrong.text
    assert world.sql("SELECT count(*) FROM memberships WHERE user_id = %s", (stranger.user_id,))[0][0] == 0
    assert (await world.client().post(f"{API}/invitations/accept", json={"token": token})).status_code == 401
    garbage = await invitee.post("/invitations/accept", {"token": "x" * 43})
    assert garbage.status_code == 404 and error_code(garbage) == "invitation_invalid"

    # Two tabs clicking "accept" at once: one membership, one success.
    first, second = await asyncio.gather(invitee.post("/invitations/accept", {"token": token}),
                                         invitee.post("/invitations/accept", {"token": token}))
    assert sorted([first.status_code, second.status_code]) == [200, 409]
    assert world.sql("SELECT count(*) FROM memberships WHERE user_id = %s AND org_id = %s",
                     (invitee.user_id, founder.org_id))[0][0] == 1

    again = await invitee.post("/invitations/accept", {"token": token})
    assert again.status_code == 409 and error_code(again) in ("invitation_used", "already_member")
    still_wrong = await stranger.post("/invitations/accept", {"token": token})
    assert still_wrong.status_code == 403
    used = await world.client().post(f"{API}/invitations/preview", json={"token": token})
    assert used.status_code == 409 and error_code(used) == "invitation_used"

    # Inviting someone who is already in is refused; so is inviting a suspended member.
    dup = await founder.post("/org/invitations", {"email": invitee.email.upper(), "role_key": "accountant"})
    assert dup.status_code == 409 and error_code(dup) == "already_member"
    await founder.ok("post", f"/org/members/{invitee.user_id}/suspend")
    dup = await founder.post("/org/invitations", {"email": invitee.email, "role_key": "accountant"})
    assert dup.status_code == 409 and error_code(dup) == "member_suspended"


async def test_expired_revoked_and_replaced_invitations_stop_working(world):
    founder = await world.founder()
    invitee = await world.user("Ravi Invitee")
    invitation, token = await invite(world, founder, invitee.email, "accountant")
    expires = datetime.fromisoformat(invitation["expires_at"])
    assert timedelta(days=6, hours=23) < expires - datetime.now(UTC) <= timedelta(days=7)

    world.sql("UPDATE invitations SET expires_at = now() - interval '1 minute' WHERE id = %s", (invitation["id"],))
    late = await invitee.post("/invitations/accept", {"token": token})
    assert late.status_code == 410 and error_code(late) == "invitation_expired"
    assert (await founder.ok("get", "/org/invitations?status=expired"))["total"] == 1

    # Re-sending mints a new token; the old link is dead even though the invitation is live again.
    resent = await founder.ok("post", f"/org/invitations/{invitation['id']}/resend")
    assert resent["status"] == "pending"
    fresh = emailed_token(world, invitee.email)
    assert fresh != token
    old = await invitee.post("/invitations/accept", {"token": token})
    assert old.status_code == 404 and error_code(old) == "invitation_invalid"

    # Withdrawn.
    assert (await founder.delete(f"/org/invitations/{invitation['id']}")).status_code == 204
    revoked = await invitee.post("/invitations/accept", {"token": fresh})
    assert revoked.status_code == 410 and error_code(revoked) == "invitation_revoked"
    assert (await founder.post(f"/org/invitations/{invitation['id']}/resend")).status_code == 409

    # A second invitation to the same address replaces the first.
    _, one = await invite(world, founder, invitee.email, "accountant")
    _, two = await invite(world, founder, invitee.email, "approver")
    replaced = await invitee.post("/invitations/accept", {"token": one})
    assert replaced.status_code == 410 and error_code(replaced) == "invitation_revoked"
    assert (await invitee.ok("post", "/invitations/accept", {"token": two}))["role"] == "approver"
    assert world.sql("SELECT count(*) FROM memberships WHERE user_id = %s", (invitee.user_id,))[0][0] == 1
    assert {"org.invitation_resent", "org.invitation_revoked"} <= set(audit_actions(world, founder))


@pytest.mark.security
async def test_auditor_invitations_are_time_boxed_stepped_up_and_expire_for_real(world):
    founder = await world.founder()
    await founder.journal(LINES)
    auditor = await world.user("Anita Auditor")

    missing = await founder.post("/org/invitations", {"email": auditor.email, "role_key": "auditor"})
    assert missing.status_code == 422 and error_code(missing) == "auditor_expiry_required"
    too_long = await founder.post("/org/invitations", {"email": auditor.email, "role_key": "auditor", "expires_at": _in(120)})
    assert too_long.status_code == 422 and error_code(too_long) == "auditor_expiry_too_long"
    past = await founder.post("/org/invitations", {"email": auditor.email, "role_key": "auditor", "expires_at": _in(-1)})
    assert past.status_code == 422 and error_code(past) == "expiry_in_past"

    age_step_up(world, founder)
    stale = await founder.post("/org/invitations", {"email": auditor.email, "role_key": "auditor", "expires_at": _in(30)})
    assert stale.status_code == 403 and error_code(stale) == "step_up_required"
    assert world.sql("SELECT count(*) FROM invitations WHERE org_id = %s", (founder.org_id,))[0][0] == 0
    await founder.step_up()

    invitation, token = await invite(world, founder, auditor.email, "auditor", expires_at=_in(30))
    assert invitation["membership_expires_at"] is not None
    await auditor.ok("post", "/invitations/accept", {"token": token})
    await auditor.refresh_session()
    # An auditor is not an approver: the founder is still solo.
    assert (await founder.ok("get", "/org"))["mode"] == "solo"

    assert (await auditor.ok("get", "/ledger/journals"))["total"] == 1
    assert (await auditor.ok("get", "/org/members"))["total"] == 2
    assert (await auditor.ok("get", "/notifications")) == {"items": [], "total": 0, "unread": 0}
    denied = await auditor.post("/org/nodes", {"kind": "department", "code": "AUD", "name": "Audit"})
    assert denied.status_code == 403
    listed = (await founder.ok("get", "/org/members?role=auditor"))["items"][0]
    assert listed["expires_at"] is not None and listed["expired"] is False and listed["can_approve"] is False

    # The end date cannot be removed or pushed beyond 90 days later on either.
    cleared = await founder.patch(f"/org/members/{auditor.user_id}", {"expires_at": None})
    assert cleared.status_code == 422 and error_code(cleared) == "auditor_expiry_required"
    extended = await founder.patch(f"/org/members/{auditor.user_id}", {"expires_at": _in(200)})
    assert extended.status_code == 422 and error_code(extended) == "auditor_expiry_too_long"

    # Time passes.
    world.sql("UPDATE memberships SET expires_at = now() - interval '1 minute' WHERE user_id = %s", (auditor.user_id,))
    gone = await auditor.get("/ledger/journals")
    assert gone.status_code == 403 and error_code(gone) == "no_workspace"
    assert (await auditor.get("/org")).status_code == 403
    assert (await founder.ok("get", "/org/members?role=auditor"))["items"][0]["expired"] is True
    assert (await founder.ok("get", "/org"))["counts"]["members"] == 1
    # An invitation whose access window is already over cannot be accepted at all.
    second = await world.user("Late Auditor")
    late_invite, late_token = await invite(world, founder, second.email, "auditor", expires_at=_in(1))
    world.sql("UPDATE invitations SET membership_expires_at = now() - interval '1 minute' WHERE id = %s", (late_invite["id"],))
    late = await second.post("/invitations/accept", {"token": late_token})
    assert late.status_code == 410 and error_code(late) == "invitation_expired"


@pytest.mark.security
async def test_invitations_cannot_hand_out_more_than_the_inviter_has(world):
    founder = await world.founder()
    spare = await world.founder("Other Co")
    admin = await join(world, founder, "admin", "Arun Admin")
    someone = await world.user("Nina New")

    owner_invite = await admin.post("/org/invitations", {"email": someone.email, "role_key": "owner"})
    assert owner_invite.status_code == 403 and error_code(owner_invite) == "owner_required"
    unknown = await admin.post("/org/invitations", {"email": someone.email, "role_key": "superuser"})
    assert unknown.status_code == 422 and error_code(unknown) == "unknown_role"
    foreign_scope = await admin.post("/org/invitations", {
        "email": someone.email, "role_key": "accountant",
        "entity_scope": [str(world.sql("SELECT id FROM entities WHERE org_id = %s", (spare.org_id,))[0][0])]})
    assert foreign_scope.status_code == 422 and error_code(foreign_scope) == "invalid_entity_scope"
    restricted_owner = await founder.post("/org/invitations", {"email": someone.email, "role_key": "owner",
                                                              "expires_at": _in(10)})
    assert restricted_owner.status_code == 422 and error_code(restricted_owner) == "owner_must_be_unrestricted"

    # A capped approver with member-management rights cannot mint an uncapped one.
    world.sql("UPDATE memberships SET approval_limit_minor = 50000000 WHERE user_id = %s", (admin.user_id,))
    uncapped = await admin.post("/org/invitations", {"email": someone.email, "role_key": "approver"})
    assert uncapped.status_code == 403 and error_code(uncapped) == "privilege_escalation"
    higher = await admin.post("/org/invitations", {"email": someone.email, "role_key": "approver",
                                                   "approval_limit_minor": 50000001})
    assert higher.status_code == 403
    assert world.sql("SELECT count(*) FROM invitations WHERE email_normalized = %s", (someone.email,))[0][0] == 0

    entity = world.sql("SELECT id FROM entities WHERE org_id = %s", (founder.org_id,))[0][0]
    _, token = await invite(world, admin, someone.email, "approver", approval_limit_minor=10_000_00,
                            entity_scope=[str(entity)])
    await someone.ok("post", "/invitations/accept", {"token": token})
    row = world.sql("SELECT approval_limit_minor, entity_scope, invited_by FROM memberships WHERE user_id = %s",
                    (someone.user_id,))[0]
    assert row == (10_000_00, [entity], admin.user_id)

    # Members without the permission cannot invite or even see invitations.
    for path, body in (("/org/invitations", {"email": "x@example.com", "role_key": "employee"}),):
        assert (await someone.post(path, body)).status_code == 403
    assert (await someone.get("/org/invitations")).status_code == 403


async def test_a_removed_member_can_be_invited_back_with_fresh_terms(world):
    founder = await world.founder()
    member = await join(world, founder, "finance_manager", "Meera CFO")
    assert (await founder.delete(f"/org/members/{member.user_id}")).status_code == 204
    assert (await founder.ok("get", "/org"))["mode"] == "solo"
    assert (await member.get("/auth/session")).status_code == 401   # signed out everywhere

    _, token = await invite(world, founder, member.email, "accountant", approval_limit_minor=0)
    await member.login()
    assert member.org_id is None
    await member.ok("post", "/invitations/accept", {"token": token})
    session = await member.refresh_session()
    assert session["role"] == "accountant" and member.org_id == founder.org_id
    rows = world.sql("SELECT status, approval_limit_minor FROM memberships WHERE user_id = %s", (member.user_id,))
    assert rows == [("active", 0)]
    joined = world.sql("SELECT detail->>'rejoined' FROM audit_log WHERE org_id = %s AND action = 'org.member_joined' "
                       "ORDER BY seq DESC LIMIT 1", (founder.org_id,))
    assert joined[0][0] == "true"


async def test_someone_already_in_another_workspace_joins_and_can_switch_between_them(world):
    founder = await world.founder("Acme Labs")
    consultant = await world.founder("Rao & Co")
    own_org = consultant.org_id
    _, token = await invite(world, founder, consultant.email, "accountant")
    joined = await consultant.ok("post", "/invitations/accept", {"token": token})
    assert joined["workspace"]["name"] == "Acme Labs" and joined["mode_changed_to"] is None   # a preparer: still solo
    session = await consultant.refresh_session()
    assert consultant.org_id == founder.org_id and session["role"] == "accountant"
    assert (await consultant.patch("/org", {"name": "Not mine to rename"})).status_code == 403

    workspaces = await consultant.ok("get", "/auth/workspaces")
    assert {w["name"]: w["role_key"] for w in workspaces["items"]} == {"Acme Labs": "accountant", "Rao & Co": "owner"}
    await consultant.ok("post", "/auth/workspaces/switch", {"org_id": str(own_org)})
    await consultant.refresh_session()
    assert consultant.org_id == own_org and (await consultant.ok("get", "/org"))["name"] == "Rao & Co"
    # Being an owner at home gives no extra power in the other workspace, and vice versa.
    assert (await consultant.get(f"/org/members/{founder.user_id}")).status_code == 404
    assert (await founder.get(f"/org/members/{consultant.user_id}")).status_code == 200
