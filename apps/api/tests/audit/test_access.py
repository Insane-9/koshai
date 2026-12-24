"""Every audit & trust endpoint: anonymous → 401, a role without the permission → 403, and
another tenant's ids → 404 (never another workspace's data)."""

from __future__ import annotations

import re
import uuid

import pytest
from fastapi.routing import APIRoute

from koshai.modules.audit.router import router
from tests.audit.util import drain, expense

pytestmark = pytest.mark.security

ROUTES = sorted({(m, r.path) for r in router.routes if isinstance(r, APIRoute) for m in r.methods}, key=str)


def _fill(path: str) -> str:
    return re.sub(r"\{(\w+)\}", lambda m: "1" if m.group(1) == "event_id" else
                  "benford" if m.group(1) == "key" else
                  "incident" if m.group(1) == "subject_type" else str(uuid.uuid4()), path)


async def _call(actor, method: str, path: str):
    query = "?date_from=2026-01-01&date_to=2026-01-31" if path.endswith("/audit/sample") else ""
    if method in ("GET", "DELETE"):
        return await getattr(actor, method.lower())(path + query)
    return await getattr(actor, method.lower())(path, {})


def test_the_router_is_the_whole_surface() -> None:
    assert len(ROUTES) >= 50
    assert all(p.startswith(("/audit/", "/trust/")) for _, p in ROUTES)


async def test_every_endpoint_requires_sign_in_and_the_right_role(world) -> None:
    founder = await world.founder("Matrix Pvt Ltd")
    employee = await world.member(founder, "employee", name="Esha Employee")
    anonymous = world.client()
    for method, path in ROUTES:
        url = _fill(path)
        r = await anonymous.request(method, "/api/v1" + url, json={} if method not in ("GET", "DELETE") else None)
        assert r.status_code in (401, 403), (method, path, r.status_code)  # 403 = CSRF before auth on writes
        r = await _call(employee, method, url)
        assert r.status_code == 403, (method, path, r.status_code, r.text[:200])


async def test_a_finance_manager_reads_but_does_not_run_containment(world) -> None:
    founder = await world.founder("Reader Pvt Ltd")
    reader = await world.member(founder, "finance_manager", name="Rita Reader")
    assert (await reader.get("/audit/findings")).status_code == 200
    assert (await reader.get("/trust/events")).status_code == 200
    for path in ("/audit/runs", "/trust/incidents", "/trust/containment/freeze", "/trust/exports", "/trust/offboarding"):
        assert (await reader.post(path, {"reason": "try", "title": "try", "workspace_name": "x"})).status_code == 403, path


async def test_another_tenant_sees_and_touches_nothing(world, admin_conn) -> None:
    alpha = await world.founder("Alpha Audit Pvt Ltd")
    bravo = await world.founder("Bravo Audit LLP")
    await expense(alpha, 2_000, narration="alpha secret")
    await expense(alpha, 2_000, narration="alpha secret")
    await alpha.ok("post", "/audit/runs", {}, status=201)
    [finding] = (await alpha.ok("get", "/audit/findings?detector=duplicates"))["items"]
    incident = await alpha.ok("post", "/trust/incidents", {"title": "Alpha only"}, status=201)
    engagement = await alpha.ok("post", "/audit/engagements", {
        "firm_name": "A&Co", "lead_auditor_name": "Lead", "period_from": "2026-04-01", "period_to": "2026-12-31",
        "starts_on": "2026-12-24", "ends_on": "2027-01-24"}, status=201)
    suppression = await alpha.ok("post", "/audit/suppressions",
                                 {"detector": "benford", "reason": "Known pricing", "days": 5}, status=201)
    export = await alpha.ok("post", "/trust/exports", {}, status=201)
    await drain(world)
    event_id = world.sql("INSERT INTO security_events (org_id, kind, severity) VALUES (%s, 'probe', 'low') RETURNING id",
                         (alpha.org_id,))[0][0]

    probes = [("get", f"/audit/findings/{finding['id']}"),
              ("post", f"/audit/findings/{finding['id']}/decide", {"status": "acknowledged"}),
              ("post", f"/audit/suppressions/{suppression['id']}/revoke", {}),
              ("get", f"/audit/engagements/{engagement['id']}"),
              ("get", f"/audit/engagements/{engagement['id']}/pack"),
              ("get", f"/audit/engagements/{engagement['id']}/vouchers"),
              ("post", f"/audit/engagements/{engagement['id']}/close", {}),
              ("get", f"/trust/incidents/{incident['id']}"),
              ("get", f"/trust/incidents/{incident['id']}/clocks"),
              ("patch", f"/trust/incidents/{incident['id']}", {"note": "x"}),
              ("post", f"/trust/incidents/{incident['id']}/review", {"summary": "0123456789ab", "root_cause": "abc"}),
              ("post", f"/trust/events/{event_id}/resolve", {"note": "not mine"}),
              ("get", f"/trust/exports/{export['id']}/download"),
              ("post", "/trust/contain", {"action": "freeze", "reason": "x" * 5, "incident_id": incident["id"]})]
    for method, path, *body in probes:
        call = getattr(bravo, method)
        r = await (call(path) if method == "get" else call(path, body[0]))
        assert r.status_code == 404, (method, path, r.status_code, r.text[:200])

    lists = ["/audit/findings", "/audit/runs", "/audit/suppressions", "/audit/engagements", "/trust/incidents",
             "/trust/exports"]
    for path in lists:
        items = (await bravo.ok("get", path))["items"]
        assert all(str(i.get("org_id", bravo.org_id)) == str(bravo.org_id) for i in items), path
        ids = {str(i.get("id")) for i in items}
        assert not ids & {finding["id"], incident["id"], engagement["id"], suppression["id"], export["id"]}, path
    log = (await bravo.ok("get", "/audit/log?limit=200"))["items"]
    assert "alpha secret" not in str(log)
    assert (await bravo.ok("get", "/trust/events?kind=probe"))["total"] == 0
    assert world.sql("SELECT status FROM organizations WHERE id = %s", (alpha.org_id,))[0][0] == "active"
