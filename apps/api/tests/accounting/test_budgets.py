"""Budgets: grid, bulk upsert, copy-forward with uplift, budget vs actual signs."""

from __future__ import annotations

from datetime import date

from tests.accounting.support import TODAY, add_node, audit_actions, month_start
from tests.helpers import cr, dr

MONTH = month_start(TODAY)


async def test_budget_grid_bulk_upsert_and_clear(world):
    founder = await world.founder()
    eng = add_node(world, founder, "ENG", kind="department")
    grid = await founder.ok("get", "/budgets")
    fy_start = date.fromisoformat(grid["fiscal_year"]["start_date"])
    assert len(grid["months"]) == 12 and grid["months"][0] == fy_start.isoformat() and grid["rows"] == []

    written = await founder.ok("put", "/budgets", {"cells": [
        {"account": "revenue_services", "month": MONTH.isoformat(), "amount_minor": 10_000_000},
        {"account": "rent_expense", "month": MONTH.isoformat(), "amount_minor": 2_000_000, "note": "HQ lease"},
        {"account": "6120", "month": MONTH.isoformat(), "amount_minor": 500_000, "cost_center_id": str(eng)},
        {"account": "6120", "month": MONTH.isoformat(), "amount_minor": 300_000},   # same account, org level
    ]})
    assert written == {"written": 4, "cleared": 0}
    grid = await founder.ok("get", "/budgets")
    by = {(r["code"], r["cost_center_code"]): r for r in grid["rows"]}
    assert by[("6120", "ENG")]["cells"] == {MONTH.isoformat(): 500_000}
    assert by[("6120", None)]["total_minor"] == 300_000 and by[("6100", None)]["notes"] == {MONTH.isoformat(): "HQ lease"}
    assert grid["totals"]["income"][MONTH.isoformat()] == 10_000_000
    assert grid["totals"]["expense"][MONTH.isoformat()] == 2_800_000
    assert grid["totals"]["net_total_minor"] == 7_200_000
    assert [r["cost_center_code"] for r in (await founder.ok("get", f"/budgets?cost_center_id={eng}"))["rows"]] == ["ENG"]
    assert len((await founder.ok("get", "/budgets?org_level_only=true"))["rows"]) == 3

    # Upsert overwrites, null clears; the whole call is one audited change.
    again = await founder.ok("put", "/budgets", {"cells": [
        {"account": "rent_expense", "month": MONTH.isoformat(), "amount_minor": 2_500_000},
        {"account": "6120", "month": MONTH.isoformat(), "amount_minor": None}]})
    assert again == {"written": 1, "cleared": 1}
    grid = await founder.ok("get", "/budgets")
    assert {(r["code"], r["cost_center_code"]): r["total_minor"] for r in grid["rows"]} == {
        ("4010", None): 10_000_000, ("6100", None): 2_500_000, ("6120", "ENG"): 500_000}
    assert audit_actions(world, founder, "accounting.budget") == ["accounting.budget_updated"] * 2


async def test_budget_validation_rejects_bad_cells(world):
    founder = await world.founder()
    cases = [
        ({"account": "bank_primary", "month": MONTH.isoformat(), "amount_minor": 1}, "not_a_pnl_account"),
        ({"account": "rent_expense", "month": MONTH.replace(day=15).isoformat(), "amount_minor": 1}, "invalid_month"),
        ({"account": "no_such_account", "month": MONTH.isoformat(), "amount_minor": 1}, "unknown_account"),
        ({"account": "rent_expense", "month": MONTH.isoformat(), "amount_minor": 1,
          "cost_center_id": "00000000-0000-4000-8000-000000000001"}, "unknown_cost_center"),
    ]
    for cell, code in cases:
        r = await founder.put("/budgets", {"cells": [cell]})
        assert r.status_code == 422 and r.json()["error"]["code"] == code, r.text
    dup = {"account": "rent_expense", "month": MONTH.isoformat(), "amount_minor": 1}
    r = await founder.put("/budgets", {"cells": [dup, dup]})
    assert r.status_code == 422 and r.json()["error"]["code"] == "duplicate_cell"
    assert (await founder.put("/budgets", {"cells": [{**dup, "amount_minor": 1.5}]})).status_code == 422   # no floats
    assert world.sql("SELECT count(*) FROM budgets WHERE org_id = %s", (founder.org_id,))[0][0] == 0


async def test_copy_previous_year_with_uplift_rounds_each_cell_half_up(world):
    founder = await world.founder()
    grid = await founder.ok("get", "/budgets")
    fy_start = date.fromisoformat(grid["fiscal_year"]["start_date"])
    second = month_start(fy_start, 1)
    await founder.ok("put", "/budgets", {"cells": [
        {"account": "revenue_services", "month": fy_start.isoformat(), "amount_minor": 10_000_000},
        {"account": "rent_expense", "month": fy_start.isoformat(), "amount_minor": 333},        # 7.5% = 24.975 -> 25
        {"account": "rent_expense", "month": second.isoformat(), "amount_minor": 1_000_001},  # 7.5% = 75000.075 -> 75000
    ]})
    next_year = month_start(fy_start, 12)
    copied = await founder.ok("post", "/budgets/copy", {"to_fy": next_year.isoformat(), "uplift_bps": 750})
    assert copied["written"] == 3 and copied["skipped_existing"] == 0 and copied["uplift_bps"] == 750
    assert copied["source_total_minor"] == 11_000_334 and copied["target_total_minor"] == 10_750_000 + 358 + 1_075_001
    target = await founder.ok("get", f"/budgets?fy={next_year.isoformat()}")
    cells = {(r["code"], m): v for r in target["rows"] for m, v in r["cells"].items()}
    assert cells == {("4010", next_year.isoformat()): 10_750_000, ("6100", next_year.isoformat()): 358,
                     ("6100", month_start(next_year, 1).isoformat()): 1_075_001}

    # A second copy keeps what is there unless told to overwrite.
    kept = await founder.ok("post", "/budgets/copy", {"to_fy": next_year.isoformat(), "uplift_bps": 0})
    assert kept["written"] == 0 and kept["skipped_existing"] == 3
    over = await founder.ok("post", "/budgets/copy", {"to_fy": next_year.isoformat(), "uplift_bps": -1000, "overwrite": True})
    assert over["written"] == 3 and over["target_total_minor"] == 9_000_000 + 300 + 900_001
    empty = await founder.post("/budgets/copy", {"to_fy": month_start(fy_start, 36).isoformat()})
    assert empty.status_code == 422 and empty.json()["error"]["code"] == "nothing_to_copy"
    assert audit_actions(world, founder, "accounting.budget_copied") == ["accounting.budget_copied"] * 3


async def test_budget_vs_actual_signs_for_income_and_expense(world):
    founder = await world.founder()
    eng = add_node(world, founder, "ENG", kind="department")
    m = MONTH.isoformat()
    await founder.ok("put", "/budgets", {"cells": [
        {"account": "revenue_services", "month": m, "amount_minor": 10_000_000},
        {"account": "rent_expense", "month": m, "amount_minor": 2_000_000},
        {"account": "cloud_expense", "month": m, "amount_minor": 800_000, "cost_center_id": str(eng)},
        {"account": "travel_expense", "month": m, "amount_minor": 100_000},
    ]})
    await founder.journal([dr("bank_primary", 120000), cr("revenue_services", 120000)])            # beat the plan
    await founder.journal([dr("rent_expense", 25000), cr("bank_primary", 25000)])                  # overspent
    await founder.journal([dr("cloud_expense", 6000, cost_center_id=str(eng)), cr("bank_primary", 6000)])  # underspent
    await founder.journal([dr("marketing_expense", 1500), cr("bank_primary", 1500)])               # never budgeted

    report = await founder.ok("get", f"/reports/budget-vs-actual?month={m}")
    by = {r["code"]: r for r in report["rows"]}
    assert by["4010"]["month"] == {"budget_minor": 10_000_000, "actual_minor": 12_000_000, "variance_minor": 2_000_000,
                                   "variance_bps": 2000, "status": "favourable"}
    assert by["6100"]["month"] == {"budget_minor": 2_000_000, "actual_minor": 2_500_000, "variance_minor": 500_000,
                                   "variance_bps": 2500, "status": "unfavourable"}
    assert by["6120"]["month"]["variance_minor"] == -200_000 and by["6120"]["month"]["status"] == "favourable"
    assert by["6150"]["month"] == {"budget_minor": 100_000, "actual_minor": 0, "variance_minor": -100_000,
                                   "variance_bps": -10_000, "status": "favourable"}
    # No budget at all: the percentage is null (not 0, not infinity) and spending is unfavourable.
    assert by["6140"]["month"] == {"budget_minor": 0, "actual_minor": 150_000, "variance_minor": 150_000,
                                   "variance_bps": None, "status": "unfavourable"}
    assert by["4010"]["ytd"] == by["4010"]["month"]            # everything happened this month
    totals = report["totals"]
    assert totals["income"]["month"]["status"] == "favourable"
    assert totals["expense"]["month"]["budget_minor"] == 2_900_000 and totals["expense"]["month"]["actual_minor"] == 3_250_000
    assert totals["expense"]["month"]["status"] == "unfavourable"
    assert totals["net"]["month"] == {"budget_minor": 7_100_000, "actual_minor": 8_750_000, "variance_minor": 1_650_000,
                                      "variance_bps": 2324, "status": "favourable"}

    # Per cost centre: ENG has its own budget and actuals; everything else is organisation level.
    centres = await founder.ok("get", f"/reports/budget-vs-actual?month={m}&group_by=cost_center")
    rows = {r["code"]: r for r in centres["rows"]}
    assert rows["ENG"]["expense"]["month"] == {"budget_minor": 800_000, "actual_minor": 600_000, "variance_minor": -200_000,
                                               "variance_bps": -2500, "status": "favourable"}
    assert rows[None]["income"]["month"]["actual_minor"] == 12_000_000
    assert rows[None]["expense"]["month"]["actual_minor"] == 2_650_000
    assert rows["ENG"]["net"]["month"]["status"] == "favourable"     # spent less => net better than plan
    assert centres["totals"] == totals
    only_eng = await founder.ok("get", f"/reports/budget-vs-actual?month={m}&cost_center_id={eng}")
    assert [r["code"] for r in only_eng["rows"]] == ["6120"]


async def test_on_budget_and_year_to_date_accumulate(world):
    founder = await world.founder()
    grid = await founder.ok("get", "/budgets")
    fy_start = date.fromisoformat(grid["fiscal_year"]["start_date"])
    months = [month_start(fy_start, i) for i in range(12) if month_start(fy_start, i) <= MONTH]
    await founder.ok("put", "/budgets", {"cells": [
        {"account": "rent_expense", "month": mo.isoformat(), "amount_minor": 1_000_000} for mo in months]})
    for mo in months:
        await founder.journal([dr("rent_expense", 10000), cr("bank_primary", 10000)], on=mo)
    report = await founder.ok("get", f"/reports/budget-vs-actual?month={MONTH.isoformat()}")
    row = report["rows"][0]
    assert row["month"] == {"budget_minor": 1_000_000, "actual_minor": 1_000_000, "variance_minor": 0,
                            "variance_bps": 0, "status": "on_budget"}
    assert row["ytd"]["budget_minor"] == row["ytd"]["actual_minor"] == 1_000_000 * len(months)
    assert report["ytd_from"] == fy_start.isoformat()
