"""Members: role changes, owner protections, suspension mid-approval, access attributes, MFA reset."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import psycopg
import pytest

from koshai.core import security
from tests.helpers import Actor, cr, dr
from tests.org.util import LINES, age_step_up, audit_actions, error_code, join

pytestmark = pytest.mark.security


async def test_owner_role_is_guarded_and_nobody_edits_their_own_role(world):
    founder = await world.founder()
    admin = await world.member(founder, "admin", "Arun Admin")
    clerk = await world.member(founder, "accountant", "Asha Clerk")

    # Only an owner hands out — or touches — the owner role.
    grant = await admin.put(f"/org/members/{clerk.user_id}/role", {"role_key": "owner"})
    assert grant.status_code == 403 and error_code(grant) == "owner_required"
    for attempt in (admin.put(f"/org/members/{founder.user_id}/role", {"role_key": "accountant"}),
                    admin.post(f"/org/members/{founder.user_id}/suspend"),
                    admin.delete(f"/org/members/{founder.user_id}"),
                    admin.post(f"/org/members/{founder.user_id}/reset-mfa"),
                    admin.patch(f"/org/members/{founder.user_id}", {"approval_limit_minor": 1})):
        r = await attempt
        assert r.status_code == 403 and error_code(r) == "owner_required", r.text

    # Nobody changes their own role, whatever their rank.
    for actor, role in ((founder, "admin"), (admin, "owner"), (admin, "employee")):
        r = await actor.put(f"/org/members/{actor.user_id}/role", {"role_key": role})
        assert r.status_code == 403 and error_code(r) == "self_role_change", r.text
    assert (await founder.post(f"/org/members/{founder.user_id}/suspend")).status_code == 403
    assert (await founder.delete(f"/org/members/{founder.user_id}")).status_code == 403
    assert (await founder.patch(f"/org/members/{founder.user_id}", {"approval_limit_minor": None})).status_code == 403

    # Members without the permission cannot administer anyone; unknown people are simply not found.
    assert (await clerk.put(f"/org/members/{admin.user_id}/role", {"role_key": "employee"})).status_code == 403
    assert (await clerk.post(f"/org/members/{admin.user_id}/suspend")).status_code == 403
    outsider = await world.user("Olga Outsider")
    assert (await founder.put(f"/org/members/{outsider.user_id}/role", {"role_key": "admin"})).status_code == 404

    # The only owner cannot leave, and the database refuses to lose its last owner whatever the API thinks.
    leave = await founder.post("/org/leave")
    assert leave.status_code == 409 and error_code(leave) == "last_owner"
    for statement in ("UPDATE memberships SET status = 'suspended' WHERE org_id = %s AND user_id = %s",
                      "DELETE FROM memberships WHERE org_id = %s AND user_id = %s",
                      "UPDATE memberships SET role_id = (SELECT id FROM roles WHERE org_id = memberships.org_id "
                      "AND key = 'admin') WHERE org_id = %s AND user_id = %s"):
        with pytest.raises(psycopg.Error) as exc:
            world.sql(statement, (founder.org_id, founder.user_id))
        assert exc.value.sqlstate == "KX023", statement

    # A role change needs a fresh authenticator code and lands on the member's next request.
    age_step_up(world, founder)
    stale = await founder.put(f"/org/members/{clerk.user_id}/role", {"role_key": "finance_manager"})
    assert stale.status_code == 403 and error_code(stale) == "step_up_required"
    await founder.step_up()
    assert (await clerk.get("/approval-policies")).status_code == 200
    assert (await clerk.post("/ledger/periods/00000000-0000-0000-0000-000000000000/status", {"status": "locked"})).status_code == 403
    changed = await founder.ok("put", f"/org/members/{clerk.user_id}/role", {"role_key": "finance_manager"})
    assert changed["role_key"] == "finance_manager" and changed["can_approve"] is True
    assert (await clerk.post("/ledger/periods/00000000-0000-0000-0000-000000000000/status", {"status": "locked"})).status_code == 404
    assert "org.member_role_changed" in audit_actions(world, founder)
    assert "org.role_changed" in [n["kind"] for n in (await clerk.ok("get", "/notifications"))["items"]]

    # With a second owner, either may step the other down — but never both at once.
    promoted = await founder.ok("put", f"/org/members/{admin.user_id}/role", {"role_key": "owner"})
    assert promoted["role_key"] == "owner"
    await admin.step_up()
    a, b = await asyncio.gather(founder.put(f"/org/members/{admin.user_id}/role", {"role_key": "admin"}),
                                admin.put(f"/org/members/{founder.user_id}/role", {"role_key": "admin"}))
    assert sorted([a.status_code, b.status_code]) == [200, 409], (a.text, b.text)
    owners = world.sql("SELECT count(*) FROM memberships m JOIN roles r ON r.id = m.role_id "
                       "WHERE m.org_id = %s AND r.key = 'owner' AND m.status = 'active'", (founder.org_id,))
    assert owners[0][0] == 1


async def test_nobody_can_act_on_a_member_who_outranks_them(world):
    founder = await world.founder()
    await founder.ok("post", "/org/roles", {"name": "People ops", "key": "people_ops",
                                            "permissions": ["org.read", "org.members.manage"]}, status=201)
    hr = await world.member(founder, "people_ops", "Hema HR")
    admin = await world.member(founder, "admin", "Arun Admin")
    employee = await world.member(founder, "employee", "Esha Employee")

    # HR may manage members, but not ones holding powers HR does not have — in either direction.
    for attempt in (hr.post(f"/org/members/{admin.user_id}/suspend"),
                    hr.delete(f"/org/members/{admin.user_id}"),
                    hr.put(f"/org/members/{admin.user_id}/role", {"role_key": "employee"})):
        r = await attempt
        assert r.status_code == 403 and error_code(r) == "insufficient_authority", r.text
    up = await hr.put(f"/org/members/{employee.user_id}/role", {"role_key": "admin"})
    assert up.status_code == 403 and error_code(up) == "insufficient_authority"
    # 'employee' holds capture/payroll permissions HR lacks, so HR cannot touch them either; a peer role is fine.
    await founder.ok("post", "/org/roles", {"name": "Viewer", "key": "viewer", "permissions": ["org.read"]}, status=201)
    viewer = await world.member(founder, "viewer", "Vik Viewer")
    escalate = await hr.put(f"/org/members/{viewer.user_id}/role", {"role_key": "finance_manager"})
    assert escalate.status_code == 403 and error_code(escalate) == "privilege_escalation"
    ok = await hr.ok("put", f"/org/members/{viewer.user_id}/role", {"role_key": "people_ops"})
    assert ok["role_key"] == "people_ops"
    assert world.sql("SELECT r.key FROM memberships m JOIN roles r ON r.id = m.role_id WHERE m.user_id = %s",
                     (admin.user_id,))[0][0] == "admin"


async def test_suspending_an_approver_mid_flight_reroutes_to_the_owner_and_kills_their_session(world):
    founder = await world.founder()
    cfo = await join(world, founder, "finance_manager", "Meera CFO")
    maker = await join(world, founder, "accountant", "Asha Maker")
    await founder.step_up()
    await founder.ok("post", "/approval-policies", {
        "name": "CFO signs journals", "subject_type": "journal",
        "steps": [{"mode": "any", "approvers": [{"type": "user", "ref": str(cfo.user_id)}]}]}, status=201)
    await founder.ok("patch", "/org", {"escalation_proxy_user_id": str(cfo.user_id)})
    seat = await founder.ok("post", "/org/positions", {"title": "CFO", "holder_user_id": str(cfo.user_id)}, status=201)

    proposal = await maker.journal(LINES)
    rid = proposal["approval_request_id"]
    assert world.sql("SELECT approver_ids FROM approval_steps WHERE request_id = %s", (rid,))[0][0] == [cfo.user_id]
    assert (await cfo.ok("get", "/approvals"))["total"] == 1

    suspended = await founder.ok("post", f"/org/members/{cfo.user_id}/suspend", {"reason": "Left without notice"})
    assert suspended["status"] == "suspended"
    # Their open session is dead, and signing in again leads nowhere.
    assert (await cfo.get("/auth/session")).status_code == 401
    assert (await cfo.get("/approvals")).status_code == 401
    await cfo.login()
    assert cfo.org_id is None and (await cfo.get("/org")).status_code == 403
    late = await cfo.post(f"/approvals/{rid}/decide", {"decision": "approve", "version": 1})
    assert late.status_code == 403

    # Nothing is stranded: the request now waits on the owner, who is told so.
    assert world.sql("SELECT approver_ids FROM approval_steps WHERE request_id = %s", (rid,))[0][0] == [founder.user_id]
    assert [i["id"] for i in (await founder.ok("get", "/approvals"))["items"]] == [rid]
    assert "Approval re-routed to you" in [n["title"] for n in (await founder.ok("get", "/notifications"))["items"]]
    workspace = await founder.ok("get", "/org")
    assert workspace["escalation_proxy"] is None and workspace["counts"]["suspended_members"] == 1
    detail = world.sql("SELECT detail FROM audit_log WHERE org_id = %s AND action = 'org.member_suspended'",
                       (founder.org_id,))[0][0]
    assert detail["approvals_rerouted"] == 1 and detail["sessions_revoked"] >= 1 and detail["reason"] == "Left without notice"
    assert "approval.rerouted" in audit_actions(world, founder)

    done = await founder.ok("post", f"/approvals/{rid}/decide", {"decision": "approve", "version": 1})
    assert done["status"] == "approved"
    assert (await maker.ok("get", f"/ledger/proposals/{proposal['id']}"))["status"] == "posted"

    # Suspension keeps the seat; a suspended person cannot be suspended twice, only reactivated.
    assert (await founder.ok("get", f"/org/positions/{seat['id']}"))["holder"]["active"] is False
    assert (await founder.post(f"/org/members/{cfo.user_id}/suspend")).status_code == 409
    back = await founder.ok("post", f"/org/members/{cfo.user_id}/reactivate")
    assert back["status"] == "active"
    await cfo.login()
    assert cfo.org_id == founder.org_id and (await cfo.get("/org")).status_code == 200
    assert (await founder.post(f"/org/members/{cfo.user_id}/reactivate")).status_code == 409

    # Removal is final for the seat: it becomes vacant, delegations end, and they vanish from the list.
    ends = (datetime.now(UTC) + timedelta(days=7)).isoformat()
    delegation = await cfo.ok("post", "/delegations", {"to_user_id": str(founder.user_id), "ends_at": ends}, status=201)
    assert (await founder.delete(f"/org/members/{cfo.user_id}")).status_code == 204
    assert world.sql("SELECT revoked_at IS NOT NULL FROM delegations WHERE id = %s", (delegation["id"],))[0][0]
    assert (await founder.ok("get", f"/org/positions/{seat['id']}"))["vacant"] is True
    assert cfo.user_id not in [m["user_id"] for m in (await founder.ok("get", "/org/members"))["items"]]
    assert (await founder.ok("get", "/org/members?status=removed"))["total"] == 1
    assert (await founder.get(f"/org/members/{cfo.user_id}")).status_code == 404
    assert (await cfo.get("/auth/session")).status_code == 401


async def test_shrinking_back_to_one_approver_never_leaves_a_request_without_an_owner(world):
    founder = await world.founder()
    cfo = await join(world, founder, "finance_manager", "Meera CFO")
    proposal = await founder.journal(LINES)   # waits on the CFO — the only other approver
    rid = proposal["approval_request_id"]
    await founder.ok("post", f"/org/members/{cfo.user_id}/suspend")
    # The founder is now the only person who can approve. The request is not stranded: it comes back
    # to them, and confirming it is recorded as a solo self-approval (the one SoD exception).
    assert (await founder.ok("get", "/org"))["mode"] == "solo"
    assert (await founder.ok("get", "/auth/session"))["workspace"]["mode"] == "solo"
    inbox = (await founder.ok("get", "/notifications"))["items"]
    assert not [n for n in inbox if n["kind"] == "approval.stranded"]
    assert [n["title"] for n in inbox if n["kind"] == "org.mode_changed"] == ["Back to solo mode", "Dual control is now on"]
    assert [i["id"] for i in (await founder.ok("get", "/approvals"))["items"]] == [rid]
    done = await founder.ok("post", f"/approvals/{rid}/decide", {"decision": "approve", "version": 1})
    assert done["status"] == "approved" and done["resolution"] == "solo_self_approved"
    assert (await founder.ok("get", f"/ledger/proposals/{proposal['id']}"))["status"] == "posted"
    marker = world.sql("SELECT detail->>'marker' FROM audit_log WHERE org_id = %s AND action = 'approval.approved' "
                       "ORDER BY id DESC LIMIT 1", (founder.org_id,))
    assert marker[0][0] == "solo_self_approved"
    again = await founder.journal(LINES)
    assert again["status"] == "posted" and again["resolution"] == "solo_self_approved"


async def test_demotion_and_tighter_limits_take_approvals_away_from_people_who_can_no_longer_sign(world):
    founder = await world.founder()
    senior = await world.member(founder, "approver", "Sana Senior")
    maker = await world.member(founder, "accountant", "Asha Maker")
    await founder.step_up()
    await founder.ok("post", "/approval-policies", {
        "name": "Senior signs", "subject_type": "journal",
        "steps": [{"mode": "any", "approvers": [{"type": "user", "ref": str(senior.user_id)}]}]}, status=201)
    small = await maker.journal([dr("office_expense", 500), cr("bank_primary", 500)])
    big = await maker.journal([dr("office_expense", 90000), cr("bank_primary", 90000)])
    pool = lambda p: world.sql("SELECT approver_ids FROM approval_steps WHERE request_id = %s",  # noqa: E731
                               (p["approval_request_id"],))[0][0]
    assert pool(small) == [senior.user_id] and pool(big) == [senior.user_id]

    # Cap the approver at ₹10,000: the ₹90,000 request moves on, the ₹500 one stays.
    capped = await founder.ok("patch", f"/org/members/{senior.user_id}", {"approval_limit_minor": 10_000_00})
    assert capped["approval_limit_minor"] == 10_000_00
    assert pool(small) == [senior.user_id] and pool(big) == [founder.user_id]
    # Demote them out of approving altogether: the rest follows.
    await founder.ok("put", f"/org/members/{senior.user_id}/role", {"role_key": "employee"})
    assert pool(small) == [founder.user_id]
    assert (await senior.post(f"/approvals/{small['approval_request_id']}/decide",
                              {"decision": "approve", "version": 1})).status_code == 403

    # Limits and scope must be real: negative amounts, foreign or archived entities are refused.
    assert (await founder.patch(f"/org/members/{maker.user_id}", {"approval_limit_minor": -1})).status_code == 422
    other = await world.founder("Other Co")
    foreign = world.sql("SELECT id FROM entities WHERE org_id = %s", (other.org_id,))[0][0]
    scoped = await founder.patch(f"/org/members/{maker.user_id}", {"entity_scope": [str(foreign)]})
    assert scoped.status_code == 422 and error_code(scoped) == "invalid_entity_scope"
    own = world.sql("SELECT id FROM entities WHERE org_id = %s", (founder.org_id,))[0][0]
    ok = await founder.ok("patch", f"/org/members/{maker.user_id}", {"entity_scope": [str(own)]})
    assert ok["entity_scope"] == [str(own)]
    assert (await founder.ok("patch", f"/org/members/{maker.user_id}", {"entity_scope": []}))["entity_scope"] is None
    assert "org.member_access_updated" in audit_actions(world, founder)


async def test_owner_assisted_mfa_reset_is_stepped_up_scoped_and_forces_re_enrolment(world):
    founder = await world.founder()
    member = await join(world, founder, "accountant", "Lata Lostphone")
    admin = await world.member(founder, "admin", "Arun Admin")

    age_step_up(world, founder)
    stale = await founder.post(f"/org/members/{member.user_id}/reset-mfa")
    assert stale.status_code == 403 and error_code(stale) == "step_up_required"
    assert world.sql("SELECT totp_secret_enc IS NOT NULL FROM user_secrets WHERE user_id = %s", (member.user_id,))[0][0]
    await founder.step_up()

    # Someone who also belongs to another workspace is off limits: one admin must not weaken another tenant's lock.
    elsewhere = await world.founder("Their Own Co")
    world.sql("INSERT INTO memberships (org_id, user_id, role_id, status) SELECT %s, %s, id, 'active' FROM roles "
              "WHERE org_id = %s AND key = 'accountant'", (founder.org_id, elsewhere.user_id, founder.org_id))
    refused = await founder.post(f"/org/members/{elsewhere.user_id}/reset-mfa")
    assert refused.status_code == 409 and error_code(refused) == "member_in_other_workspaces"
    assert world.sql("SELECT totp_secret_enc IS NOT NULL FROM user_secrets WHERE user_id = %s", (elsewhere.user_id,))[0][0]
    assert (await elsewhere.get("/auth/session")).status_code == 200
    # Not for yourself, not for people above you, not for strangers.
    assert (await founder.post(f"/org/members/{founder.user_id}/reset-mfa")).status_code == 403
    assert error_code(await admin.post(f"/org/members/{founder.user_id}/reset-mfa")) == "owner_required"
    stranger = await world.user("Sam Stranger")
    assert (await founder.post(f"/org/members/{stranger.user_id}/reset-mfa")).status_code == 404
    assert world.sql("SELECT totp_secret_enc IS NOT NULL FROM user_secrets WHERE user_id = %s", (stranger.user_id,))[0][0]

    done = await founder.ok("post", f"/org/members/{member.user_id}/reset-mfa")
    assert done["mfa_reset"] is True and done["sessions_revoked"] >= 1
    secrets = world.sql("SELECT totp_secret_enc, totp_pending_enc, totp_last_step, password_hash IS NOT NULL "
                        "FROM user_secrets WHERE user_id = %s", (member.user_id,))[0]
    assert secrets == (None, None, None, True)
    assert world.sql("SELECT count(*) FROM recovery_codes WHERE user_id = %s", (member.user_id,))[0][0] == 0
    assert world.sql("SELECT mfa_enrolled_at FROM users WHERE id = %s", (member.user_id,))[0][0] is None
    assert (await member.get("/auth/session")).status_code == 401
    assert "org.member_mfa_reset" in audit_actions(world, founder)
    assert world.sql("SELECT count(*) FROM security_events WHERE org_id = %s AND kind = 'mfa_reset_by_admin'",
                     (founder.org_id,))[0][0] == 1
    assert any(m.to == member.email and "authenticator" in m.subject for m in world.container.mailer.outbox)

    # The old authenticator and recovery codes are worthless; the password alone gets no session.
    fresh = Actor(world, world.client(), member.email, member.name)
    step1 = await fresh.post("/auth/login", {"email": member.email, "password": member.password})
    assert step1.status_code == 200 and step1.json()["next"] == "mfa_enroll"
    assert (await fresh.get("/auth/session")).status_code == 401
    old_code = await fresh.post("/auth/mfa/verify", {"code": security.current_totp(member.totp_secret)})
    assert old_code.status_code == 401
    old_recovery = await fresh.post("/auth/mfa/verify", {"code": member.recovery_codes[0]})
    assert old_recovery.status_code == 401
    setup = await fresh.ok("post", "/auth/mfa/totp/begin")
    assert setup["secret"] != member.totp_secret
    await fresh.ok("post", "/auth/mfa/totp/confirm", {"code": security.current_totp(setup["secret"])})
    session = await fresh.refresh_session()
    assert fresh.org_id == founder.org_id and session["role"] == "accountant"


async def test_a_member_can_leave_and_expired_access_hands_its_approvals_over(world):
    from koshai.modules.org import hooks

    founder = await world.founder()
    contractor = await world.member(founder, "approver", "Kabir Contractor")
    maker = await world.member(founder, "accountant", "Asha Maker")
    await founder.step_up()
    await founder.ok("post", "/approval-policies", {
        "name": "Contractor signs", "subject_type": "journal",
        "steps": [{"mode": "any", "approvers": [{"type": "user", "ref": str(contractor.user_id)}]}]}, status=201)
    proposal = await maker.journal(LINES)
    rid = proposal["approval_request_id"]

    # Their time-boxed access runs out while a request is waiting on them.
    world.sql("UPDATE memberships SET expires_at = now() - interval '1 minute' WHERE user_id = %s", (contractor.user_id,))
    async with world.container.db.tenant(founder.org_id, None) as tx:
        await hooks.sweep_expired_access(world.container, tx, {})
    assert world.sql("SELECT approver_ids FROM approval_steps WHERE request_id = %s", (rid,))[0][0] == [founder.user_id]
    async with world.container.db.tenant(founder.org_id, None) as tx:
        await hooks.sweep_expired_access(world.container, tx, {})   # idempotent
    assert audit_actions(world, founder).count("org.member_access_expired") == 1

    # Leaving is self-service: the seat empties, the session falls out of the workspace.
    seat = await founder.ok("post", "/org/positions", {"title": "Bookkeeper", "holder_user_id": str(maker.user_id)},
                            status=201)
    assert (await maker.post("/org/leave")).status_code == 204
    await maker.refresh_session()
    assert maker.org_id is None
    assert (await founder.ok("get", f"/org/positions/{seat['id']}"))["vacant"] is True
    assert "org.member_left" in audit_actions(world, founder)
    assert world.sql("SELECT status FROM memberships WHERE user_id = %s", (maker.user_id,))[0][0] == "removed"
