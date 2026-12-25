"""Tenant isolation, role enforcement and audit coverage for the accounting module."""

from __future__ import annotations

import re
import uuid

import httpx
import psycopg
import pytest

from tests.accounting.support import TODAY, add_node, audit_actions, month_end, month_start, with_history
from tests.helpers import API, cr, dr

pytestmark = pytest.mark.security

FROM, TO, MONTH = month_start(TODAY).isoformat(), month_end(TODAY).isoformat(), month_start(TODAY).isoformat()
RANGE = f"date_from={FROM}&date_to={TO}"
OWN_TABLES = ("accounting_runs", "accounting_run_entries", "allocation_rules", "allocation_rule_targets",
              "cost_volume_plans", "forecast_items", "close_checklists", "consolidation_settings", "intercompany_links")


def _routes() -> list[tuple[str, str]]:
    from koshai.modules.accounting.router import router

    return sorted((method, route.path) for route in router.routes for method in route.methods if method != "HEAD")


def _fill(path: str) -> str:
    path = path.replace("{rate_date}", TODAY.isoformat()).replace("{currency}", "USD")
    return re.sub(r"\{[a-z_]+\}", str(uuid.uuid4()), path)


async def _call(actor, method: str, path: str):
    url = _fill(path)
    if method == "GET":
        return await actor.get(url)
    if method == "DELETE":
        return await actor.delete(url)
    return await getattr(actor, method.lower())(url, {})


async def test_every_accounting_endpoint_requires_authentication_and_a_permission(world):
    routes = _routes()
    assert len(routes) >= 55
    founder = await world.founder()
    employee = await world.member(founder, "employee", "Eve Employee")     # may capture expenses; nothing in the ledger
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=world.app), base_url="http://testserver") as anonymous:
        for method, path in routes:
            r = await anonymous.request(method, API + _fill(path), json=None if method in ("GET", "DELETE") else {})
            assert r.status_code == 401, f"{method} {path} is reachable without a session ({r.status_code})"
    for method, path in routes:
        r = await _call(employee, method, path)
        assert r.status_code == 403, f"{method} {path} let an employee through ({r.status_code}: {r.text[:200]})"
    assert world.sql("SELECT count(*) FROM audit_log WHERE org_id = %s AND action LIKE 'accounting.%%'", (founder.org_id,))[0][0] == 0


async def test_auditor_can_read_every_report_but_cannot_write_anything(world):
    founder = await world.founder()
    years = await with_history(founder)
    centre = add_node(world, founder, "CC-A")
    await founder.journal([dr("rent_expense", 100), cr("bank_primary", 100)])
    rule = await founder.ok("post", "/cost/allocation-rules", {"name": "Rent", "pool_account": "rent_expense",
                                                               "driver": "equal", "targets": [{"cost_center_id": str(centre)}]}, status=201)
    run = await founder.ok("post", f"/cost/allocation-rules/{rule['id']}/run", {"date_from": FROM, "date_to": TO}, status=201)
    await founder.journal([dr("rent_expense", 50), cr("bank_primary", 50)])          # something left to preview
    auditor = await world.member(founder, "auditor", "Anita Auditor")
    period = years["current"]["periods"][0]["id"]
    reads = [
        f"/accounting/runs/{run['id']}",
        "/budgets", f"/reports/budget-vs-actual?month={MONTH}", f"/reports/cost-centers?{RANGE}",
        f"/reports/cost-centers/{centre}?{RANGE}", f"/reports/profitability?dimension=sku&{RANGE}",
        f"/reports/cost-variance?kind=job&{RANGE}", f"/cost/volume-plans?{RANGE}", "/cost/allocation-rules",
        f"/cost/allocation-rules/{rule['id']}", f"/cost/allocation-rules/{rule['id']}/preview?{RANGE}",
        "/reports/trend", "/reports/burn", "/reports/forecast", "/reports/cash-plan", "/reports/scenario?extra_monthly_cost_minor=100",
        "/reports/ratios", "/reports/dashboard", "/forecast-items", f"/close/periods/{period}/checklist", "/close/packs",
        f"/close/fiscal-years/{years['previous']['id']}/checklist", "/accounting/opening-balances", "/accounting/runs",
        "/fx/rates", f"/fx/revaluation/preview?as_of={TO}", "/consolidation/settings", "/consolidation/intercompany-links",
        f"/consolidation/trial-balance?as_of={TO}", f"/consolidation/profit-loss?{RANGE}",
        f"/consolidation/balance-sheet?as_of={TO}", f"/consolidation/eliminations/preview?as_of={TO}",
        "/fx/realised?kind=payable&currency=USD&original_txn_minor=100&booking_rate_e8=8300000000"
        "&settled_txn_minor=100&settlement_rate_e8=8400000000",
        f"/exports/trial-balance.csv?as_of={TO}", f"/exports/general-ledger.csv?{RANGE}", f"/exports/journal-register.csv?{RANGE}",
    ]
    for path in reads:
        r = await auditor.get(path)
        assert r.status_code == 200, f"{path} -> {r.status_code} {r.text[:300]}"
    covered = {re.sub(r"[0-9a-f-]{36}", "{id}", p.split("?")[0]) for p in reads}
    declared = {re.sub(r"\{[a-z_]+\}", "{id}", path) for method, path in _routes() if method == "GET"}
    assert declared - covered == {"/fx/rates/lookup"}, declared - covered        # lookup 404s without a rate; all else read

    before = world.sql("SELECT count(*) FROM audit_log WHERE org_id = %s AND action NOT LIKE 'accounting.export'", (founder.org_id,))[0][0]
    for method, path in _routes():
        if method == "GET":
            continue
        r = await _call(auditor, method, path)
        assert r.status_code == 403, f"{method} {path} -> {r.status_code}"
        assert r.json()["error"]["code"] in ("read_only", "forbidden"), f"{method} {path}: {r.text[:200]}"
    assert world.sql("SELECT count(*) FROM audit_log WHERE org_id = %s AND action NOT LIKE 'accounting.export'",
                     (founder.org_id,))[0][0] == before
    # And underneath the API: the auditor's database role cannot write this module's tables either.
    async with world.container.db.tenant(founder.org_id, auditor.user_id, db_role="auditor") as tx:
        assert await tx.fetch_val("SELECT count(*) FROM allocation_rules") == 1
        for statement in (
            "INSERT INTO fx_rates (org_id, currency, rate_date, rate_e8) VALUES (app.current_org(), 'USD', CURRENT_DATE, 1)",
            "UPDATE budgets SET amount_minor = 0", "DELETE FROM allocation_rules", "UPDATE accounting_runs SET status = 'posted'",
            "INSERT INTO forecast_items (org_id, name, kind, amount_minor, start_month) VALUES (app.current_org(), 'x', 'revenue', 1, '2026-01-01')",
            "DELETE FROM intercompany_links", "INSERT INTO security_events (org_id, kind) VALUES (app.current_org(), 'x')",
        ):
            await tx.execute("SAVEPOINT s")
            with pytest.raises(psycopg.Error) as exc:
                await tx.execute(statement)
            assert exc.value.sqlstate == "42501", statement
            await tx.execute("ROLLBACK TO SAVEPOINT s")


async def test_preparers_cannot_manage_budgets_rates_rules_or_closes(world):
    founder = await world.founder()
    accountant = await world.member(founder, "accountant", "Asha Accountant")
    centre = add_node(world, founder, "CC-A")
    period = (await founder.ok("get", "/ledger/periods"))["items"][0]
    denied = [
        ("put", "/budgets", {"cells": [{"account": "rent_expense", "month": MONTH, "amount_minor": 1}]}),
        ("post", "/budgets/copy", {"to_fy": TO}),
        ("put", "/fx/rates", {"rates": [{"currency": "USD", "rate_date": TODAY.isoformat(), "rate": "83"}]}),
        ("post", "/cost/allocation-rules", {"name": "x", "pool_account": "rent_expense", "driver": "equal",
                                            "targets": [{"cost_center_id": str(centre)}]}),
        ("post", "/forecast-items", {"name": "x", "kind": "revenue", "amount_minor": 1, "start_month": MONTH}),
        ("post", f"/close/periods/{period['periods'][0]['id']}/close", {"status": "locked"}),
        ("post", f"/close/fiscal-years/{period['id']}/close", {}),
        ("post", "/fx/revaluation", {"as_of": TO}),
        ("post", "/consolidation/eliminations", {"as_of": TO}),
        ("post", "/consolidation/intercompany-links", {"kind": "account_pair", "label": "x", "account_a": "1100", "account_b": "2000"}),
    ]
    for method, path, body in denied:
        r = await getattr(accountant, method)(path, body)
        assert r.status_code == 403 and r.json()["error"]["details"]["missing"], f"{method} {path}: {r.text[:200]}"
    # What a preparer may do: read everything, export, and propose journals that someone else approves.
    assert (await accountant.get("/reports/dashboard")).status_code == 200
    assert (await accountant.get(f"/exports/trial-balance.csv?as_of={TO}")).status_code == 200
    proposed = await accountant.ok("post", "/accounting/opening-balances", {
        "lines": [dr("bank_primary", 100), cr("owner_capital", 100)]}, status=201)
    assert proposed["status"] == "pending" and proposed["approval_status"] == "pending"
    own = await accountant.post(f"/approvals/{proposed['approval_request_id']}/decide", {"decision": "approve", "version": 1})
    assert own.status_code == 403


async def test_budgets_allocations_and_fx_rates_are_invisible_across_tenants(world):
    alpha = await world.founder("Alpha Pvt Ltd")
    bravo = await world.founder("Bravo LLP")
    a_centre = add_node(world, alpha, "CC-A")
    a_accounts = {x["system_key"]: x["id"] for x in (await alpha.ok("get", "/ledger/accounts"))["items"]}
    await alpha.journal([dr("rent_expense", 100), cr("bank_primary", 100)])
    await alpha.ok("put", "/budgets", {"cells": [{"account": "rent_expense", "month": MONTH, "amount_minor": 5_000_000,
                                                  "cost_center_id": str(a_centre)}]})
    rule = await alpha.ok("post", "/cost/allocation-rules", {"name": "Alpha rent", "pool_account": "rent_expense",
                                                             "driver": "equal", "targets": [{"cost_center_id": str(a_centre)}]}, status=201)
    run = await alpha.ok("post", f"/cost/allocation-rules/{rule['id']}/run", {"date_from": FROM, "date_to": TO}, status=201)
    await alpha.ok("put", "/fx/rates", {"rates": [{"currency": "USD", "rate_date": TODAY.isoformat(), "rate": "83.25"}]})
    item = await alpha.ok("post", "/forecast-items", {"name": "Alpha secret hire", "kind": "expense", "amount_minor": 1,
                                                      "start_month": MONTH}, status=201)
    sku = (await alpha.ok("post", "/ledger/dimensions", {"kind": "sku", "code": "A-1", "name": "Alpha SKU"}, status=201))["id"]

    # Through the API, Bravo sees nothing of Alpha's and cannot address Alpha's objects by id.
    assert (await bravo.ok("get", "/budgets"))["rows"] == []
    assert (await bravo.ok("get", f"/reports/budget-vs-actual?month={MONTH}"))["rows"] == []
    assert (await bravo.ok("get", "/cost/allocation-rules"))["items"] == []
    assert (await bravo.ok("get", "/fx/rates"))["items"] == [] and (await bravo.ok("get", "/forecast-items"))["items"] == []
    assert (await bravo.ok("get", "/accounting/runs"))["items"] == []
    assert (await bravo.get("/fx/rates/lookup?currency=USD")).status_code == 404
    for method, path, body in (
        ("get", f"/cost/allocation-rules/{rule['id']}", None),
        ("get", f"/cost/allocation-rules/{rule['id']}/preview?{RANGE}", None),
        ("post", f"/cost/allocation-rules/{rule['id']}/run", {"date_from": FROM, "date_to": TO}),
        ("put", f"/cost/allocation-rules/{rule['id']}", {"name": "pwned", "pool_account": "rent_expense", "driver": "equal",
                                                         "targets": [{"cost_center_id": str(a_centre)}]}),
        ("delete", f"/cost/allocation-rules/{rule['id']}", None),
        ("get", f"/accounting/runs/{run['id']}", None),
        ("get", f"/reports/cost-centers/{a_centre}?{RANGE}", None),
        ("put", f"/forecast-items/{item['id']}", {"name": "pwned", "kind": "revenue", "amount_minor": 1, "start_month": MONTH}),
        ("delete", f"/forecast-items/{item['id']}", None),
        ("patch", f"/cost/dimensions/{sku}", {"standard_cost_minor": 1}),
        ("delete", f"/fx/rates/USD/{TODAY.isoformat()}", None),
    ):
        r = await (bravo.get(path) if method == "get" else bravo.delete(path) if method == "delete"
                   else getattr(bravo, method)(path, body))
        assert r.status_code in (404, 422), f"{method} {path} -> {r.status_code} {r.text[:200]}"
        assert r.status_code == 404 or r.json()["error"]["code"] == "unknown_cost_center", r.text
    # References to Alpha's accounts, cost centres and dimensions are refused, not silently accepted.
    foreign = [
        ("put", "/budgets", {"cells": [{"account": a_accounts["rent_expense"], "month": MONTH, "amount_minor": 1}]}, "unknown_account"),
        ("put", "/budgets", {"cells": [{"account": "rent_expense", "month": MONTH, "amount_minor": 1,
                                        "cost_center_id": str(a_centre)}]}, "unknown_cost_center"),
        ("post", "/cost/allocation-rules", {"name": "x", "pool_account": "rent_expense", "driver": "equal",
                                            "targets": [{"cost_center_id": str(a_centre)}]}, "unknown_cost_center"),
        ("post", "/cost/allocation-rules", {"name": "x", "pool_account": a_accounts["rent_expense"], "driver": "equal",
                                            "targets": [{"cost_center_id": str(a_centre)}]}, "unknown_account"),
        ("put", "/cost/volume-plans", {"plans": [{"dimension_id": sku, "month": MONTH, "planned_quantity_milli": 1}]}, "unknown_dimension"),
        ("post", "/consolidation/intercompany-links", {"kind": "account_pair", "label": "x", "account_a": a_accounts["rent_expense"],
                                                       "account_b": a_accounts["bank_primary"]}, "unknown_account"),
    ]
    for method, path, body, code in foreign:
        r = await getattr(bravo, method)(path, body)
        assert r.status_code == 422 and r.json()["error"]["code"] == code, f"{method} {path}: {r.text[:200]}"

    # Raw SQL as the application role pinned to Bravo: Alpha's rows do not exist and cannot be planted.
    async with world.container.db.tenant(bravo.org_id, bravo.user_id) as tx:
        for table in (*OWN_TABLES, "budgets", "fx_rates"):
            assert await tx.fetch_val(f"SELECT count(*) FROM {table}") == 0, table
        assert await tx.execute("UPDATE fx_rates SET rate_e8 = 1 WHERE org_id = %(o)s", {"o": alpha.org_id}) == 0
        assert await tx.execute("DELETE FROM budgets WHERE org_id = %(o)s", {"o": alpha.org_id}) == 0
        assert await tx.execute("UPDATE allocation_rules SET status = 'archived' WHERE id = %(i)s", {"i": rule["id"]}) == 0
    for statement, params in (
        ("INSERT INTO fx_rates (org_id, currency, rate_date, rate_e8) VALUES (%(o)s, 'EUR', CURRENT_DATE, 9000000000)", {"o": alpha.org_id}),
        ("INSERT INTO budgets (org_id, account_id, month, amount_minor) VALUES (%(o)s, %(a)s, %(m)s, 1)",
         {"o": alpha.org_id, "a": a_accounts["rent_expense"], "m": MONTH}),
        ("INSERT INTO allocation_rules (org_id, entity_id, name, pool_account_id) SELECT %(o)s, e.id, 'planted', %(a)s FROM entities e",
         {"o": alpha.org_id, "a": a_accounts["rent_expense"]}),
    ):
        async with world.container.db.tenant(bravo.org_id, bravo.user_id) as tx:
            with pytest.raises(psycopg.Error) as exc:
                await tx.execute(statement, params)
        assert exc.value.sqlstate == "42501", statement
    # A Bravo row cannot reference Alpha's account even inside Bravo's own tenant (composite foreign keys).
    async with world.container.db.tenant(bravo.org_id, bravo.user_id) as tx:
        with pytest.raises(psycopg.Error) as exc:
            await tx.execute("INSERT INTO budgets (org_id, account_id, month, amount_minor) VALUES (app.current_org(), %(a)s, %(m)s, 1)",
                             {"a": a_accounts["rent_expense"], "m": MONTH})
    assert exc.value.sqlstate == "23503"
    # Alpha's data is exactly as Alpha left it.
    assert (await alpha.ok("get", "/budgets"))["rows"][0]["total_minor"] == 5_000_000
    assert (await alpha.ok("get", f"/cost/allocation-rules/{rule['id']}"))["name"] == "Alpha rent"
    assert (await alpha.ok("get", "/fx/rates/lookup?currency=USD"))["rate"] == "83.25"
    assert (await alpha.ok("get", "/forecast-items"))["items"][0]["name"] == "Alpha secret hire"


async def test_every_table_of_this_module_is_tenant_isolated_and_no_context_means_no_rows(world):
    founder = await world.founder()
    centre = add_node(world, founder, "CC-A")
    await founder.journal([dr("rent_expense", 100), cr("bank_primary", 100)])
    rule = await founder.ok("post", "/cost/allocation-rules", {"name": "Rent", "pool_account": "rent_expense", "driver": "equal",
                                                               "targets": [{"cost_center_id": str(centre)}]}, status=201)
    await founder.ok("post", f"/cost/allocation-rules/{rule['id']}/run", {"date_from": FROM, "date_to": TO}, status=201)
    rows = world.sql(
        "SELECT c.relname, c.relrowsecurity AND c.relforcerowsecurity, (SELECT count(*) FROM pg_policy p WHERE p.polrelid = c.oid) "
        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'public' AND c.relname = ANY (%s)",
        (list(OWN_TABLES),))
    assert len(rows) == len(OWN_TABLES) and all(forced and policies >= 1 for _, forced, policies in rows)
    async with world.container.db.system() as tx:
        for table in (*OWN_TABLES, "budgets", "fx_rates"):
            assert await tx.fetch_val(f"SELECT count(*) FROM {table}") == 0, table
    # Runs reach the ledger only through the approval engine: the app role cannot fake a posted run's entries.
    async with world.container.db.tenant(founder.org_id, founder.user_id) as tx:
        with pytest.raises(psycopg.Error) as exc:
            await tx.execute("UPDATE accounting_run_entries SET role = 'reversal'")
    assert exc.value.sqlstate in ("42501", "KX010")
    async with world.container.db.tenant(founder.org_id, founder.user_id) as tx:
        with pytest.raises(psycopg.Error) as exc:
            await tx.execute("UPDATE consolidation_settings SET elimination_entity_id = gen_random_uuid()")
    assert exc.value.sqlstate == "42501"


async def test_every_mutation_leaves_an_audit_record(world):
    founder = await world.founder()
    centre = add_node(world, founder, "CC-A")
    sku = (await founder.ok("post", "/ledger/dimensions", {"kind": "sku", "code": "S-1", "name": "SKU"}, status=201))["id"]
    await founder.ok("post", "/ledger/accounts", {"code": "1150", "name": "Due from group", "type": "asset",
                                                  "subtype": "other_current_asset"}, status=201)
    await founder.ok("post", "/ledger/accounts", {"code": "2150", "name": "Due to group", "type": "liability",
                                                  "subtype": "accrual"}, status=201)
    body = {"name": "Rent", "pool_account": "rent_expense", "driver": "equal", "targets": [{"cost_center_id": str(centre)}]}
    item_body = {"name": "Hire", "kind": "expense", "amount_minor": 1, "start_month": MONTH}
    await founder.ok("put", "/budgets", {"cells": [{"account": "rent_expense", "month": MONTH, "amount_minor": 1}]})
    await founder.ok("post", "/budgets/copy", {"to_fy": month_start(TODAY, 12).isoformat()})
    await founder.ok("patch", f"/cost/dimensions/{sku}", {"standard_cost_minor": 100})
    await founder.ok("put", "/cost/volume-plans", {"plans": [{"dimension_id": sku, "month": MONTH, "planned_quantity_milli": 1000}]})
    rule = await founder.ok("post", "/cost/allocation-rules", body, status=201)
    await founder.ok("put", f"/cost/allocation-rules/{rule['id']}", body)
    await founder.ok("delete", f"/cost/allocation-rules/{rule['id']}")
    item = await founder.ok("post", "/forecast-items", item_body, status=201)
    await founder.ok("put", f"/forecast-items/{item['id']}", item_body)
    await founder.ok("delete", f"/forecast-items/{item['id']}")
    await founder.ok("put", "/fx/rates", {"rates": [{"currency": "USD", "rate_date": TODAY.isoformat(), "rate": "83"}]})
    await founder.ok("delete", f"/fx/rates/USD/{TODAY.isoformat()}")
    link = await founder.ok("post", "/consolidation/intercompany-links", {
        "kind": "account_pair", "label": "IC", "account_a": "1150", "account_b": "2150"}, status=201)
    await founder.ok("delete", f"/consolidation/intercompany-links/{link['id']}")
    assert audit_actions(world, founder) == [
        "accounting.budget_updated", "accounting.budget_copied", "accounting.dimension_updated",
        "accounting.volume_plan_updated", "accounting.allocation_rule_created", "accounting.allocation_rule_updated",
        "accounting.allocation_rule_archived", "accounting.forecast_item_created", "accounting.forecast_item_updated",
        "accounting.forecast_item_archived", "accounting.fx_rates_updated", "accounting.fx_rate_deleted",
        "accounting.intercompany_link_created", "accounting.intercompany_link_archived"]
    assert (await founder.ok("get", "/ledger/verify"))["audit_log"]["ok"] is True
