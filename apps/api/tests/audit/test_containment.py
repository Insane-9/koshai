"""Containment, manual and automatic: tamper → critical finding + SEV-1 + freeze (and the
response still works while frozen); an RLS-violation burst → SEV-2 + only that user's
sessions revoked; every manual action is step-up protected, idempotent and audited."""

from __future__ import annotations

import pytest

from koshai.modules.audit import service, trust
from tests.audit.util import drain, expense, expire_step_up, findings, live_sessions, org_status, run_audit

pytestmark = pytest.mark.security


async def test_tamper_is_critical_opens_sev1_freezes_and_response_works_while_frozen(world, admin_conn) -> None:
    founder = await world.founder("Tampered Pvt Ltd")
    for amount in (100, 200, 300):
        await expense(founder, amount)
    admin_conn.execute("ALTER TABLE ledger_lines DISABLE TRIGGER USER")
    try:  # a rogue DBA quietly inflates entry #2
        admin_conn.execute(
            "UPDATE ledger_lines SET debit_minor = debit_minor + 5000, "
            " credit_minor = credit_minor + CASE WHEN credit_minor > 0 THEN 5000 ELSE 0 END "
            "WHERE org_id = %s AND entry_id = (SELECT id FROM journal_entries WHERE org_id = %s AND seq = 2) "
            "AND debit_minor > 0",
            (founder.org_id, founder.org_id))
    finally:
        admin_conn.execute("ALTER TABLE ledger_lines ENABLE TRIGGER USER")

    run = await run_audit(founder, "ledger_chain", "audit_chain")
    assert run["detectors"]["ledger_chain"]["findings"] == 1
    [finding] = await findings(founder, "ledger_chain")
    assert finding["severity"] == "critical" and finding["evidence"]["first_bad_seq"] == 2
    assert finding["evidence"]["database"]["ok"] is False and finding["evidence"]["independent"]["ok"] is False
    assert (await findings(founder, "audit_chain")) == []
    assert (await founder.ok("get", "/audit/verify-chains"))["ok"] is False

    await drain(world)  # the chain_mismatch security event reaches the trust reactions
    assert org_status(world, founder) == "frozen"
    [incident] = (await founder.ok("get", "/trust/incidents"))["items"]
    assert incident["severity"] == "SEV-1" and incident["source"] == "automated"
    assert incident["trigger_kind"] == "chain_mismatch"
    detail = await founder.ok("get", f"/trust/incidents/{incident['id']}")
    kinds = [(t["kind"], t["detail"].get("action")) for t in detail["timeline"]]
    assert ("trigger", None) in kinds and ("automated_action", "freeze") in kinds
    assert ("automated_action", "snapshot") in kinds
    assert world.sql("SELECT count(*) FROM notifications WHERE org_id = %s AND user_id = %s AND kind = 'security.alert'",
                     (founder.org_id, founder.user_id))[0][0] >= 1

    # Repeats do not stack incidents nor undo a responder's decisions.
    async with world.container.db.tenant(founder.org_id, actor_kind="system") as tx:  # the nightly job re-checks
        await service.run_audit(world.container, tx, trigger_kind="scheduled")
    await drain(world)
    assert (await founder.ok("get", "/trust/incidents"))["total"] == 1

    # Frozen: ordinary writes are refused, the response is not.
    blocked = await founder.post("/audit/runs", {})
    assert blocked.status_code == 423
    keys = await founder.ok("post", "/trust/containment/revoke-api-keys",
                            {"reason": "Rotate machine credentials", "incident_id": incident["id"]})
    assert keys["action"] == "revoke_api_keys"
    q = await founder.ok("post", "/trust/containment/quarantine-integrations",
                         {"reason": "Cut external feeds", "incident_id": incident["id"]})
    assert q["changed"] is True
    again = await founder.ok("post", "/trust/containment/quarantine-integrations",
                             {"reason": "Cut external feeds", "incident_id": incident["id"]})
    assert again["changed"] is False  # idempotent
    assert world.sql("SELECT count(*) FROM events WHERE org_id = %s AND type = 'trust.connectors_quarantined'",
                     (founder.org_id,))[0][0] == 1
    await founder.ok("patch", f"/trust/incidents/{incident['id']}", {"status": "contained", "note": "Frozen, keys cut"})

    # Unfreezing needs a fresh authenticator code.
    expire_step_up(world, founder)
    r = await founder.post("/trust/containment/unfreeze", {"reason": "Restored from backup"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "step_up_required"
    assert org_status(world, founder) == "frozen"
    await founder.step_up()
    unfrozen = await founder.ok("post", "/trust/containment/unfreeze",
                                {"reason": "Restored from backup", "incident_id": incident["id"]})
    assert unfrozen["changed"] is True and org_status(world, founder) == "active"
    audited = await founder.ok("get", "/audit/log?action=trust.containment_executed&limit=50")
    assert {i["subject_id"] for i in audited["items"]} >= {"freeze", "snapshot", "revoke_api_keys",
                                                          "quarantine_connectors", "unfreeze"}


async def test_containment_actions_are_step_up_idempotent_and_role_checked(world) -> None:
    founder = await world.founder("Contain Pvt Ltd")
    teammate = await world.member(founder, "finance_manager", name="Tara Finance")
    other_tenant = await world.founder("Contain Other LLP")

    first = await founder.ok("post", "/trust/containment/freeze", {"reason": "Drill"})
    second = await founder.ok("post", "/trust/containment/freeze", {"reason": "Drill"})
    assert first["changed"] is True and second["changed"] is False
    assert org_status(world, other_tenant) == "active"

    revoke = await founder.ok("post", "/trust/containment/revoke-sessions", {"reason": "Sign everyone out"})
    assert revoke["result"]["kept_current_session"] is True and revoke["result"]["revoked_sessions"] >= 1
    assert live_sessions(world, teammate.user_id) == 0
    assert live_sessions(world, founder.user_id) >= 1 and live_sessions(world, other_tenant.user_id) >= 1
    assert (await founder.ok("post", "/trust/containment/revoke-sessions", {"reason": "Again"}))["changed"] is False

    await founder.ok("post", "/trust/contain", {"action": "unfreeze", "reason": "Drill over"})
    state = await founder.ok("get", "/trust/containment")
    assert state["frozen"] is False and len(state["recent"]) == 5

    await teammate.login()
    for path in ("/trust/containment/freeze", "/trust/containment/revoke-api-keys"):
        assert (await teammate.post(path, {"reason": "not allowed"})).status_code == 403
    expire_step_up(world, founder)
    assert (await founder.post("/trust/containment/revoke-api-keys", {"reason": "stale"})).status_code == 403


async def test_rls_violation_burst_opens_sev2_and_signs_out_only_that_user(world) -> None:
    founder = await world.founder("Burst Pvt Ltd")
    snoop = await world.member(founder, "accountant", name="Sneha Snoop")
    colleague = await world.member(founder, "finance_manager", name="Kiran Colleague")
    for _ in range(trust.RLS_BURST_COUNT - 1):
        world.sql("INSERT INTO security_events (org_id, kind, severity, user_id, detail) "
                  "VALUES (%s, 'rls_violation', 'high', %s, '{}')", (founder.org_id, snoop.user_id))
    await drain(world)
    assert (await founder.ok("get", "/trust/incidents"))["total"] == 0  # below the burst size
    assert live_sessions(world, snoop.user_id) == 1

    for _ in range(2):  # the burst is reached, and one more arrives
        world.sql("INSERT INTO security_events (org_id, kind, severity, user_id, detail) "
                  "VALUES (%s, 'rls_violation', 'high', %s, '{}')", (founder.org_id, snoop.user_id))
    await drain(world)
    [incident] = (await founder.ok("get", "/trust/incidents"))["items"]
    assert incident["severity"] == "SEV-2" and incident["trigger_kind"] == "rls_violation_burst"
    assert live_sessions(world, snoop.user_id) == 0
    assert (await snoop.get("/audit/log")).status_code == 401
    assert live_sessions(world, colleague.user_id) == 1 and live_sessions(world, founder.user_id) >= 1
    assert (await colleague.get("/ledger/accounts")).status_code == 200
    assert org_status(world, founder) == "active"
    detail = await founder.ok("get", f"/trust/incidents/{incident['id']}")
    automated = [t for t in detail["timeline"] if t["kind"] == "automated_action"]
    assert automated and automated[0]["detail"]["action"] == "revoke_user_sessions"
    assert automated[0]["detail"]["user_id"] == str(snoop.user_id)
    assert len([t for t in detail["timeline"] if t["kind"] == "trigger"]) == 2  # one per event at/after the burst


async def test_audit_log_tamper_is_a_critical_finding_too(world, admin_conn) -> None:
    founder = await world.founder("Rewritten Trail Pvt Ltd")
    await expense(founder, 100)
    admin_conn.execute("ALTER TABLE audit_log DISABLE TRIGGER USER")
    try:  # someone with database access rewrites history in the audit trail
        admin_conn.execute("UPDATE audit_log SET action = 'org.nothing_happened' WHERE org_id = %s AND seq = 1",
                           (founder.org_id,))
    finally:
        admin_conn.execute("ALTER TABLE audit_log ENABLE TRIGGER USER")
    chains = await founder.ok("get", "/audit/verify-chains")
    assert chains["ok"] is False and chains["audit_log"]["first_bad_seq"] == 1
    assert chains["audit_log"]["database"]["ok"] is False and chains["ledger"]["ok"] is True
    await run_audit(founder, "audit_chain")
    [finding] = await findings(founder, "audit_chain")
    assert finding["severity"] == "critical" and finding["evidence"]["chain"] == "audit"
    await drain(world)
    assert org_status(world, founder) == "frozen"
    assert (await founder.ok("get", "/trust/incidents"))["items"][0]["severity"] == "SEV-1"
