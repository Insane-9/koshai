"""Gratuity eligibility and amount: the five-year rule and its rounding boundary, fixed-term pro rata
under the Code on Social Security, the death/disablement waiver, forfeiture and the ceiling."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction

import pytest

from koshai.modules.payroll.engine import ComputationBlocked, EmployeeFacts, PayslipInput, TaxContext
from koshai.modules.payroll.engine.fnf import FnfInput, compute_fnf
from koshai.modules.payroll.engine.gratuity import (
    compute_gratuity,
    monthly_accrual,
    service,
    tracker,
)
from koshai.modules.payroll.engine.proration import add_months, month_bounds
from tests.payroll.support import BASIC, Component, param, rounded, ruleset, segment

AFTER = date(2026, 12, 31)                     # Code on Social Security in force
RULE = ruleset(AFTER).get("gratuity")
LEGACY = ruleset(date(2025, 6, 30)).get("gratuity")
JOINED = date(2021, 7, 1)
WAGES = 60_000_00


def exit_after(years: int, days: int) -> date:
    """Last working day that completes ``years`` years and ``days`` further days of service."""
    return add_months(JOINED, 12 * years) + timedelta(days=days - 1)


def amount(years: Fraction, rule=RULE) -> int:
    f = rule.params["formula"]
    raw = Decimal(WAGES) * f["days_wages_per_year"] / f["month_divisor_days"] * Decimal(years.numerator) / Decimal(years.denominator)
    return min(rounded(raw, rule.params["rounding"]["amount"]), rule.params["ceiling_minor"])


def gratuity(employment_type: str, reason: str, last_day: date, joined: date = JOINED, rule=RULE, **kw):
    return compute_gratuity(monthly_wages_minor=WAGES, employment_type=employment_type, exit_reason=reason,
                            joining_date=joined, last_day=last_day, rule=rule, **kw)


def test_service_is_measured_inclusive_of_the_last_working_day():
    assert service(JOINED, exit_after(5, 0))["completed_years"] == 5        # 30 June 2026 completes five years
    assert service(JOINED, exit_after(5, 0) - timedelta(days=1))["completed_years"] == 4
    # A leap-day joiner's anniversary is clamped to 28 February: 365 days of service complete the year.
    assert service(date(2024, 2, 29), date(2025, 2, 26))["completed_years"] == 0
    assert service(date(2024, 2, 29), date(2025, 2, 27)) == {"completed_years": 1, "completed_months": 12,
                                                             "days_in_final_year": 0, "total_days": 365}


@pytest.mark.parametrize("reason", ["resignation", "termination", "retirement"])
def test_exact_five_year_threshold_for_permanent_staff(reason):
    required = param("gratuity", AFTER, "eligibility.permanent.min_completed_years")
    final_days = param("gratuity", AFTER, "eligibility.permanent.final_year_min_days")
    on_the_day = gratuity("permanent", reason, exit_after(required, 0))
    assert on_the_day["eligible"] and on_the_day["basis"] == "continuous_service"
    assert on_the_day["amount_minor"] == amount(Fraction(required))

    # The rounding rule (a parameter): one year short, but the final year has the required days.
    boundary = gratuity("permanent", reason, exit_after(required - 1, final_days))
    assert boundary["eligible"] and boundary["basis"] == "final_year_rounding"
    assert boundary["service"] == {**boundary["service"], "completed_years": required - 1, "days_in_final_year": final_days}
    assert boundary["amount_minor"] == amount(Fraction(required))          # 240 days is beyond six months → a full year

    one_day_short = gratuity("permanent", reason, exit_after(required - 1, final_days - 1))
    assert not one_day_short["eligible"] and one_day_short["basis"] == "insufficient_service"
    assert one_day_short["amount_minor"] == 0


def test_disablement_and_death_waive_the_service_requirement():
    required = param("gratuity", AFTER, "eligibility.permanent.min_completed_years")
    final_days = param("gratuity", AFTER, "eligibility.permanent.final_year_min_days")
    short = exit_after(required - 1, final_days - 1)
    for reason in param("gratuity", AFTER, "service_waiver_exit_reasons"):
        out = gratuity("permanent", reason, short)
        assert out["eligible"] and out["basis"] == "service_requirement_waived"
        assert out["amount_minor"] == amount(Fraction(required))       # 4 years + 239 days: still beyond six months
    # Disablement after two years and exactly six months: the part-year does not exceed six months.
    assert gratuity("permanent", "disablement", exit_after(2, 0) + timedelta(days=184))["years_for_amount"] == "2"
    assert gratuity("permanent", "disablement", add_months(JOINED, 30))["years_for_amount"] == "3"
    assert gratuity("permanent", "resignation", exit_after(2, 200))["amount_minor"] == 0


def test_if_the_rule_drops_the_rounding_convention_only_five_full_years_qualify():
    strict = replace(RULE, params={**RULE.params, "eligibility": {
        **RULE.params["eligibility"], "permanent": {**RULE.params["eligibility"]["permanent"], "final_year_min_days": None}}})
    assert not gratuity("permanent", "resignation", exit_after(4, 300), rule=strict)["eligible"]
    assert gratuity("permanent", "resignation", exit_after(5, 0), rule=strict)["eligible"]


def test_fourteen_month_fixed_term_contract_end_qualifies_pro_rata_but_a_permanent_employee_does_not():
    joined, last_day = date(2025, 11, 1), date(2026, 12, 31)            # 14 months, after 21 November 2025
    months = param("gratuity", last_day, "eligibility.fixed_term.min_completed_months")
    fixed = gratuity("fixed_term", "contract_end", last_day, joined)
    assert fixed["eligible"] and fixed["basis"] == "fixed_term_pro_rata" and fixed["service"]["completed_months"] == 14 >= months
    assert fixed["amount_minor"] == amount(Fraction(14, 12)) > 0

    permanent = gratuity("permanent", "resignation", last_day, joined)
    assert not permanent["eligible"] and permanent["amount_minor"] == 0
    for reason in ("death", "disablement"):
        waived = gratuity("permanent", reason, last_day, joined)
        assert waived["eligible"] and waived["amount_minor"] == amount(Fraction(1))

    # A fixed-term employee who resigns early, or whose contract is shorter than the minimum, gets nothing.
    assert not gratuity("fixed_term", "resignation", last_day, joined)["eligible"]
    assert not gratuity("fixed_term", "contract_end", add_months(joined, 11) - timedelta(days=1), joined)["eligible"]
    # Contractors and interns are outside the rule's coverage.
    assert gratuity("contract", "contract_end", last_day, joined)["basis"] == "employment_type_not_covered"


def test_before_the_labour_codes_a_fixed_term_employee_needed_five_years_too():
    joined, last_day = date(2024, 4, 1), date(2025, 5, 31)              # 14 months, before 21 November 2025
    assert not gratuity("fixed_term", "contract_end", last_day, joined, rule=LEGACY)["eligible"]
    assert LEGACY.regime == "LEGACY_LABOUR" and RULE.regime == "LABOUR_CODES"


def test_ceiling_and_forfeiture():
    ceiling = RULE.params["ceiling_minor"]
    big = compute_gratuity(monthly_wages_minor=10_00_000_00, employment_type="permanent", exit_reason="retirement",
                           joining_date=date(1996, 1, 1), last_day=date(2026, 12, 31), rule=RULE)
    assert big["computed_minor"] > ceiling and big["amount_minor"] == ceiling and big["capped_at_ceiling"]
    forfeited = gratuity("permanent", "termination", exit_after(6, 0), forfeited=True)
    assert forfeited["eligible"] and forfeited["amount_minor"] == 0 and forfeited["forfeited"]
    with pytest.raises(ComputationBlocked):
        gratuity("permanent", "resignation", exit_after(6, 0), forfeited=True)


def test_monthly_accrual_and_eligibility_tracker():
    f = RULE.params["formula"]
    expected = rounded(Decimal(WAGES) * f["days_wages_per_year"] / f["month_divisor_days"] / f["accrual_months_per_year"],
                       RULE.params["rounding"]["accrual"])
    assert monthly_accrual(WAGES, RULE) == expected
    t = tracker(employment_type="permanent", joining_date=JOINED, as_of=date(2026, 1, 31), contract_end_date=None, rule=RULE)
    by_basis = {m["basis"]: m for m in t["milestones"]}
    assert by_basis["continuous_service"]["eligible_from"] == exit_after(5, 0).isoformat()
    assert by_basis["final_year_rounding"]["eligible_from"] == exit_after(4, RULE.params["eligibility"]["permanent"]["final_year_min_days"]).isoformat()
    assert not by_basis["continuous_service"]["reached"] and t["unverified_rules"] is True
    fixed = tracker(employment_type="fixed_term", joining_date=date(2025, 11, 1), as_of=date(2026, 11, 1),
                    contract_end_date=date(2026, 12, 31), rule=RULE)
    assert fixed["milestones"][0] == {**fixed["milestones"][0], "basis": "fixed_term_pro_rata", "eligible_from": "2026-10-31", "reached": True}


# --- the settlement calculator (pure) -------------------------------------------------------------------------------

TERMINAL = {
    "LEAVE_ENCASHMENT": Component("LEAVE_ENCASHMENT", "Leave encashment", prorated=False, recurring=False, counts_in_remuneration=False),
    "NOTICE_PAY": Component("NOTICE_PAY", "Notice pay", prorated=False, recurring=False, counts_in_remuneration=False),
    "GRATUITY": Component("GRATUITY", "Gratuity", prorated=False, recurring=False, counts_in_remuneration=False),
    "NOTICE_RECOVERY": Component("NOTICE_RECOVERY", "Notice period recovery", kind="deduction", taxable=False,
                                 prorated=False, recurring=False, counts_in_remuneration=False, cap_priority=50),
}


def settlement(last_day: date, reason: str, *, joined: date = JOINED, employment_type: str = "permanent",
               basic: int = 60_000, hra: int = 40_000, **kw):
    rules = ruleset(last_day)
    employee = EmployeeFacts(employment_type, joined, exit_date=last_day, exit_reason=reason, work_state="KA",
                             contract_end_date=last_day if employment_type == "fixed_term" else None)
    slip = PayslipInput(kind="fnf", period_start=month_bounds(last_day)[0], period_end=last_day, employee=employee,
                        segments=(segment(joined, basic=basic, hra=hra),), tax=TaxContext(option="new"),
                        gratuity_accrual=False)
    return compute_fnf(FnfInput(payslip=slip, components=TERMINAL, leave_divisor_days=30, notice_divisor_days=30,
                                notice_basis="gross", **kw), rules), rules


def test_settlement_combines_earned_pay_leave_gratuity_and_notice_pay():
    last_day = date(2026, 12, 20)
    result, rules = settlement(last_day, "resignation", leave_encashment_days=Fraction(12), notice_pay_days=Fraction(15))
    by_code = {e["code"]: e for e in result["earnings"]}
    assert by_code["BASIC"]["amount_minor"] == rounded(Decimal(60_000_00) * 20 / 31, {"mode": "half_up", "unit_minor": 1})
    assert by_code["LEAVE_ENCASHMENT"]["amount_minor"] == 60_000_00 * 12 // 30       # wage components only
    assert by_code["NOTICE_PAY"]["amount_minor"] == 100_000_00 * 15 // 30            # gross basis
    wages = 60_000_00                                                                # allowances are within the cap
    f = rules.get("gratuity").params["formula"]
    expected = rounded(Decimal(wages) * f["days_wages_per_year"] / f["month_divisor_days"] * 5, rules.get("gratuity").params["rounding"]["amount"])
    assert result["gratuity"]["eligible"] and by_code["GRATUITY"]["amount_minor"] == expected
    # Gratuity within the exempt limit is not taxed; leave encashment and notice pay are.
    assert by_code["GRATUITY"]["exempt_minor"] == min(expected, rules.get("exempt_gratuity").params["exempt_limit_minor"])
    assert result["totals"]["taxable_minor"] == result["totals"]["gross_minor"] - by_code["GRATUITY"]["exempt_minor"]
    # Terminal payments are not wages: PF is on earned wages only, and the final instalment settles the year's tax.
    assert result["totals"]["statutory_wages_minor"] == by_code["BASIC"]["amount_minor"]
    assert result["statutory"]["tds"]["instalments"] == 1
    assert result["columns"]["tds_minor"] == result["statutory"]["tds"]["annual_tax_minor"]
    assert result["columns"]["gratuity_accrual_minor"] == 0
    assert result["minimum_wage_check"]["ok"] is True and result["totals"]["net_minor"] >= 0
    assert {"gratuity.rules", "tds.salary.exemption", "minimum_wage.reference"} <= {c["code"] for c in result["citations"]}


def test_notice_recovery_larger_than_earnings_is_capped_and_reported_as_recoverable():
    result, _ = settlement(date(2026, 12, 3), "resignation", joined=date(2026, 6, 1), notice_recovery_days=Fraction(60))
    recovery = next(d for d in result["deductions"] if d["code"] == "NOTICE_RECOVERY")
    assert recovery["requested_minor"] == 2 * 100_000_00 and recovery["shortfall_minor"] > 0
    assert result["totals"]["net_minor"] == 0
    assert result["recoverable_from_employee_minor"] == recovery["shortfall_minor"]
    assert result["gratuity"]["eligible"] is False


def test_minimum_wage_reference_check_comes_from_the_rule():
    rule = ruleset(AFTER).get("minimum_wage").params
    floor = rule["daily_rate_minor"] * rule["monthly_divisor_days"]
    low, _ = settlement(date(2026, 12, 31), "resignation", joined=date(2026, 1, 1), basic=floor // 100 - 100, hra=0)
    ok, _ = settlement(date(2026, 12, 31), "resignation", joined=date(2026, 1, 1), basic=floor // 100, hra=0)
    assert low["minimum_wage_check"] == {**low["minimum_wage_check"], "ok": False, "reference_monthly_minor": floor,
                                         "shortfall_minor": 100_00}
    assert ok["minimum_wage_check"]["ok"] is True
    assert BASIC.is_wage
