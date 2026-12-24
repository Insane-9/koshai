"""Continuous-audit detectors: each one fires on what it is meant to catch, stays quiet on
legitimate data, explains itself with evidence, and updates (not duplicates) on re-runs."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from koshai.modules.audit import stats
from tests.audit.util import expense, findings, run_audit, tune
from tests.helpers import cr, dr


def _benford_amounts(n: int) -> list[int]:
    """Log-uniform amounts between ₹1,000 and ₹10,00,000 (a low-discrepancy sequence): Benford by construction."""
    golden = 0.6180339887498949
    return [int(10 ** (3 + 3 * ((i * golden) % 1))) for i in range(1, n + 1)]


# --- Benford ----------------------------------------------------------------------------


def test_benford_statistics_conforming_vs_fabricated() -> None:
    conforming = stats.benford(stats.benford_counts([a * 100 for a in _benford_amounts(1000)]))
    assert conforming.sample_size == 1000
    assert conforming.chi_square < 20.09 and conforming.mad < 0.015
    fabricated = stats.benford(stats.benford_counts([(400_000 + i * 397) * 100 for i in range(250)]))
    assert fabricated.chi_square > 20.09 and fabricated.mad > 0.015
    assert fabricated.most_over_represented() == 4
    rows = fabricated.distribution()
    assert [r["digit"] for r in rows] == list(range(1, 10))
    assert rows[3]["observed_pct"] == 100.0 and rows[3]["expected_pct"] == pytest.approx(9.69, abs=0.01)


async def test_benford_conforming_population_passes(world) -> None:
    founder = await world.founder("Benford Honest Pvt Ltd")
    for i, rupees in enumerate(_benford_amounts(210)):
        await expense(founder, rupees, narration=f"Purchase {i}")
    report = await founder.ok("get", "/audit/benford?population=expense_debits")
    analysis = report["items"][0]
    assert analysis["sample_size"] == 210 and analysis["verdict"] == "conforming"
    assert len(analysis["digits"]) == 9
    run = await run_audit(founder, "benford")
    assert run["detectors"]["benford"]["status"] == "ok"
    assert await findings(founder, "benford") == []


async def test_benford_fabricated_population_is_flagged_with_evidence(world) -> None:
    founder = await world.founder("Benford Cooked Pvt Ltd")
    for i in range(210):  # amounts clustered between ₹4 lakh and ₹5 lakh
        await expense(founder, 400_000 + i * 397, narration=f"Consulting {i}")
    run = await run_audit(founder, "benford")
    assert run["detectors"]["benford"]["stats"]["expense_debits"]["verdict"] == "nonconforming"
    flagged = {f["dedupe_key"].split(":")[0]: f for f in await findings(founder, "benford")}
    finding = flagged["expense_debits"]
    assert finding["severity"] == "high"
    ev = finding["evidence"]
    assert ev["most_over_represented_digit"] == 4 and ev["sample_size"] == 210
    assert ev["chi_square"] > ev["chi_square_threshold"] and ev["mad"] > ev["mad_threshold"]
    assert ev["digits"][3]["observed_pct"] == 100.0 and ev["examples"]
    assert "Benford" in finding["title"] and finding["explanation"]

    again = await run_audit(founder, "benford")  # a re-run updates, never duplicates
    assert again["findings_new"] == 0 and again["findings_updated"] >= 1
    same = [f for f in await findings(founder, "benford") if f["dedupe_key"] == finding["dedupe_key"]]
    assert len(same) == 1 and same[0]["seen_count"] == 2 and same[0]["id"] == finding["id"]


async def test_benford_tiny_sample_is_skipped_not_judged(world) -> None:
    founder = await world.founder("Benford Tiny LLP")
    for i in range(5):
        await expense(founder, 450_000 + i, narration=f"Tiny {i}")
    run = await run_audit(founder, "benford")
    assert run["detectors"]["benford"]["status"] == "skipped"
    assert run["detectors"]["benford"]["stats"]["expense_debits"]["verdict"] == "insufficient_sample"
    assert await findings(founder, "benford") == []


# --- split threshold ----------------------------------------------------------------------


async def _band(founder, rupees: int) -> None:
    await founder.ok("post", "/approval-policies", {
        "name": "Large spend", "subject_type": "*", "conditions": {"min_amount_minor": rupees * 100},
        "steps": [{"approvers": [{"type": "role", "ref": "owner"}]}]}, status=201)


async def test_split_threshold_flags_pieces_under_a_band(world) -> None:
    founder = await world.founder("Split Pvt Ltd")
    await _band(founder, 100_000)
    await expense(founder, 60_000, narration="Laptops part 1")
    await expense(founder, 70_000, narration="Laptops part 2")
    await run_audit(founder, "split_threshold")
    [finding] = await findings(founder, "split_threshold")
    ev = finding["evidence"]
    assert ev["threshold_minor"] == 100_000 * 100 and ev["total_minor"] == 130_000 * 100
    assert len(ev["requests"]) == 2 and ev["grouped_by"] == "user"
    assert finding["subject_user_id"] == str(founder.user_id)
    assert "approval band" in finding["title"] and "Splitting" in finding["explanation"]


async def test_split_threshold_ignores_one_legitimate_bulk_purchase(world) -> None:
    founder = await world.founder("Bulk Pvt Ltd")
    await _band(founder, 100_000)
    await expense(founder, 60_000, narration="Monitors")
    await expense(founder, 150_000, narration="One bulk purchase above the band, properly approved")
    run = await run_audit(founder, "split_threshold")
    assert run["detectors"]["split_threshold"]["status"] == "ok"
    assert await findings(founder, "split_threshold") == []


async def test_split_threshold_without_bands_is_skipped(world) -> None:
    founder = await world.founder("No Band LLP")
    await expense(founder, 60_000)
    run = await run_audit(founder, "split_threshold")
    assert run["detectors"]["split_threshold"]["status"] == "skipped"


# --- lifecycle and suppression --------------------------------------------------------------


async def test_finding_lifecycle_and_suppression_silences_repeats_until_expiry(world) -> None:
    founder = await world.founder("Suppress Pvt Ltd")
    await _band(founder, 100_000)
    await expense(founder, 60_000, narration="Chairs A")
    await expense(founder, 70_000, narration="Chairs B")
    await run_audit(founder, "split_threshold")
    [first] = await findings(founder, "split_threshold")

    ack = await founder.ok("post", f"/audit/findings/{first['id']}/decide", {"status": "acknowledged"})
    assert ack["status"] == "acknowledged" and ack["acknowledged_by"] == str(founder.user_id)
    r = await founder.post(f"/audit/findings/{first['id']}/decide", {"status": "false_positive"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "reason_required"
    fp = await founder.ok("post", f"/audit/findings/{first['id']}/decide",
                          {"status": "false_positive", "note": "Two separate purchase orders", "suppress_days": 30})
    assert fp["status"] == "false_positive" and fp["suppression"]["subject_user_id"] == str(founder.user_id)
    r = await founder.post(f"/audit/findings/{first['id']}/decide", {"status": "acknowledged"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "invalid_transition"
    actions = {i["action"] for i in (await founder.ok("get", f"/audit/log?subject_type=audit_finding&subject_id={first['id']}"))["items"]}
    assert actions == {"audit.finding_decided"}
    assert (await founder.ok("get", "/audit/log?action=audit.suppression_created"))["total"] == 1

    # The first pair moves out of the 7-day window; a new pair forms a new cluster (a repeat).
    world.sql("UPDATE approval_requests SET created_at = created_at - interval '10 days' WHERE org_id = %s",
              (founder.org_id,))
    await expense(founder, 65_000, narration="Chairs C")
    await expense(founder, 66_000, narration="Chairs D")
    silenced = await run_audit(founder, "split_threshold")
    assert silenced["suppressed"] >= 1 and silenced["findings_new"] == 0
    assert [f["id"] for f in await findings(founder, "split_threshold")] == [first["id"]]

    # Once the rule expires the repeat surfaces again.
    world.sql("UPDATE audit_suppressions SET created_at = now() - interval '40 days', expires_at = now() - interval '1 day' "
              "WHERE org_id = %s", (founder.org_id,))
    assert (await founder.ok("get", "/audit/suppressions?active_only=true"))["total"] == 0
    resurfaced = await run_audit(founder, "split_threshold")
    assert resurfaced["findings_new"] == 1
    open_now = await findings(founder, "split_threshold", status="open")
    assert len(open_now) == 1 and open_now[0]["id"] != first["id"]


async def test_integrity_checks_cannot_be_suppressed_or_switched_off(world) -> None:
    founder = await world.founder("Locked Detectors LLP")
    r = await founder.post("/audit/suppressions", {"detector": "ledger_chain", "reason": "noisy", "days": 5})
    assert r.status_code == 422 and r.json()["error"]["code"] == "not_suppressible"
    r = await founder.patch("/audit/detectors/audit_chain", {"enabled": False})
    assert r.status_code == 422
    r = await founder.patch("/audit/detectors/benford", {"params": {"bogus": 1}})
    assert r.status_code == 422 and r.json()["error"]["code"] == "unknown_parameter"


# --- the rest of the detector catalogue -------------------------------------------------------


async def test_duplicates_round_amounts_backdated_suspense_negative_cash_off_hours(world) -> None:
    founder = await world.founder("Messy Books Pvt Ltd")
    today = date.today()
    # Nothing came in: every payment drives the bank negative in the books.
    await expense(founder, 5_000, narration="Office chairs")
    await expense(founder, 5_000, narration="office  chairs")  # same amount + narration: duplicate
    await expense(founder, 12_000, narration="Old invoice", on=today - timedelta(days=60))  # back-dated
    await founder.journal([dr("suspense", 777), cr("bank_primary", 777)], narration="Unknown receipt")
    await expense(founder, 3_000, narration="Round 1")
    await expense(founder, 4_000, narration="Round 2")
    await tune(founder, "round_amounts", min_sample=3, max_share_pct=50, min_amount_minor=100_000)
    await tune(founder, "off_hours", work_start_hour=0, work_end_hour=0, min_amount_minor=0)  # every hour is "after hours"

    run = await run_audit(founder, "duplicates", "round_amounts", "backdated", "suspense_balance", "negative_cash",
                          "off_hours")
    assert all(v["status"] == "ok" for v in run["detectors"].values()), run["detectors"]

    [dup] = await findings(founder, "duplicates")
    assert dup["evidence"]["match"] == "narration" and len(dup["evidence"]["entries"]) == 2

    [rnd] = await findings(founder, "round_amounts")
    assert rnd["subject_user_id"] == str(founder.user_id) and rnd["evidence"]["share_pct"] >= 50

    [back] = await findings(founder, "backdated")
    assert back["evidence"]["max_lag_days"] >= 60 and back["evidence"]["entries"][0]["lag_days"] >= 60

    [susp] = await findings(founder, "suspense_balance")
    assert susp["evidence"]["balance_minor"] == 777 * 100 and susp["account_id"]

    [cash] = await findings(founder, "negative_cash")
    assert cash["severity"] == "high" and cash["evidence"]["current_minor"] < 0

    [late] = await findings(founder, "off_hours")
    assert late["evidence"]["entries"] and "India time" in late["explanation"]

    # Conditions clear themselves when the state goes away.
    await founder.journal([dr("bank_primary", 777), cr("suspense", 777)], narration="Classified")
    cleared = await run_audit(founder, "suspense_balance")
    assert cleared["findings_cleared"] == 1
    [susp_after] = await findings(founder, "suspense_balance")
    assert susp_after["status"] == "resolved" and susp_after["cleared_at"] is not None


async def test_a_paid_bill_is_not_its_own_duplicate(world) -> None:
    from tests.commerce import helpers as commerce

    founder = await world.founder("Pays Its Bills LLP")
    vendor = await founder.ok("post", "/commerce/vendors", {"name": "Acme Cloud", "state_code": "KA", "registration": "unregistered"}, status=201)
    bill = await commerce.bill(founder, vendor["id"], "A-1", [commerce.line(5_000)])
    await commerce.pay(founder, "outbound", vendor["id"], 500_000, [{"bill_id": bill["id"], "amount_minor": 500_000}])
    await run_audit(founder, "duplicates")
    assert await findings(founder, "duplicates") == []
    # Paying the same party the same amount twice is still caught.
    big = await commerce.bill(founder, vendor["id"], "A-2", [commerce.line(12_000)])
    await commerce.pay(founder, "outbound", vendor["id"], 500_000, [{"bill_id": big["id"], "amount_minor": 500_000}])
    await run_audit(founder, "duplicates")
    [found] = await findings(founder, "duplicates")
    assert len(found["evidence"]["entries"]) == 2
