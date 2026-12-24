"""Audit and Trust module tests."""

from __future__ import annotations

from datetime import date, timedelta

import pytest


@pytest.mark.asyncio
async def test_audit_run_chains_sample_and_export(world) -> None:
    founder = await world.founder("founder-audit@example.com")

    # Run audit
    run = await founder.ok("post", "/audit/runs", {}, status=201)
    assert run["status"] in ("completed", "completed_with_errors")

    runs = await founder.ok("get", "/audit/runs")
    assert runs["total"] >= 1

    # Verify chains (ledger + audit_log)
    chains = await founder.ok("get", "/audit/verify-chains")
    assert chains["ok"] is True
    assert chains["ledger"]["ok"] is True
    assert chains["audit_log"]["ok"] is True

    # Sampling
    today = date.today()
    sample = await founder.ok(
        "get",
        f"/audit/sample?date_from={(today - timedelta(days=30)).isoformat()}&date_to={today.isoformat()}&size=10",
    )
    assert "selection_digest" in sample

    # Audit log + CSV export
    log_page = await founder.ok("get", "/audit/log")
    assert log_page["total"] >= 1
    csv_resp = await founder.get("/audit/log/export")
    assert csv_resp.status_code == 200
    assert "seq,at,actor_kind" in csv_resp.text


@pytest.mark.asyncio
async def test_trust_incidents_containment_and_isolation(world) -> None:
    alice = await world.founder("alice-trust@example.com")
    bob = await world.founder("bob-trust@example.com")

    # Open an incident -> CERT-In / DPDP clocks computed from statutory_rules
    inc = await alice.ok(
        "post",
        "/trust/incidents",
        {
            "title": "Suspicious API key usage",
            "severity": "SEV-1",
            "personal_data_affected": True,
        },
        status=201,
    )
    assert inc["number"] == 1
    assert "certin" in inc["deadlines"]
    assert inc["deadlines"]["certin"]["verification_status"] == "unverified"

    # Cross-tenant isolation
    r_bob = await bob.get(f"/trust/incidents/{inc['id']}")
    assert r_bob.status_code == 404

    # Containment: freeze workspace (fresh step-up from signup is active)
    frozen = await alice.ok(
        "post",
        "/trust/contain",
        {"action": "freeze", "reason": "Investigating incident", "incident_id": inc["id"]},
    )
    assert frozen["changed"] is True

    # While frozen, normal writes are blocked, but unfreeze (allow_frozen=True) works
    r_blocked = await alice.post("/audit/runs", {})
    assert r_blocked.status_code == 423

    unfrozen = await alice.ok(
        "post",
        "/trust/contain",
        {"action": "unfreeze", "reason": "Cleared", "incident_id": inc["id"]},
    )
    assert unfrozen["changed"] is True

    closed = await alice.ok(
        "patch",
        f"/trust/incidents/{inc['id']}",
        {"status": "closed", "not_reportable_reason": "False alarm after review"},
    )
    assert closed["status"] == "closed"
