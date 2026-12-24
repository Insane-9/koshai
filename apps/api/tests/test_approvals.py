"""Solo -> team graduation, maker-checker, quorum, delegation, escalation, optimistic locking."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta

import psycopg
import pytest

from tests.helpers import cr, dr

TODAY = date.today().isoformat()
LINES = [dr("rent_expense", 5000), cr("bank_primary", 5000)]


async def _pending(actor, **extra):
    proposal = await actor.journal(LINES, **extra)
    assert proposal["status"] == "pending" and proposal["approval_status"] == "pending"
    return proposal


async def test_adding_a_second_approver_switches_on_dual_control_instantly(world):
    founder = await world.founder()
    solo = await founder.journal(LINES)
    assert solo["status"] == "posted" and solo["resolution"] == "solo_self_approved"
    marker = world.sql("SELECT detail->>'marker' FROM audit_log WHERE org_id = %s AND action = 'approval.self_approved'",
                       (founder.org_id,))
    assert marker and marker[0][0] == "solo_self_approved"

    cfo = await world.member(founder, "finance_manager", "Meera CFO")
    proposal = await _pending(founder)
    assert proposal["resolution"] == "default_dual_control" and proposal["posted_entry_id"] is None

    request_id = proposal["approval_request_id"]
    own = await founder.post(f"/approvals/{request_id}/decide", {"decision": "approve", "version": 1})
    assert own.status_code == 403 and own.json()["error"]["code"] in ("sod_violation", "not_an_approver")

    inbox = (await cfo.ok("get", "/approvals"))["items"]
    assert [i["id"] for i in inbox] == [request_id]
    done = await cfo.ok("post", f"/approvals/{request_id}/decide", {"decision": "approve", "version": 1})
    assert done["status"] == "approved"
    posted = await founder.ok("get", f"/ledger/proposals/{proposal['id']}")
    assert posted["status"] == "posted" and posted["posted_entry_id"]


async def test_database_refuses_unapproved_postings_once_a_team_exists(world):
    founder = await world.founder()
    await world.member(founder, "finance_manager", "Meera CFO")
    accounts = {a["system_key"]: a["id"] for a in (await founder.ok("get", "/ledger/accounts"))["items"]}
    entity = world.sql("SELECT id FROM entities WHERE org_id = %s", (founder.org_id,))[0][0]
    async with world.container.db.tenant(founder.org_id, founder.user_id) as tx:
        with pytest.raises(psycopg.Error) as exc:
            await tx.fetch_val("SELECT app.post_journal(%(p)s)", {"p": psycopg.types.json.Jsonb({
                "entity_id": str(entity), "entry_date": TODAY, "narration": "sneaky",
                "lines": [{"account_id": accounts["rent_expense"], "debit_minor": 1},
                          {"account_id": accounts["bank_primary"], "credit_minor": 1}]})})
    assert exc.value.sqlstate == "KX040"


async def test_two_approvers_clicking_at_once_cannot_both_complete_the_step(world):
    founder = await world.founder()
    a = await world.member(founder, "finance_manager", "Approver One")
    b = await world.member(founder, "admin", "Approver Two")
    proposal = await _pending(founder)
    rid = proposal["approval_request_id"]
    r1, r2 = await asyncio.gather(
        a.post(f"/approvals/{rid}/decide", {"decision": "approve", "version": 1}),
        b.post(f"/approvals/{rid}/decide", {"decision": "approve", "version": 1}))
    codes = sorted([r1.status_code, r2.status_code])
    assert codes == [200, 409], codes
    assert world.sql("SELECT count(*) FROM journal_entries WHERE org_id = %s", (founder.org_id,))[0][0] == 1
    assert world.sql("SELECT count(*) FROM approval_decisions WHERE request_id = %s", (rid,))[0][0] == 1


async def test_rejection_needs_a_reason_and_posts_nothing(world):
    founder = await world.founder()
    cfo = await world.member(founder, "finance_manager", "Meera CFO")
    proposal = await _pending(founder)
    rid = proposal["approval_request_id"]
    assert (await cfo.post(f"/approvals/{rid}/decide", {"decision": "reject", "version": 1})).status_code == 422
    await cfo.ok("post", f"/approvals/{rid}/decide", {"decision": "reject", "version": 1, "comment": "No receipt attached"})
    assert (await founder.ok("get", f"/ledger/proposals/{proposal['id']}"))["status"] == "rejected"
    assert world.sql("SELECT count(*) FROM journal_entries WHERE org_id = %s", (founder.org_id,))[0][0] == 0


async def test_policy_with_amount_threshold_quorum_and_sequential_steps(world):
    founder = await world.founder()
    a = await world.member(founder, "finance_manager", "Fin One")
    b = await world.member(founder, "finance_manager", "Fin Two")
    await world.member(founder, "accountant", "Acc Maker")
    await founder.step_up()
    await founder.ok("post", "/approval-policies", {
        "name": "Large journals", "subject_type": "journal", "priority": 10,
        "conditions": {"min_amount_minor": 100_000_00},
        "steps": [{"mode": "quorum", "quorum": 2, "approvers": [{"type": "role", "ref": "finance_manager"}]},
                  {"mode": "any", "approvers": [{"type": "role", "ref": "owner"}]}]}, status=201)
    maker = await world.member(founder, "accountant", "Asha Maker")
    proposal = await maker.journal([dr("fixed_assets", 250000), cr("bank_primary", 250000)], narration="Server rack")
    rid = proposal["approval_request_id"]
    detail = await a.ok("get", f"/approvals/{rid}")
    assert detail["resolution"] == "policy" and len(detail["steps"]) == 2 and detail["requires_step_up"] is True

    stale = await a.post(f"/approvals/{rid}/decide", {"decision": "approve", "version": 1})
    world.sql("UPDATE sessions SET step_up_at = NULL, mfa_verified_at = now() - interval '1 hour' WHERE user_id = %s", (b.user_id,))
    assert stale.status_code == 200 and stale.json()["status"] == "pending"   # 1 of 2
    needs_totp = await b.post(f"/approvals/{rid}/decide", {"decision": "approve", "version": 2})
    assert needs_totp.status_code == 403 and needs_totp.json()["error"]["code"] == "step_up_required"
    await b.step_up()
    second = await b.ok("post", f"/approvals/{rid}/decide", {"decision": "approve", "version": 2})
    assert second["status"] == "pending" and second["current_step"] == 2
    await founder.step_up()
    final = await founder.ok("post", f"/approvals/{rid}/decide", {"decision": "approve", "version": 3})
    assert final["status"] == "approved"
    assert (await founder.ok("get", f"/ledger/proposals/{proposal['id']}"))["status"] == "posted"


async def test_delegation_one_hop_no_loops_and_never_for_your_own_submission(world):
    founder = await world.founder()
    cfo = await world.member(founder, "finance_manager", "Meera CFO")
    acting = await world.member(founder, "accountant", "Arjun Acting")
    ends = (datetime.now(UTC) + timedelta(days=7)).isoformat()

    await cfo.ok("post", "/delegations", {"to_user_id": str(acting.user_id), "ends_at": ends, "reason": "On leave"}, status=201)
    # Limit the pool to the CFO so only the delegation can satisfy the step.
    await founder.step_up()
    await founder.ok("post", "/approval-policies", {
        "name": "CFO signs journals", "subject_type": "journal",
        "steps": [{"mode": "any", "approvers": [{"type": "user", "ref": str(cfo.user_id)}]}]}, status=201)

    proposal = await _pending(founder)
    rid = proposal["approval_request_id"]
    inbox = (await acting.ok("get", "/approvals"))["items"]
    assert inbox and inbox[0]["via_delegation"] is True
    world.sql("INSERT INTO role_permissions (org_id, role_id, permission) SELECT m.org_id, m.role_id, 'approvals.decide' "
              "FROM memberships m WHERE m.user_id = %s ON CONFLICT DO NOTHING", (acting.user_id,))
    await acting.refresh_session()
    done = await acting.ok("post", f"/approvals/{rid}/decide", {"decision": "approve", "version": 1})
    assert done["status"] == "approved" and done["decisions"][0]["on_behalf_of"] == str(cfo.user_id)

    loop = await acting.post("/delegations", {"to_user_id": str(cfo.user_id), "ends_at": ends})
    assert loop.status_code in (403, 422)
    with pytest.raises(psycopg.Error) as exc:   # and at the database, whatever the API thinks
        world.sql("INSERT INTO delegations (org_id, from_user_id, to_user_id, ends_at) VALUES (%s, %s, %s, now() + interval '3 days')",
                  (founder.org_id, acting.user_id, cfo.user_id))
    assert exc.value.sqlstate == "KX022"

    # The acting approver submits something: the delegation must not let them approve their own work.
    own = await acting.journal(LINES, narration="self-serve attempt")
    r = await acting.post(f"/approvals/{own['approval_request_id']}/decide", {"decision": "approve", "version": 1})
    assert r.status_code == 403 and r.json()["error"]["code"] == "sod_violation"


async def test_org_and_reporting_cycles_are_rejected_by_the_database(world):
    founder = await world.founder()
    org, entity = founder.org_id, world.sql("SELECT id FROM entities WHERE org_id = %s", (founder.org_id,))[0][0]
    n1, n2 = (world.sql("INSERT INTO org_nodes (org_id, entity_id, kind, code, name) VALUES (%s, %s, 'department', %s, %s) RETURNING id",
                        (org, entity, code, code))[0][0] for code in ("ENG", "PLAT"))
    world.sql("UPDATE org_nodes SET parent_id = %s WHERE id = %s", (n1, n2))
    with pytest.raises(psycopg.Error) as exc:
        world.sql("UPDATE org_nodes SET parent_id = %s WHERE id = %s", (n2, n1))
    assert exc.value.sqlstate == "KX020"
    p1, p2 = (world.sql("INSERT INTO positions (org_id, title) VALUES (%s, %s) RETURNING id", (org, t))[0][0] for t in ("A", "B"))
    world.sql("UPDATE positions SET reports_to_id = %s WHERE id = %s", (p1, p2))
    with pytest.raises(psycopg.Error) as exc:
        world.sql("UPDATE positions SET reports_to_id = %s WHERE id = %s", (p2, p1))
    assert exc.value.sqlstate == "KX021"


async def test_departed_approver_and_timeouts_reroute_instead_of_stranding(world):
    from koshai.modules.approvals import engine

    founder = await world.founder()
    cfo = await world.member(founder, "finance_manager", "Meera CFO")
    maker = await world.member(founder, "accountant", "Asha Maker")
    await founder.step_up()
    await founder.ok("post", "/approval-policies", {
        "name": "CFO only", "subject_type": "journal",
        "steps": [{"mode": "any", "approvers": [{"type": "user", "ref": str(cfo.user_id)}], "escalate_after_hours": 1}]}, status=201)
    proposal = await _pending(maker)
    rid = proposal["approval_request_id"]

    # CFO leaves mid-flight.
    world.sql("UPDATE memberships SET status = 'suspended' WHERE user_id = %s", (cfo.user_id,))
    async with world.container.db.tenant(founder.org_id, founder.user_id) as tx:
        assert await engine.reroute_for_departed(tx, cfo.user_id) == 1
    assert [i["id"] for i in (await founder.ok("get", "/approvals"))["items"]] == [rid]

    # A vacant seat at submission time falls through to the owner as well.
    second = await _pending(maker, narration="while CFO is away")
    approvers = world.sql("SELECT approver_ids FROM approval_steps WHERE request_id = %s", (second["approval_request_id"],))[0][0]
    assert approvers == [founder.user_id]

    # Timeout escalation marks the step and never duplicates approvers.
    world.sql("UPDATE approval_steps SET escalate_at = now() - interval '1 minute' WHERE request_id = %s", (rid,))
    async with world.container.db.tenant(founder.org_id, None) as tx:
        assert await engine.escalate_overdue(tx) == 1
    assert world.sql("SELECT escalated, approver_ids FROM approval_steps WHERE request_id = %s", (rid,))[0] == (True, [founder.user_id])
    await founder.ok("post", f"/approvals/{rid}/decide", {"decision": "approve", "version": 1})


async def test_approval_limit_excludes_under_authorised_approvers(world):
    founder = await world.founder()
    junior = await world.member(founder, "approver", "Junior Lead", approval_limit_minor=10_000_00)
    maker = await world.member(founder, "accountant", "Asha Maker")
    small = await maker.journal([dr("office_expense", 5000), cr("bank_primary", 5000)])
    big = await maker.journal([dr("office_expense", 50000), cr("bank_primary", 50000)])
    pool = lambda p: set(world.sql("SELECT approver_ids FROM approval_steps WHERE request_id = %s", (p["approval_request_id"],))[0][0])  # noqa: E731
    assert junior.user_id in pool(small) and junior.user_id not in pool(big) and founder.user_id in pool(big)


async def test_custom_role_with_approval_rights_takes_part_in_default_dual_control(world):
    """Default dual control is "anyone else who may approve" — not a fixed list of system roles."""
    founder = await world.founder()
    role_id = world.sql("INSERT INTO roles (org_id, key, name) VALUES (%s, 'controller', 'Controller') RETURNING id",
                        (founder.org_id,))[0][0]
    for perm in ("approvals.read", "approvals.decide", "ledger.read"):
        world.sql("INSERT INTO role_permissions (org_id, role_id, permission) VALUES (%s, %s, %s)", (founder.org_id, role_id, perm))
    controller = await world.member(founder, "controller", "Kiran Controller")
    assert (await founder.ok("get", "/auth/session"))["workspace"]["mode"] == "team"
    proposal = await _pending(founder)
    pool = world.sql("SELECT approver_ids FROM approval_steps WHERE request_id = %s", (proposal["approval_request_id"],))[0][0]
    assert pool == [controller.user_id]
    done = await controller.ok("post", f"/approvals/{proposal['approval_request_id']}/decide", {"decision": "approve", "version": 1})
    assert done["status"] == "approved"


async def test_authority_is_rechecked_at_decision_time(world):
    founder = await world.founder()
    lead = await world.member(founder, "approver", "Leela Lead")
    maker = await world.member(founder, "accountant", "Asha Maker")
    proposal = await maker.journal([dr("office_expense", 50000), cr("bank_primary", 50000)])
    rid = proposal["approval_request_id"]
    # After the step was activated, the lead's limit is cut below the amount.
    world.sql("UPDATE memberships SET approval_limit_minor = 100000 WHERE user_id = %s", (lead.user_id,))
    r = await lead.post(f"/approvals/{rid}/decide", {"decision": "approve", "version": 1})
    assert r.status_code == 403 and r.json()["error"]["code"] == "not_an_approver"
    await founder.ok("post", f"/approvals/{rid}/decide", {"decision": "approve", "version": 1})


async def test_books_are_segregated_across_an_entity_conversion(world):
    founder = await world.founder()
    old = world.sql("SELECT id FROM entities WHERE org_id = %s", (founder.org_id,))[0][0]
    cutover = date.today()
    new = world.sql("INSERT INTO entities (org_id, name, entity_type, converted_from_entity_id, books_start_date) "
                    "VALUES (%s, 'Acme Pvt Ltd', 'pvt_ltd', %s, %s) RETURNING id", (founder.org_id, old, cutover))[0][0]
    before = (cutover - timedelta(days=1)).isoformat()
    on_old = await founder.post("/ledger/journals", {"entry_date": cutover.isoformat(), "narration": "late on old", "entity_id": str(old), "lines": LINES})
    assert on_old.status_code == 422 and on_old.json()["error"]["code"] == "outside_entity_books"
    early_new = await founder.post("/ledger/journals", {"entry_date": before, "narration": "early on new", "entity_id": str(new), "lines": LINES})
    assert early_new.status_code == 422 and early_new.json()["error"]["code"] == "outside_entity_books"
    await founder.journal(LINES, on=cutover, entity_id=str(new))
