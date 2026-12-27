"""Management accounting: trend, burn, runway, forecast, scenarios, ratios and the dashboard."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from koshai.core.money import allocate
from koshai.modules.accounting.common import bps, fmt_x100, ratio, x100
from koshai.modules.accounting.fpa import runway_figure
from tests.accounting.support import TODAY, approve, month_end, month_start, with_history
from tests.helpers import cr, dr

M1, M2, M3 = (month_start(TODAY, -3), month_start(TODAY, -2), month_start(TODAY, -1))   # three complete months
AS_OF = TODAY.isoformat()


async def _three_months_of_history(founder) -> None:
    """Capital of ₹10,00,000, then three complete months of collections and spending."""
    await with_history(founder)
    await founder.journal([dr("bank_primary", 1_000_000), cr("owner_capital", 1_000_000)], on=M1, narration="Seed")
    plan = {M1: (30_000, 100_000, 60_000), M2: (40_000, 120_000, 70_000), M3: (50_000, 140_000, 80_000)}
    for month, (collected, paid, payroll) in plan.items():
        await founder.journal([dr("bank_primary", collected), cr("revenue_services", collected)], on=month + timedelta(days=4))
        await founder.journal([dr("salaries_expense", payroll), dr("rent_expense", paid - payroll), cr("bank_primary", paid)],
                              on=month + timedelta(days=9))


# --- pure helpers ----------------------------------------------------------------------


def test_ratio_helpers_never_return_zero_or_infinity_for_a_zero_denominator():
    assert x100(1, 0) is None and bps(5, 0) is None and fmt_x100(None) is None
    assert fmt_x100(185) == "1.85" and fmt_x100(-5) == "-0.05" and fmt_x100(12_300) == "123.00"
    assert x100(1, 3) == 33 and x100(2, 3) == 67 and x100(-1, 8, 100) == -1250          # half-up, away from zero
    assert bps(1, 3) == 3333 and bps(-1, -4) == -2500
    empty = ratio("current_ratio", "Current ratio", "x", 500, 0, "current assets ÷ current liabilities")
    assert empty["value"] is None and empty["value_x100"] is None and empty["reason"] == "denominator_is_zero"
    assert empty["numerator_minor"] == 500 and empty["denominator_minor"] == 0
    assert ratio("m", "Margin", "percent", 1, 3, "a ÷ b", factor=100)["value"] == "33.33"


def test_runway_is_null_when_not_burning_and_zero_when_cash_is_gone():
    assert runway_figure(1_000_000, 0)["value"] is None and runway_figure(1_000_000, 0)["status"] == "not_burning_cash"
    assert runway_figure(1_000_000, -50)["value"] is None
    assert runway_figure(1_000_000, 300_000)["value"] == "3.33" and runway_figure(1_000_000, 300_000)["status"] == "burning"
    gone = runway_figure(-5, 300_000)
    assert gone["value"] == "0.00" and gone["status"] == "out_of_cash" and gone["numerator_minor"] == -5


# --- trend, burn, runway ---------------------------------------------------------------


async def test_trend_series_by_month_and_section(world):
    founder = await world.founder()
    await _three_months_of_history(founder)
    await founder.journal([dr("bank_primary", 5_000), cr("interest_income", 5_000)], on=TODAY)
    trend = await founder.ok("get", f"/reports/trend?months=4&as_of={AS_OF}")
    months = {m["month"]: m for m in trend["months"]}
    assert list(months) == [d.isoformat() for d in (M1, M2, M3, month_start(TODAY))]
    first = months[M1.isoformat()]
    assert first["revenue_minor"] == 3_000_000 and first["expenses"]["payroll"] == 6_000_000
    assert first["expenses"]["opex"] == 4_000_000 and first["total_expense_minor"] == 10_000_000
    assert first["net_profit_minor"] == -7_000_000
    assert first["cash_in_minor"] == 3_000_000 and first["gross_burn_minor"] == 10_000_000 and first["net_burn_minor"] == 7_000_000
    assert first["financing_in_minor"] == 100_000_000                     # the seed money is financing, not income
    assert first["cash_closing_minor"] == 93_000_000
    assert [months[d.isoformat()]["cash_closing_minor"] for d in (M2, M3)] == [85_000_000, 76_000_000]
    current = months[month_start(TODAY).isoformat()]
    assert current["other_income_minor"] == 500_000 and current["cash_closing_minor"] == 76_500_000
    assert current["is_partial"] == (month_end(TODAY) > TODAY)
    assert trend["totals"]["net_profit_minor"] == -24_000_000 + 500_000
    assert (await founder.get("/reports/trend?months=0")).status_code == 422


async def test_burn_and_runway_with_the_method_spelled_out(world):
    founder = await world.founder()
    await _three_months_of_history(founder)
    burn = await founder.ok("get", f"/reports/burn?as_of={AS_OF}")
    assert burn["gross_burn_minor"] == 12_000_000 and burn["cash_in_minor"] == 4_000_000 and burn["net_burn_minor"] == 8_000_000
    assert burn["cash_minor"] == 76_000_000
    assert burn["runway_months"] == "9.50" and burn["runway_months_x100"] == 950 and burn["runway_status"] == "burning"
    assert [w["month"] for w in burn["window"]] == [M1.isoformat(), M2.isoformat(), M3.isoformat()]
    method = burn["method"]
    assert method["basis"] == "cash" and method["window_months"] == 3 and method["partial_month"] is False
    assert "financing" in method["excluded"] and "÷" in method["runway"]
    assert burn["runway"]["numerator_minor"] == 76_000_000 and burn["runway"]["denominator_minor"] == 8_000_000
    # Spending in the current (incomplete) month changes cash, not the three-month average.
    await founder.journal([dr("marketing_expense", 10_000), cr("bank_primary", 10_000)], on=TODAY)
    later = await founder.ok("get", f"/reports/burn?as_of={AS_OF}")
    assert later["net_burn_minor"] == 8_000_000 and later["cash_minor"] == 75_000_000 and later["runway_months"] == "9.38"


async def test_young_books_fall_back_to_month_to_date_and_profitable_books_have_no_runway(world):
    founder = await world.founder()
    empty = await founder.ok("get", "/reports/burn")
    assert empty["net_burn_minor"] == 0 and empty["runway_months"] is None and empty["method"]["window_months"] == 0
    assert empty["runway_status"] == empty["runway"]["reason"] == "nothing_recorded"  # not the same as "not burning cash"
    assert (await founder.ok("get", "/reports/dashboard"))["runway"]["status"] == "nothing_recorded"
    await founder.journal([dr("bank_primary", 100_000), cr("owner_capital", 100_000)])
    await founder.journal([dr("rent_expense", 25_000), cr("bank_primary", 25_000)])
    young = await founder.ok("get", "/reports/burn")
    assert young["method"]["partial_month"] is True and young["method"]["window_months"] == 1
    assert young["net_burn_minor"] == 2_500_000 and young["runway_months"] == "3.00"
    await founder.journal([dr("bank_primary", 90_000), cr("revenue_services", 90_000)])
    profitable = await founder.ok("get", "/reports/burn")
    assert profitable["net_burn_minor"] == -6_500_000
    assert profitable["runway_months"] is None and profitable["runway_status"] == "not_burning_cash"
    assert profitable["runway"]["reason"] == "not_burning_cash"


# --- forecast & scenario ---------------------------------------------------------------


async def test_forecast_is_trailing_average_plus_known_items_and_states_its_assumptions(world):
    founder = await world.founder()
    await _three_months_of_history(founder)
    this_month, next_month = month_start(TODAY), month_start(TODAY, 1)
    hire = await founder.ok("post", "/forecast-items", {"name": "Senior engineer joining", "kind": "expense",
                                                        "section": "payroll", "amount_minor": 1_500_000,
                                                        "start_month": next_month.isoformat()}, status=201)
    await founder.ok("post", "/forecast-items", {"name": "Laptop refresh", "kind": "cash_out", "amount_minor": 900_000,
                                                 "recurrence": "once", "start_month": this_month.isoformat()}, status=201)
    forecast = await founder.ok("get", f"/reports/forecast?as_of={AS_OF}")
    assert forecast["horizon_months"] == 12 and len(forecast["months"]) == 12
    a = forecast["assumptions"]
    assert a["baseline_window_months"] == 3 and a["insufficient_history"] is False
    assert a["baseline"]["revenue_minor"] == 4_000_000 and a["baseline"]["expenses"]["payroll"] == 7_000_000
    assert a["baseline"]["expenses"]["opex"] == 5_000_000 and a["baseline"]["net_burn_minor"] == 8_000_000
    assert a["anchor_date"] == (this_month - timedelta(days=1)).isoformat() and a["opening_cash_minor"] == 76_000_000
    assert [i["name"] for i in a["known_items"]] == ["Laptop refresh", "Senior engineer joining"] and len(a["rules"]) >= 5

    first, second = forecast["months"][0], forecast["months"][1]
    assert first["month"] == this_month.isoformat() and first["revenue_minor"] == 4_000_000
    assert first["expenses"]["payroll"] == 7_000_000 and first["cash_out_minor"] == 12_000_000 + 900_000   # one-off laptop spend
    assert first["closing_cash_minor"] == 76_000_000 + 4_000_000 - 12_900_000
    assert second["expenses"]["payroll"] == 8_500_000 and second["net_profit_minor"] == 4_000_000 - 13_500_000
    assert second["cash_out_minor"] == 13_500_000 and second["items_applied"] == [hire["id"]]
    assert second["opening_cash_minor"] == first["closing_cash_minor"]
    # ₹6,71,000 after month 1, then ₹95,000 net burn a month: cash runs out in the 9th forecast month.
    assert forecast["months_until_cash_out"] == 8 and forecast["cash_out_month"] == month_start(TODAY, 8).isoformat()

    grown = await founder.ok("get", f"/reports/forecast?as_of={AS_OF}&revenue_growth_bps=1000&months=3")
    assert [m["revenue_minor"] for m in grown["months"]] == [4_400_000, 4_840_000, 5_324_000]
    assert grown["assumptions"]["revenue_growth_bps"] == 1000

    await founder.ok("put", f"/forecast-items/{hire['id']}", {"name": "Senior engineer joining", "kind": "expense",
                                                              "amount_minor": 2_000_000, "start_month": next_month.isoformat(),
                                                              "end_month": month_start(TODAY, 2).isoformat()})
    edited = await founder.ok("get", f"/reports/forecast?as_of={AS_OF}&months=4")
    assert [m["expenses"]["opex"] for m in edited["months"]] == [5_000_000, 7_000_000, 7_000_000, 5_000_000]  # default section, ends
    assert (await founder.delete(f"/forecast-items/{hire['id']}")).status_code == 204
    assert (await founder.ok("get", "/forecast-items"))["total"] == 1
    bad = await founder.post("/forecast-items", {"name": "x", "kind": "revenue", "section": "opex", "amount_minor": 1,
                                                 "start_month": next_month.isoformat()})
    assert bad.status_code == 422


async def test_forecast_and_runway_are_deterministic(world):
    founder = await world.founder()
    await _three_months_of_history(founder)
    await founder.ok("post", "/forecast-items", {"name": "New retainer", "kind": "revenue", "amount_minor": 2_500_000,
                                                 "start_month": month_start(TODAY, 2).isoformat()}, status=201)
    paths = [f"/reports/forecast?as_of={AS_OF}&revenue_growth_bps=250", f"/reports/burn?as_of={AS_OF}",
             f"/reports/scenario?as_of={AS_OF}&extra_monthly_cost_minor=1500000", f"/reports/ratios?as_of={AS_OF}",
             f"/reports/trend?as_of={AS_OF}", f"/reports/dashboard?as_of={AS_OF}"]
    first = [(await founder.get(p)).content for p in paths]
    second = [(await founder.get(p)).content for p in paths]
    assert first == second                                   # same ledger, same bytes
    # Reads leave no trace in the ledger or the audit chain either.
    assert world.sql("SELECT count(*) FROM audit_log WHERE org_id = %s AND action LIKE 'accounting.forecast_item%%'",
                     (founder.org_id,))[0][0] == 1


async def test_scenario_shows_runway_impact(world):
    founder = await world.founder()
    await _three_months_of_history(founder)
    base = await founder.ok("get", f"/reports/scenario?as_of={AS_OF}")
    assert base["baseline"]["runway_months"] == base["scenario"]["runway_months"] == "9.50"
    assert base["impact"]["runway_months_delta"] == "0.00"

    hire = await founder.ok("get", f"/reports/scenario?as_of={AS_OF}&extra_monthly_cost_minor=2000000")
    assert hire["scenario"]["net_burn_minor"] == 10_000_000 and hire["scenario"]["runway_months"] == "7.60"
    assert hire["impact"] == {"runway_months_delta": "-1.90", "runway_months_delta_x100": -190,
                              "net_burn_delta_minor": 2_000_000, "cash_delta_minor": 0}
    assert hire["scenario"]["projection"]["months_until_cash_out"] < hire["baseline"]["projection"]["months_until_cash_out"]

    raise_ = await founder.ok("get", f"/reports/scenario?as_of={AS_OF}&one_off_cash_minor=24000000&extra_monthly_revenue_minor=3000000")
    assert raise_["scenario"]["cash_minor"] == 100_000_000 and raise_["scenario"]["net_burn_minor"] == 5_000_000
    assert raise_["scenario"]["runway_months"] == "20.00" and raise_["impact"]["runway_months_delta"] == "10.50"

    breakeven = await founder.ok("get", f"/reports/scenario?as_of={AS_OF}&extra_monthly_revenue_minor=8000000")
    assert breakeven["scenario"]["net_burn_minor"] == 0 and breakeven["scenario"]["runway_months"] is None
    assert breakeven["scenario"]["runway_status"] == "not_burning_cash" and breakeven["impact"]["runway_months_delta"] is None
    assert breakeven["scenario"]["projection"]["cash_out_month"] is None
    assert world.sql("SELECT count(*) FROM audit_log WHERE org_id = %s AND action LIKE 'accounting.%%'", (founder.org_id,))[0][0] == 0


# --- ratios ----------------------------------------------------------------------------


async def test_ratios_with_zero_denominators_are_null_with_a_reason(world):
    founder = await world.founder()
    report = await founder.ok("get", "/reports/ratios")
    keys = [r["key"] for r in report["ratios"]]
    assert keys == ["current_ratio", "quick_ratio", "debt_to_equity", "gross_margin", "ebitda_margin", "net_margin",
                    "burn_multiple", "runway", "dso", "dpo"]
    for item in report["ratios"]:
        assert item["value"] is None and item["value_x100"] is None and item["reason"], item["key"]
        assert item["formula"] and "numerator_minor" in item and "denominator_minor" in item
    assert set(report["by_key"].values()) == {None}

    # Assets but no liabilities, revenue but no receivables: some ratios exist, the rest stay null.
    await founder.journal([dr("bank_primary", 50_000), cr("owner_capital", 50_000)])
    await founder.journal([dr("bank_primary", 10_000), cr("revenue_services", 10_000)])
    by = {r["key"]: r for r in (await founder.ok("get", "/reports/ratios"))["ratios"]}
    assert by["current_ratio"]["value"] is None and by["current_ratio"]["reason"] == "denominator_is_zero"
    assert by["current_ratio"]["numerator_minor"] == 6_000_000
    assert by["debt_to_equity"]["value"] == "0.00" and by["net_margin"]["value"] == "100.00"
    assert by["dso"]["value"] == "0.00" and by["dpo"]["value"] is None


async def test_ratios_drill_down_to_their_accounts(world):
    founder = await world.founder()
    await _three_months_of_history(founder)
    d = M3 + timedelta(days=15)
    await founder.journal([dr("accounts_receivable", 20_000), cr("revenue_services", 20_000)], on=d)
    await founder.journal([dr("cogs_hosting", 12_000), cr("accounts_payable", 12_000)], on=d)
    await founder.journal([dr("bank_primary", 100_000), cr("loans_payable", 100_000)], on=d)
    await founder.journal([dr("fixed_assets", 30_000), cr("bank_primary", 30_000)], on=d)
    fy_start = (await founder.ok("get", "/budgets"))["fiscal_year"]["start_date"]
    report = await founder.ok("get", f"/reports/ratios?as_of={AS_OF}&date_from={M1.isoformat()}")
    by = {r["key"]: r for r in report["ratios"]}
    days = (TODAY - M1).days + 1
    assert report["period"] == {"date_from": M1.isoformat(), "date_to": AS_OF, "days": days}

    cash = 760_000 + 100_000 - 30_000
    assert by["current_ratio"]["numerator_minor"] == (cash + 20_000) * 100 and by["current_ratio"]["denominator_minor"] == 1_200_000
    assert by["current_ratio"]["value"] == "70.83" and by["quick_ratio"]["value"] == "70.83"
    revenue, cogs, people, opex = 140_000, 12_000, 210_000, 150_000
    equity = 1_000_000 + revenue - cogs - people - opex
    assert by["debt_to_equity"]["numerator_minor"] == 10_000_000 and by["debt_to_equity"]["denominator_minor"] == equity * 100
    assert by["gross_margin"]["value"] == "91.43" and by["ebitda_margin"]["value"] == "-165.71" == by["net_margin"]["value"]
    assert by["dso"]["value"] == fmt_x100(x100(20_000, 140_000, days))
    assert by["dpo"]["value"] == fmt_x100(x100(12_000, 162_000, days))
    assert by["runway"]["unit"] == "months" and by["burn_multiple"]["reason"] == "insufficient_history"

    # Every figure is traceable: the components list the accounts and sum to the numerator / denominator.
    for key in ("current_ratio", "quick_ratio", "debt_to_equity", "gross_margin", "ebitda_margin", "net_margin", "dso", "dpo"):
        for side in ("numerator", "denominator"):
            parts = by[key]["components"][side]
            assert sum(part["sign"] * part["amount_minor"] for part in parts) == by[key][f"{side}_minor"], (key, side)
            for part in parts:
                assert sum(a["amount_minor"] for a in part["accounts"]) == part["amount_minor"]
    receivable = by["dso"]["components"]["numerator"][0]["accounts"]
    assert [(a["code"], a["amount_minor"]) for a in receivable] == [("1100", 2_000_000)]
    default_period = await founder.ok("get", f"/reports/ratios?as_of={AS_OF}")
    assert default_period["period"]["date_from"] == fy_start                       # fiscal year to date by default


# --- dashboard -------------------------------------------------------------------------


async def test_dashboard_gives_the_home_screen_everything_in_one_call(world):
    founder = await world.founder()
    await _three_months_of_history(founder)
    await founder.journal([dr("accounts_receivable", 20_000), cr("revenue_services", 20_000)], on=TODAY)
    await founder.journal([dr("cloud_expense", 6_000), cr("accounts_payable", 6_000)], on=TODAY)
    await founder.journal([dr("rent_expense", 9_000), cr("bank_primary", 9_000)], on=TODAY)
    dash = await founder.ok("get", "/reports/dashboard")
    assert dash["as_of"] == AS_OF and dash["base_currency"] == "INR"
    assert dash["cash"]["total_minor"] == 75_100_000 and dash["cash"]["accounts"][0]["code"] == "1010"
    assert dash["month_to_date"] == {"from": month_start(TODAY).isoformat(), "revenue_minor": 2_000_000,
                                     "other_income_minor": 0, "income_minor": 2_000_000, "expense_minor": 1_500_000,
                                     "net_profit_minor": 500_000}
    fy_start = date.fromisoformat(dash["fiscal_year"]["start_date"])
    in_year = [(m, collected, paid) for m, collected, paid in ((M1, 30_000, 100_000), (M2, 40_000, 120_000), (M3, 50_000, 140_000))
               if m >= fy_start]
    assert dash["fiscal_year_to_date"]["revenue_minor"] == (sum(c for _, c, _ in in_year) + 20_000) * 100
    assert dash["fiscal_year_to_date"]["expense_minor"] == (sum(p for _, _, p in in_year) + 15_000) * 100
    assert dash["burn"]["net_burn_minor"] == 8_000_000 and dash["runway"] == {"months": "9.39", "months_x100": 939, "status": "burning"}
    assert len(dash["trend"]) == 12 and dash["trend"][-1]["month"] == month_start(TODAY).isoformat()
    assert dash["trend"][-1]["cash_closing_minor"] == dash["cash"]["total_minor"]
    assert dash["receivables"]["total_minor"] == 2_000_000 and dash["payables"]["total_minor"] == 600_000
    top = dash["top_expenses"]
    assert len(top) <= 5 and top == sorted(top, key=lambda r: (-r["fytd_minor"], r["code"]))
    assert top[0]["code"] == "6000" and sum(t["share_of_expense_bps"] for t in top) <= 10_001
    assert dash["approvals"] == {"pending_for_you": 0} and dash["proposals"]["unposted"] == 0
    assert dash["chain"]["ok"] is True and dash["chain"]["mode"] == "full" and dash["chain"]["checked"] == dash["chain"]["entries"]
    assert dash["checks"] == {"cash_matches_ledger": True, "cash_difference_minor": 0}
    assert (await founder.ok("get", "/reports/dashboard?top=1"))["top_expenses"] == top[:1]


async def test_dashboard_counts_what_is_waiting_and_flags_a_broken_chain(world, admin_conn):
    founder = await world.founder()
    cfo = await world.member(founder, "finance_manager", "Meera CFO")
    first = await founder.journal([dr("rent_expense", 100), cr("bank_primary", 100)])
    await founder.journal([dr("rent_expense", 200), cr("bank_primary", 200)])
    await founder.ok("post", "/accounting/opening-balances", {
        "lines": [dr("bank_primary", 5000), cr("owner_capital", 5000)]}, status=201)
    mine = await founder.ok("get", "/reports/dashboard")
    theirs = await cfo.ok("get", "/reports/dashboard")
    assert mine["approvals"]["pending_for_you"] == 0 and theirs["approvals"]["pending_for_you"] == 3
    assert mine["proposals"] == {"unposted": 3, "journals": 2, "accounting_runs": 1} == theirs["proposals"]
    assert mine["cash"]["total_minor"] == 0 and mine["chain"]["entries"] == 0 and mine["chain"]["ok"] is True
    await approve(cfo, first["approval_request_id"])
    assert (await cfo.ok("get", "/reports/dashboard"))["approvals"]["pending_for_you"] == 2

    # A rogue DBA edits a posted line: the home screen says so.
    admin_conn.execute("ALTER TABLE ledger_lines DISABLE TRIGGER USER")
    try:
        admin_conn.execute("UPDATE ledger_lines SET debit_minor = debit_minor + 1 WHERE org_id = %s AND debit_minor > 0",
                           (founder.org_id,))
    finally:
        admin_conn.execute("ALTER TABLE ledger_lines ENABLE TRIGGER USER")
    assert (await founder.ok("get", "/reports/dashboard"))["chain"]["ok"] is False


@pytest.mark.slow
@settings(max_examples=12, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(data=st.data())
async def test_dashboard_cash_always_equals_balance_sheet_cash(world, data):
    """After any sequence of balanced postings the dashboard and the balance sheet agree, and the sheet balances."""
    founder = await world.founder()
    cash_accounts = ["bank_primary", "cash_on_hand"]
    others = ["revenue_services", "rent_expense", "accounts_receivable", "accounts_payable", "owner_capital",
              "fixed_assets", "loans_payable", "salaries_expense", "interest_income", "gst_input_igst"]
    for i in range(data.draw(st.integers(min_value=1, max_value=10))):
        total = data.draw(st.integers(min_value=1, max_value=90_000_000))
        debit_pool = data.draw(st.lists(st.sampled_from(cash_accounts + others), min_size=1, max_size=3, unique=True))
        credit_pool = data.draw(st.lists(st.sampled_from([a for a in cash_accounts + others if a not in debit_pool]),
                                         min_size=1, max_size=3, unique=True))
        debits = allocate(total, data.draw(st.lists(st.integers(1, 50), min_size=len(debit_pool), max_size=len(debit_pool))))
        credits = allocate(total, data.draw(st.lists(st.integers(1, 50), min_size=len(credit_pool), max_size=len(credit_pool))))
        lines = [{"account": a, "debit_minor": v} for a, v in zip(debit_pool, debits, strict=True) if v > 0]
        lines += [{"account": a, "credit_minor": v} for a, v in zip(credit_pool, credits, strict=True) if v > 0]
        await founder.ok("post", "/ledger/journals", {"entry_date": AS_OF, "narration": f"random {i}", "lines": lines})

    dash = await founder.ok("get", f"/reports/dashboard?as_of={AS_OF}")
    sheet = await founder.ok("get", f"/reports/balance-sheet?as_of={AS_OF}")
    sheet_cash = sum(line["amount_minor"] for line in sheet["groups"]["current_assets"] if line["code"] in ("1000", "1010"))
    assert dash["cash"]["total_minor"] == sheet_cash
    assert sheet["checks"]["balanced"] and sheet["checks"]["difference_minor"] == 0
    assert dash["checks"]["cash_matches_ledger"] and dash["trend"][-1]["cash_closing_minor"] == sheet_cash
    pnl = await founder.ok("get", f"/reports/profit-loss?date_from={month_start(TODAY).isoformat()}&date_to={AS_OF}")
    assert dash["month_to_date"]["net_profit_minor"] == pnl["summary"]["net_profit_minor"]
    cash_flow = await founder.ok("get", f"/reports/cash-flow?date_from={month_start(TODAY).isoformat()}&date_to={AS_OF}")
    assert dash["trend"][-1]["net_cash_flow_minor"] == cash_flow["net_change_minor"] and cash_flow["checks"]["reconciles"]
    assert dash["chain"]["ok"] is True


def test_two_negatives_do_not_make_a_healthy_ratio():
    r = ratio("current_ratio", "Current ratio", "x", -2_975_000, -4_630_000, "current assets ÷ current liabilities")
    assert r["value"] is None and r["reason"] == "denominator_is_negative"
