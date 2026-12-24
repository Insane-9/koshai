"""Audit-log explorer: filters, pagination, per-subject history, chain status and CSV export
(formula-injection escaping, mass-export signal)."""

from __future__ import annotations

import csv
import io
from datetime import date, timedelta

import pytest

from koshai.modules.audit.common import render_csv, safe_cell
from tests.audit.util import expense


@pytest.mark.parametrize("raw", ["=1+1", "+SUM(A1)", "-2+3", "@cmd", "\t=x"])
def test_formula_cells_are_neutralised(raw: str) -> None:
    assert safe_cell(raw) == "'" + raw
    assert render_csv(["v"], [[raw]]).decode("utf-8-sig").splitlines()[1].strip('"') == "'" + raw


def test_plain_cells_are_untouched() -> None:
    assert safe_cell("Rent for May") == "Rent for May"
    assert safe_cell(None) == "" and safe_cell(42) == "42"


async def test_log_filters_pagination_and_subject_history(world) -> None:
    founder = await world.founder("Explorer Pvt Ltd")
    teammate = await world.member(founder, "admin", name="Meera Accounts")
    await expense(founder, 1_000)
    inc = await teammate.ok("post", "/trust/incidents", {"title": "Phishing mail reported", "severity": "SEV-3"},
                            status=201)
    await teammate.ok("patch", f"/trust/incidents/{inc['id']}", {"note": "Looked at headers"})

    everything = await founder.ok("get", "/audit/log?limit=200")
    assert everything["total"] >= 4

    by_actor = await founder.ok("get", f"/audit/log?actor_user_id={teammate.user_id}")
    assert by_actor["total"] >= 2 and all(i["actor_user_id"] == str(teammate.user_id) for i in by_actor["items"])

    prefix = await founder.ok("get", "/audit/log?action_prefix=trust.incident_")
    assert {i["action"] for i in prefix["items"]} == {"trust.incident_opened", "trust.incident_updated"}

    page1 = await founder.ok("get", "/audit/log?limit=2&offset=0")
    page2 = await founder.ok("get", "/audit/log?limit=2&offset=2")
    assert len(page1["items"]) == 2 and page1["total"] == everything["total"]
    assert not {i["seq"] for i in page1["items"]} & {i["seq"] for i in page2["items"]}

    tomorrow = (date.today() + timedelta(days=2)).isoformat()
    assert (await founder.ok("get", f"/audit/log?date_from={tomorrow}"))["total"] == 0
    r = await founder.get(f"/audit/log?date_from={tomorrow}&date_to={date.today().isoformat()}")
    assert r.status_code == 422

    history = await founder.ok("get", f"/audit/log/subjects/incident/{inc['id']}")
    assert [i["action"] for i in history["items"]] == ["trust.incident_opened", "trust.incident_updated"]

    chains = await founder.ok("get", "/audit/verify-chains")
    assert chains["ok"] and chains["audit_log"]["checked"] >= everything["total"]
    assert chains["audit_log"]["database"]["ok"] and chains["ledger"]["database"]["ok"]


async def test_csv_export_escapes_formulas_and_flags_mass_exports(world) -> None:
    founder = await world.founder("Csv Export Pvt Ltd")
    world.sql("UPDATE users SET full_name = %s WHERE id = %s", ('=HYPERLINK("http://evil","x")', founder.user_id))
    await expense(founder, 1_000)

    response = await founder.get("/audit/log/export")
    assert response.status_code == 200 and response.headers["content-type"].startswith("text/csv")
    rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))
    header = rows[0]
    assert header[:3] == ["seq", "at", "actor_kind"]
    names = {r[header.index("actor_name")] for r in rows[1:]}
    assert "'=HYPERLINK(\"http://evil\",\"x\")" in names
    assert not any(cell.startswith(("=", "+", "-", "@")) for r in rows[1:] for cell in r)
    assert world.sql("SELECT count(*) FROM security_events WHERE org_id = %s AND kind = 'mass_export'",
                     (founder.org_id,))[0][0] == 0

    # Above the workspace's threshold the export itself becomes a security signal.
    world.sql("UPDATE organizations SET settings = settings || '{\"mass_export_row_threshold\": 2}' WHERE id = %s",
              (founder.org_id,))
    assert (await founder.get("/audit/log/export")).status_code == 200
    [(detail,)] = world.sql("SELECT detail FROM security_events WHERE org_id = %s AND kind = 'mass_export'",
                                 (founder.org_id,))
    assert detail["export"] == "audit_log_csv" and detail["rows"] > 2 and detail["threshold"] == 2
    exported = await founder.ok("get", "/audit/log?action=audit.log_exported")
    assert exported["total"] == 2 and exported["items"][0]["detail"]["mass_export"] is True
