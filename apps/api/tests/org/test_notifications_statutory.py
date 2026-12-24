"""Notifications (direct + broadcast, per-reader read state) and the statutory rules browser."""

from __future__ import annotations

import uuid
from datetime import date

import pytest

from tests.org.util import audit_actions


def _notify(world, org, *, user=None, audience=None, title="Hello", kind="test.note"):
    return world.sql(
        "INSERT INTO notifications (org_id, user_id, audience_permission, kind, title, body, link) "
        "VALUES (%s, %s, %s, %s, %s, 'body', '/x') RETURNING id", (org, user, audience, kind, title))[0][0]


async def test_notifications_reach_the_person_or_the_permission_and_read_state_is_per_reader(world):
    founder = await world.founder()
    early = _notify(world, founder.org_id, audience="ledger.accounts.manage", title="Before the CFO joined")
    cfo = await world.member(founder, "finance_manager", "Meera CFO")
    employee = await world.member(founder, "employee", "Esha Employee")

    direct = _notify(world, founder.org_id, user=cfo.user_id, title="For Meera only")
    shared = _notify(world, founder.org_id, audience="ledger.accounts.manage", title="Chart of accounts changed")
    _notify(world, founder.org_id, audience="trust.manage", title="Security: owner eyes only")
    everyone = _notify(world, founder.org_id, title="Maintenance tonight")

    inbox = await cfo.ok("get", "/notifications")
    assert [n["title"] for n in inbox["items"]] == ["Maintenance tonight", "Chart of accounts changed", "For Meera only"]
    assert inbox["total"] == 3 and inbox["unread"] == 3
    assert {n["id"]: n["broadcast"] for n in inbox["items"]} == {str(everyone): True, str(shared): True, str(direct): False}
    assert (await cfo.ok("get", "/notifications/unread-count")) == {"unread": 3}
    # The employee holds neither permission; the founder holds both and was here from the start.
    assert [n["title"] for n in (await employee.ok("get", "/notifications"))["items"]] == ["Maintenance tonight"]
    founder_titles = [n["title"] for n in (await founder.ok("get", "/notifications"))["items"]]
    assert "Security: owner eyes only" in founder_titles and "Before the CFO joined" in founder_titles
    assert "For Meera only" not in founder_titles

    # Reading a broadcast is personal: Meera's read does not clear it for the founder.
    read = await cfo.ok("post", f"/notifications/{shared}/read")
    assert read == {"id": str(shared), "read": True, "unread": 2}
    assert (await cfo.ok("post", f"/notifications/{shared}/read"))["unread"] == 2          # idempotent
    founder_view = {n["id"]: n for n in (await founder.ok("get", "/notifications"))["items"]}
    assert founder_view[str(shared)]["read_at"] is None
    assert world.sql("SELECT read_at FROM notifications WHERE id = %s", (shared,))[0][0] is None
    await cfo.ok("post", f"/notifications/{direct}/read")
    assert world.sql("SELECT read_at IS NOT NULL FROM notifications WHERE id = %s", (direct,))[0][0]
    unread = await cfo.ok("get", "/notifications?unread_only=true")
    assert [n["id"] for n in unread["items"]] == [str(everyone)] and unread["unread"] == 1

    # Nobody can read, or mark, what was not addressed to them.
    for other in (employee, founder):
        assert (await other.post(f"/notifications/{direct}/read")).status_code == 404
    assert (await employee.post(f"/notifications/{shared}/read")).status_code == 404
    assert (await cfo.post(f"/notifications/{early}/read")).status_code == 404        # predates her membership
    assert (await cfo.post(f"/notifications/{uuid.uuid4()}/read")).status_code == 404

    assert (await founder.ok("post", "/notifications/read-all"))["unread"] == 0
    assert (await founder.ok("get", "/notifications/unread-count")) == {"unread": 0}
    assert (await founder.ok("post", "/notifications/read-all"))["marked"] == 0
    assert (await cfo.ok("get", "/notifications/unread-count")) == {"unread": 1}        # hers are untouched
    page = await founder.ok("get", "/notifications?limit=2&offset=1")
    assert len(page["items"]) == 2 and page["total"] == len(founder_titles)

    # A lost permission hides the broadcasts that came with it.
    await founder.ok("put", f"/org/members/{cfo.user_id}/role", {"role_key": "employee"})
    titles = [n["title"] for n in (await cfo.ok("get", "/notifications"))["items"]]
    assert "Chart of accounts changed" not in titles and "For Meera only" in titles


@pytest.mark.security
async def test_auditors_have_an_empty_inbox_without_tripping_row_security(world):
    founder = await world.founder()
    auditor = await world.member(founder, "auditor", "Anita Auditor")
    _notify(world, founder.org_id, user=auditor.user_id, title="Should never be queried as the auditor role")
    assert (await auditor.ok("get", "/notifications")) == {"items": [], "total": 0, "unread": 0}
    assert (await auditor.ok("get", "/notifications/unread-count")) == {"unread": 0}
    assert (await auditor.post("/notifications/read-all")).status_code == 403
    assert world.sql("SELECT count(*) FROM security_events WHERE org_id = %s AND kind = 'rls_violation'",
                     (founder.org_id,))[0][0] == 0
    # The read-only pages an auditor does need all work under the auditor database role.
    for path in ("/org", "/org/entities", "/org/tree", "/org/nodes", "/org/positions", "/org/chart", "/org/members",
                 "/org/roles", "/org/permissions", "/statutory/rules"):
        assert (await auditor.get(path)).status_code == 200, path
    assert (await auditor.get("/org/invitations")).status_code == 403


def _rule(world, code, *, key="", jurisdiction="IN", start="2020-04-01", end=None, status="unverified", regime=None):
    return world.sql(
        "INSERT INTO statutory_rules (code, key, jurisdiction, effective_from, effective_to, regime, title, params, "
        " source_ref, source_url, verification_status) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, '{\"rate_bps\": 1200}', 'Test Act s.1', 'https://example.com/act', %s) "
        "RETURNING id", (code, key, jurisdiction, start, end, regime, f"Rule {code} {jurisdiction} {start}", status))[0][0]


async def test_statutory_rules_browser_filters_badges_and_attestations(world):
    founder = await world.founder()
    prefix = f"zz{uuid.uuid4().hex[:8]}"
    old = _rule(world, f"{prefix}.levy", start="2020-04-01", end="2025-03-31", status="superseded", regime="LEGACY")
    current = _rule(world, f"{prefix}.levy", start="2025-04-01", status="unverified", regime="NEW")
    karnataka = _rule(world, f"{prefix}.levy", jurisdiction="IN-KA", start="2025-04-01", status="verified")
    _rule(world, f"{prefix}.slab", key="A", start="2019-01-01", status="stale")

    listed = await founder.ok("get", f"/statutory/rules?code={prefix}")
    assert listed["total"] == 4 and {r["id"] for r in listed["items"]} >= {str(old), str(current), str(karnataka)}
    assert sum(listed["catalogue"].values()) >= 4
    by_id = {r["id"]: r for r in listed["items"]}
    assert by_id[str(current)]["badge"] == {
        "status": "unverified", "label": "Unverified — confirm with your CA", "tone": "warning",
        "hint": "Entered from the cited source but not yet independently reviewed."}
    assert by_id[str(karnataka)]["verified"] is True and by_id[str(karnataka)]["badge"]["tone"] == "success"
    assert by_id[str(current)]["source_ref"] == "Test Act s.1" and by_id[str(current)]["regime"] == "NEW"
    assert by_id[str(current)]["effective_from"] == "2025-04-01" and by_id[str(current)]["effective_to"] is None
    assert by_id[str(current)]["in_force"] is True and by_id[str(old)]["in_force"] is False
    assert by_id[str(current)]["attestation"] is None and by_id[str(current)]["params"] == {"rate_bps": 1200}

    ids = lambda query: {r["id"] for r in query["items"]}  # noqa: E731
    assert ids(await founder.ok("get", f"/statutory/rules?code={prefix}.levy&on=2024-06-01")) == {str(old)}
    assert ids(await founder.ok("get", f"/statutory/rules?code={prefix}.levy&on=2026-01-01")) == {str(current), str(karnataka)}
    assert ids(await founder.ok("get", f"/statutory/rules?code={prefix}.levy&on=2026-01-01&state=MH")) == {str(current)}
    in_ka = await founder.ok("get", f"/statutory/rules?code={prefix}.levy&on=2026-01-01&state=ka")
    assert [r["id"] for r in in_ka["items"]] == [str(karnataka), str(current)]          # the state rule comes first
    assert ids(await founder.ok("get", f"/statutory/rules?code={prefix}&status=stale")) != set()
    assert (await founder.ok("get", "/statutory/rules?code=%25nothing_matches_a_wildcard"))["total"] == 0
    assert (await founder.get("/statutory/rules?state=Karnataka")).status_code == 422

    # Attestation: the workspace's own CA confirms or disputes; nothing is ever overwritten.
    assert (await founder.post(f"/statutory/rules/{current}/attest", {"status": "disputed", "reviewer_name": "CA Rao"})
            ).status_code == 422
    bad_no = await founder.post(f"/statutory/rules/{current}/attest", {
        "status": "confirmed", "reviewer_name": "CA Rao", "reviewer_membership_no": "ABC"})
    assert bad_no.status_code == 422
    first = await founder.ok("post", f"/statutory/rules/{current}/attest", {
        "status": "confirmed", "reviewer_name": "CA Kavita Rao", "reviewer_membership_no": "123456"}, status=201)
    assert first["status"] == "confirmed" and first["reviewer_membership_no"] == "123456"
    second = await founder.ok("post", f"/statutory/rules/{current}/attest", {
        "status": "disputed", "reviewer_name": "CA Kavita Rao", "note": "Rate changed by the March notification"},
        status=201)
    detail = await founder.ok("get", f"/statutory/rules/{current}")
    assert detail["attestation"]["id"] == second["id"] and detail["attestation"]["status"] == "disputed"
    assert [a["id"] for a in detail["attestations"]] == [second["id"], first["id"]]
    assert [t["id"] for t in detail["timeline"]] == [str(current), str(old)]
    # The platform's badge does not change because a workspace attested: the two are shown side by side.
    assert detail["badge"]["status"] == "unverified" and detail["verified"] is False
    assert ids(await founder.ok("get", f"/statutory/rules?code={prefix}&attested=disputed")) == {str(current)}
    assert len(ids(await founder.ok("get", f"/statutory/rules?code={prefix}&attested=none"))) == 3
    assert (await founder.get(f"/statutory/rules/{uuid.uuid4()}")).status_code == 404
    assert (await founder.post(f"/statutory/rules/{uuid.uuid4()}/attest",
                               {"status": "confirmed", "reviewer_name": "CA Rao"})).status_code == 404
    assert audit_actions(world, founder).count("statutory.rule_attested") == 2
    assert "statutory.rule_disputed" in [n["kind"] for n in (await founder.ok("get", "/notifications"))["items"]]
    with pytest.raises(Exception) as exc:     # append-only at the database
        world.sql("UPDATE statutory_attestations SET status = 'confirmed' WHERE id = %s", (second["id"],))
    assert getattr(exc.value, "sqlstate", None) == "KX010"

    # Permissions: finance can read but not attest; an employee cannot even browse.
    cfo = await world.member(founder, "finance_manager", "Meera CFO")
    assert (await cfo.ok("get", f"/statutory/rules/{current}"))["attestation"]["status"] == "disputed"
    denied = await cfo.post(f"/statutory/rules/{current}/attest", {"status": "confirmed", "reviewer_name": "Me"})
    assert denied.status_code == 403
    employee = await world.member(founder, "employee", "Esha Employee")
    assert (await employee.get("/statutory/rules")).status_code == 403

    # Attestations belong to the workspace that made them.
    other = await world.founder("Other Co")
    theirs = await other.ok("get", f"/statutory/rules/{current}")
    assert theirs["attestation"] is None and theirs["attestations"] == []
    assert (await other.ok("get", f"/statutory/rules?code={prefix}&attested=disputed"))["total"] == 0
    assert date.fromisoformat(theirs["effective_from"]) == date(2025, 4, 1)
