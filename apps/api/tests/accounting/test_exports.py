"""CSV exports: formula-injection safety, audit trail, mass-export signal, role access."""

from __future__ import annotations

import csv
import io

import pytest

from koshai.modules.accounting.exports import rupees, safe_cell
from tests.accounting.support import TODAY, add_node, month_start
from tests.helpers import cr, dr

FROM, TO = month_start(TODAY).isoformat(), TODAY.isoformat()
RANGE = f"date_from={FROM}&date_to={TO}"


def _parse(response) -> list[list[str]]:
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/csv")
    assert "attachment" in response.headers["content-disposition"]
    text = response.content.decode("utf-8")
    assert text.startswith("\ufeff")
    return list(csv.reader(io.StringIO(text[1:])))


def test_cells_that_look_like_formulas_are_neutralised():
    for dangerous in ("=1+1", "+91 98765", "-2+3", "@SUM(A1)", "\tcmd", "\rcmd", '=HYPERLINK("http://evil","x")'):
        assert safe_cell(dangerous) == "'" + dangerous
    for harmless in ("Rent", "AWS — March", "1010", "a=b", "", "₹ 100"):
        assert safe_cell(harmless) == harmless
    assert safe_cell(None) == "" and safe_cell(42) == "42"
    assert rupees(123456) == "1234.56" and rupees(-5) == "-0.05" and rupees(0) == "0.00" and rupees(None) == ""
    assert rupees(9_000_000_000_000_000) == "90000000000000.00"          # integers all the way: no float rounding


async def test_exports_escape_formula_cells_and_are_audited(world):
    founder = await world.founder()
    evil = add_node(world, founder, "CC-1")
    world.sql("UPDATE org_nodes SET name = '=evil' WHERE id = %s", (evil,))
    await founder.ok("post", "/ledger/accounts", {"code": "6999", "name": "@risky account", "type": "expense",
                                                  "subtype": "opex"}, status=201)
    await founder.journal([dr("6999", "1234.56", memo="+SUM(1,2)", cost_center_id=str(evil)), cr("bank_primary", "1234.56")],
                          narration='=HYPERLINK("http://evil.example","Click")')
    await founder.journal([dr("rent_expense", 100, memo="-1 adjustment"), cr("bank_primary", 100)], narration="Rent, with a comma")

    journal = _parse(await founder.get(f"/exports/journal-register.csv?{RANGE}"))
    header, rows = journal[0], journal[1:]
    col = {name: i for i, name in enumerate(header)}
    assert len(rows) == 4 and [r[col["Entry no"]] for r in rows] == ["1", "1", "2", "2"]
    assert rows[0][col["Narration"]] == '\'=HYPERLINK("http://evil.example","Click")'
    assert rows[0][col["Memo"]] == "'+SUM(1,2)" and rows[0][col["Account name"]] == "'@risky account"
    assert rows[2][col["Memo"]] == "'-1 adjustment" and rows[2][col["Narration"]] == "Rent, with a comma"
    assert rows[0][col["Debit"]] == "1234.56" and rows[1][col["Credit"]] == "1234.56" and rows[1][col["Debit"]] == "0.00"
    assert len(rows[0][col["Entry hash"]]) == 64
    for row in rows:                                          # no cell anywhere starts a formula
        assert not any(cell[:1] in ("=", "+", "-", "@", "\t", "\r") for cell in row)

    ledger = _parse(await founder.get(f"/exports/general-ledger.csv?{RANGE}"))
    col = {name: i for i, name in enumerate(ledger[0])}
    bank = [r for r in ledger[1:] if r[col["Account code"]] == "1010"]
    assert [r[col["Narration"]] for r in bank] == ["Opening balance", '\'=HYPERLINK("http://evil.example","Click")',
                                                    "Rent, with a comma", "Closing balance"]
    # Negative running balances are numbers produced by us, not user text: written as plain decimals.
    assert [r[col["Balance"]] for r in bank] == ["0.00", "-1234.56", "-1334.56", "-1334.56"]
    risky = [r for r in ledger[1:] if r[col["Account code"]] == "6999"]
    assert risky[1][col["Account name"]] == "'@risky account" and risky[1][col["Memo"]] == "'+SUM(1,2)"
    assert risky[-1][col["Balance"]] == "1234.56"
    accounts = {a["code"]: a["id"] for a in (await founder.ok("get", "/ledger/accounts"))["items"]}
    one = _parse(await founder.get(f"/exports/general-ledger.csv?{RANGE}&account_id={accounts['6100']}"))
    assert len(one) == 4 and one[2][col["Debit"]] == "100.00"

    tb = _parse(await founder.get(f"/exports/trial-balance.csv?as_of={TO}"))
    assert tb[0][:5] == ["Account code", "Account name", "Type", "Debit", "Credit"]
    assert next(r for r in tb if r[0] == "6999")[:5] == ["6999", "'@risky account", "expense", "1234.56", "0.00"]
    assert tb[-1][1] == "Total" and tb[-1][3] == tb[-1][4] == "1334.56"

    audit = world.sql("SELECT subject_id, detail, actor_kind FROM audit_log WHERE org_id = %s AND action = 'accounting.export' "
                      "ORDER BY seq", (founder.org_id,))
    assert [a[0] for a in audit] == ["journal_register", "general_ledger", "general_ledger", "trial_balance"]
    assert audit[0][1]["rows"] == 4 and audit[0][1]["mass_export"] is False and audit[0][1]["params"]["date_from"] == FROM
    assert world.sql("SELECT count(*) FROM security_events WHERE org_id = %s AND kind = 'mass_export'", (founder.org_id,))[0][0] == 0
    assert (await founder.get(f"/exports/journal-register.csv?date_from={TO}&date_to={FROM}")).status_code in (200, 422)
    assert (await founder.get(f"/exports/general-ledger.csv?{RANGE}&account_id={founder.org_id}")).status_code == 404


@pytest.mark.security
async def test_large_exports_raise_a_mass_export_security_event_even_for_auditors(world):
    founder = await world.founder()
    for i in range(3):
        await founder.journal([dr("rent_expense", 10 + i), cr("bank_primary", 10 + i)])
    world.sql("UPDATE organizations SET settings = settings || '{\"mass_export_row_threshold\": 4}' WHERE id = %s", (founder.org_id,))
    response = await founder.get(f"/exports/journal-register.csv?{RANGE}")
    assert len(_parse(response)) == 7 and response.headers["x-export-rows"] == "6"
    events = world.sql("SELECT severity, user_id, detail FROM security_events WHERE org_id = %s AND kind = 'mass_export'",
                       (founder.org_id,))
    assert len(events) == 1 and events[0][0] == "medium" and events[0][1] == founder.user_id
    assert events[0][2]["rows"] == 6 and events[0][2]["export"] == "journal_register" and events[0][2]["threshold"] == 4
    await founder.get(f"/exports/trial-balance.csv?as_of={TO}")           # 2 accounts: under the threshold
    assert world.sql("SELECT count(*) FROM security_events WHERE org_id = %s AND kind = 'mass_export'", (founder.org_id,))[0][0] == 1

    # The auditor's database role cannot write anywhere, yet the export still leaves its trace.
    auditor = await world.member(founder, "auditor", "Anita Auditor")
    assert len(_parse(await auditor.get(f"/exports/general-ledger.csv?{RANGE}"))) == 1 + 6 + 4
    last = world.sql("SELECT actor_kind, actor_user_id, detail FROM audit_log WHERE org_id = %s AND action = 'accounting.export' "
                     "ORDER BY seq DESC LIMIT 1", (founder.org_id,))[0]
    assert last[0] == "auditor" and last[1] == auditor.user_id and last[2]["mass_export"] is True
    by_auditor = world.sql("SELECT detail FROM security_events WHERE org_id = %s AND kind = 'mass_export' AND user_id = %s",
                           (founder.org_id, auditor.user_id))
    assert len(by_auditor) == 1 and by_auditor[0][0]["actor_kind"] == "auditor"
    assert (await founder.ok("get", "/ledger/verify"))["audit_log"]["ok"] is True

    # Export is its own permission: an approver can read reports but not take the ledger away.
    approver = await world.member(founder, "approver", "Lead Approver")
    assert (await approver.get("/reports/dashboard")).status_code == 200
    for path in (f"/exports/journal-register.csv?{RANGE}", f"/exports/general-ledger.csv?{RANGE}",
                 f"/exports/trial-balance.csv?as_of={TO}"):
        assert (await approver.get(path)).status_code == 403


async def test_streamed_export_handles_many_rows_in_order(world):
    founder = await world.founder()
    accounts = {a["system_key"]: a["id"] for a in (await founder.ok("get", "/ledger/accounts"))["items"]}
    entity = world.sql("SELECT id FROM entities WHERE org_id = %s", (founder.org_id,))[0][0]
    import psycopg

    lines = [{"account_id": accounts["office_expense"], "debit_minor": 100 + i, "memo": f"line {i}"} for i in range(1200)]
    lines.append({"account_id": accounts["bank_primary"], "credit_minor": sum(x["debit_minor"] for x in lines)})
    async with world.container.db.tenant(founder.org_id, founder.user_id) as tx:
        for _ in range(2):                                            # 2 entries x 1201 lines: more than one batch
            await tx.fetch_val("SELECT app.post_journal(%(p)s)", {"p": psycopg.types.json.Jsonb({
                "entity_id": str(entity), "entry_date": TO, "narration": "bulk import", "lines": lines})})
    rows = _parse(await founder.get(f"/exports/journal-register.csv?{RANGE}"))[1:]
    assert len(rows) == 2402
    assert [(r[0], r[7]) for r in rows] == [(str(e), str(n)) for e in (1, 2) for n in range(1, 1202)]
    ledger = _parse(await founder.get(f"/exports/general-ledger.csv?{RANGE}"))
    assert len(ledger) == 1 + 2402 + 4 and ledger[-1][5] == "Closing balance"
    total = sum(100 + i for i in range(1200)) * 2
    assert ledger[-1][-1] == rupees(total)
