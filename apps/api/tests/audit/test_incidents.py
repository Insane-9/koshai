"""Incidents: one awareness timestamp, two reporting clocks computed ONLY from the seeded
statutory rules (incl. "not yet in force" and a missing rule), an append-only timeline and
the open → contained → reported → closed flow. Also security events and sign-in anomalies."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import psycopg
import pytest

from koshai.core import statutory
from koshai.modules.audit import trust

SEED = Path(trust.__file__).resolve().parents[2] / "db" / "seeds" / "statutory" / "trust.json"


def _seed() -> dict[str, dict]:
    return {r["code"]: r for r in json.loads(SEED.read_text(encoding="utf-8"))}


def test_every_seeded_rule_is_unverified_and_carries_its_source() -> None:
    rules = _seed()
    assert {"incident.report.certin", "incident.report.dpdp"} <= set(rules)
    for rule in rules.values():
        assert rule["verification_status"] == "unverified" and rule["source_ref"] and rule["effective_from"]


def _rule(code: str) -> statutory.Rule:
    raw = _seed()[code]
    return statutory.Rule(id="seed", code=code, key="", jurisdiction="IN",
                          effective_from=date.fromisoformat(raw["effective_from"]), effective_to=None,
                          regime=raw["regime"], title=raw["title"], params=raw["params"], source_ref=raw["source_ref"],
                          source_url=raw.get("source_url"), verification_status=raw["verification_status"])


def test_dpdp_clock_runs_once_its_commencement_date_has_passed() -> None:
    rule = _rule("incident.report.dpdp")
    commencement = date.fromisoformat(rule.params["commencement_date"])
    aware = datetime.combine(commencement + timedelta(days=1), datetime.min.time(), tzinfo=UTC) + timedelta(hours=6)
    clock = trust._clock(rule, "dpdp", {"aware_at": aware, "personal_data_affected": True, "filings": {}},
                         aware + timedelta(hours=1))
    assert clock["in_force"] is True
    by_key = {m["key"]: m for m in clock["milestones"]}
    assert by_key["intimation"]["status"] == "due_now" and by_key["intimation"]["due_at"] == aware.isoformat()
    hours = next(m["window_hours"] for m in rule.params["milestones"] if m["key"] == "detailed_report")
    assert by_key["detailed_report"]["due_at"] == (aware + timedelta(hours=hours)).isoformat()
    assert by_key["detailed_report"]["status"] == "pending"
    before = trust._clock(rule, "dpdp", {"aware_at": aware - timedelta(days=30), "personal_data_affected": True,
                                         "filings": {}}, aware)
    assert before["in_force"] is False and {m["status"] for m in before["milestones"]} == {"not_yet_in_force"}


def test_a_rule_without_a_window_is_a_statutory_error_not_a_guess() -> None:
    rule = _rule("incident.report.certin")
    broken = statutory.Rule(**{**{k: getattr(rule, k) for k in statutory.Rule.__slots__},
                               "params": {**rule.params, "milestones": [{"key": "report", "label": "Report"}]}})
    with pytest.raises(statutory.RuleMissing):
        trust._clock(broken, "certin", {"aware_at": datetime.now(UTC), "personal_data_affected": None, "filings": {}},
                     datetime.now(UTC))


async def test_clocks_come_from_the_seeded_rules(world) -> None:
    founder = await world.founder("Clock Pvt Ltd")
    rules = _seed()
    aware = datetime.now(UTC).replace(microsecond=0) - timedelta(hours=1)
    inc = await founder.ok("post", "/trust/incidents", {"title": "Laptop with customer data stolen", "severity": "SEV-1",
                                                        "aware_at": aware.isoformat(), "personal_data_affected": True},
                           status=201)
    certin = inc["clocks"]["certin"]
    window = rules["incident.report.certin"]["params"]["milestones"][0]["window_hours"]
    assert certin["in_force"] is True and certin["verification_status"] == "unverified"
    assert certin["citation"]["source_ref"] == rules["incident.report.certin"]["source_ref"]
    assert datetime.fromisoformat(certin["milestones"][0]["due_at"]) == aware + timedelta(hours=window)
    assert certin["milestones"][0]["status"] == "pending"
    assert 0 < certin["milestones"][0]["seconds_remaining"] <= window * 3600

    dpdp = inc["clocks"]["dpdp"]  # the seeded commencement date lies after today
    assert date.fromisoformat(rules["incident.report.dpdp"]["params"]["commencement_date"]) > date.today()
    assert dpdp["status"] == "not_yet_in_force" and dpdp["in_force"] is False
    assert {m["status"] for m in dpdp["milestones"]} == {"not_yet_in_force"}
    assert inc["deadline_errors"] == {}
    live = await founder.ok("get", f"/trust/incidents/{inc['id']}/clocks")
    assert set(live["clocks"]) == {"certin", "dpdp"}

    # Filing on time is recorded on the timeline; a late one would be 'met_late'.
    filed = await founder.ok("patch", f"/trust/incidents/{inc['id']}",
                             {"filings": {"certin.report": {"reference": "CERTIn-2026-77"}}})
    assert filed["clocks"]["certin"]["milestones"][0]["status"] == "met"
    r = await founder.patch(f"/trust/incidents/{inc['id']}", {"filings": {"gst.report": {}}})
    assert r.status_code == 422 and r.json()["error"]["code"] == "unknown_milestone"


async def test_no_rule_on_file_is_reported_as_the_statutory_error(world) -> None:
    founder = await world.founder("Old Incident Pvt Ltd")
    long_ago = datetime(2021, 3, 1, 9, 0, tzinfo=UTC)  # before any seeded rule took effect
    inc = await founder.ok("post", "/trust/incidents", {"title": "Historic breach found in old logs",
                                                        "aware_at": long_ago.isoformat()}, status=201)
    assert inc["clocks"] == {} and set(inc["deadline_errors"]) == {"certin", "dpdp"}
    assert inc["deadline_errors"]["certin"]["code"] == "statutory_rule_missing"
    r = await founder.get(f"/trust/incidents/{inc['id']}/clocks")
    assert r.status_code == 422 and r.json()["error"]["code"] == "statutory_rule_missing"


async def test_status_flow_awareness_is_immutable_and_timeline_append_only(world) -> None:
    founder = await world.founder("Flow Pvt Ltd")
    inc = await founder.ok("post", "/trust/incidents", {"title": "Suspicious login", "severity": "SEV-2"}, status=201)
    iid = inc["id"]
    r = await founder.patch(f"/trust/incidents/{iid}", {"status": "reported"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "invalid_transition"
    contained = await founder.ok("patch", f"/trust/incidents/{iid}", {"status": "contained"})
    assert contained["contained_at"] and contained["response_target"]["met"] is True
    reported = await founder.ok("patch", f"/trust/incidents/{iid}", {"status": "reported"})
    assert reported["warnings"]  # no filing recorded
    await founder.ok("post", f"/trust/incidents/{iid}/review",
                     {"summary": "Credential stuffing from one IP range.", "root_cause": "Reused password",
                      "action_items": [{"title": "Enforce passkeys"}]})
    closed = await founder.ok("patch", f"/trust/incidents/{iid}", {"status": "closed"})
    assert closed["status"] == "closed" and closed["closed_at"]
    detail = await founder.ok("get", f"/trust/incidents/{iid}")
    assert [t["kind"] for t in detail["timeline"]] == ["opened", "status", "status", "review", "status"]
    assert detail["review"]["root_cause"] == "Reused password"

    with pytest.raises(psycopg.Error):
        world.sql("UPDATE incidents SET aware_at = aware_at - interval '1 day' WHERE id = %s", (iid,))
    with pytest.raises(psycopg.Error):
        world.sql("UPDATE incident_events SET message = 'rewritten' WHERE incident_id = %s", (iid,))
    with pytest.raises(psycopg.Error):
        world.sql("DELETE FROM incident_events WHERE incident_id = %s", (iid,))

    other = await world.founder("Flow Other LLP")
    assert (await other.get(f"/trust/incidents/{iid}")).status_code == 404
    assert (await other.patch(f"/trust/incidents/{iid}", {"note": "peek"})).status_code == 404
    assert (await other.ok("get", "/trust/incidents"))["total"] == 0


async def test_security_events_filter_resolve_and_sign_in_anomalies(world) -> None:
    founder = await world.founder("Events Pvt Ltd")
    teammate = await world.member(founder, "accountant", name="Neha Accountant")
    world.sql("INSERT INTO security_events (org_id, kind, severity, user_id, detail) VALUES "
              "(%s, 'bank_change_attempt', 'high', %s, '{}'), (%s, 'upload_quarantined', 'medium', NULL, '{}')",
              (founder.org_id, teammate.user_id, founder.org_id))
    high = await founder.ok("get", "/trust/events?severity=high&kind=bank_change_attempt")
    assert high["total"] == 1 and high["items"][0]["user_id"] == str(teammate.user_id)
    by_user = await founder.ok("get", f"/trust/events?user_id={teammate.user_id}")
    assert {i["kind"] for i in by_user["items"]} == {"bank_change_attempt"}
    event_id = high["items"][0]["id"]
    assert (await founder.post(f"/trust/events/{event_id}/resolve", {"note": ""})).status_code == 422
    done = await founder.ok("post", f"/trust/events/{event_id}/resolve", {"note": "Vendor confirmed by phone"})
    assert done["note"] == "Vendor confirmed by phone"
    still_open = await founder.ok("get", "/trust/events?unresolved_only=true")
    assert event_id not in {i["id"] for i in still_open["items"]}
    assert (await founder.ok("get", "/audit/log?action=trust.security_event_resolved"))["total"] == 1

    other = await world.founder("Events Other LLP")
    assert (await other.post(f"/trust/events/{event_id}/resolve", {"note": "not mine"})).status_code == 404
    assert (await teammate.get("/trust/events")).status_code == 403

    # Five wrong passwords in a row for the teammate, then a sign-in from a new device.
    for _ in range(5):
        r = await teammate.post("/auth/login", {"email": teammate.email, "password": "wrong password, sorry"})
        assert r.status_code in (400, 401, 403, 429)
    anomalies = await founder.ok("get", "/trust/sign-in-anomalies")
    bursts = [a for a in anomalies["items"] if a["type"] == "failure_burst"]
    assert bursts and bursts[0]["email"] == teammate.email and bursts[0]["failures"] >= 5
    assert any(a["type"] == "new_device" for a in anomalies["items"])
    assert anomalies["detectors"]["impossible_travel"]["status"] == "skipped"
