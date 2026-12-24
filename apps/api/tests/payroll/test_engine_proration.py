"""Proration by calendar days — 28, 29, 30 and 31-day months, joiners, leavers, loss of pay."""

from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction

import pytest

from koshai.modules.payroll.engine import ComputationBlocked, EmployeeFacts, PayslipInput, compute_payslip
from koshai.modules.payroll.engine.proration import attendance, month_bounds, prorate, structure_earnings
from tests.payroll.support import ruleset, segment

RULES_ON = date(2026, 12, 31)
MONTHS = {28: date(2027, 2, 1), 29: date(2028, 2, 1), 30: date(2026, 11, 1), 31: date(2026, 12, 1)}
SALARY = {"basic": 33_333, "hra": 16_667, "special": 12_345}   # awkward on purpose: every division leaves a remainder


def expected(monthly_rupees: int, days: Decimal, days_in_month: int) -> int:
    return int((Decimal(monthly_rupees * 100) * days / days_in_month).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def slip(start: date, *, joining: date, exit_date: date | None = None, lop: str = "0"):
    first, last = month_bounds(start)
    return compute_payslip(PayslipInput(
        kind="regular", period_start=first, period_end=last,
        employee=EmployeeFacts("permanent", joining, exit_date=exit_date,
                               exit_reason="resignation" if exit_date else None, work_state="KA"),
        segments=(segment(date(2020, 1, 1), **SALARY),), lop_days=Fraction(lop)), ruleset(RULES_ON))


@pytest.mark.parametrize("days_in_month", [28, 29, 30, 31])
def test_month_lengths_are_the_calendar_not_a_notional_thirty(days_in_month):
    first, last = month_bounds(MONTHS[days_in_month])
    assert last.day == days_in_month
    full = slip(first, joining=date(2020, 1, 1))
    assert full["attendance"]["days_in_month"] == days_in_month
    assert [e["amount_minor"] for e in full["earnings"]] == [v * 100 for v in SALARY.values()]


@pytest.mark.parametrize("days_in_month", [28, 29, 30, 31])
@pytest.mark.parametrize("join_day", [2, 15, 28])
def test_mid_month_joiner_is_paid_from_the_joining_day_to_the_paisa(days_in_month, join_day):
    first = MONTHS[days_in_month]
    result = slip(first, joining=first.replace(day=join_day))
    paid = Decimal(days_in_month - join_day + 1)
    assert result["attendance"]["active_days"] == paid
    for line, rupees in zip(result["earnings"], SALARY.values(), strict=True):
        assert line["amount_minor"] == expected(rupees, paid, days_in_month), (line["code"], days_in_month, join_day)
    assert result["totals"]["gross_minor"] == sum(expected(r, paid, days_in_month) for r in SALARY.values())


@pytest.mark.parametrize("days_in_month", [28, 29, 30, 31])
@pytest.mark.parametrize("last_day", [1, 14, 27])
def test_mid_month_leaver_is_paid_up_to_the_last_working_day_to_the_paisa(days_in_month, last_day):
    first, _ = month_bounds(MONTHS[days_in_month])
    result = slip(first, joining=date(2020, 1, 1), exit_date=first.replace(day=last_day))
    for line, rupees in zip(result["earnings"], SALARY.values(), strict=True):
        assert line["amount_minor"] == expected(rupees, Decimal(last_day), days_in_month)


def test_same_structure_pays_differently_per_day_in_february_and_march():
    feb = slip(date(2027, 2, 1), joining=date(2027, 2, 15))["earnings"][0]["amount_minor"]      # 14 of 28 days
    leap = slip(date(2028, 2, 1), joining=date(2028, 2, 15))["earnings"][0]["amount_minor"]     # 15 of 29 days
    dec = slip(date(2026, 12, 1), joining=date(2026, 12, 15))["earnings"][0]["amount_minor"]    # 17 of 31 days
    assert feb == 33_333 * 100 // 2 == 1_666_650
    assert leap == expected(33_333, Decimal(15), 29) == 1_724_121
    assert dec == expected(33_333, Decimal(17), 31) == 1_827_939


def test_joiner_and_leaver_in_the_same_month_with_half_day_loss_of_pay():
    result = slip(date(2026, 11, 1), joining=date(2026, 11, 10), exit_date=date(2026, 11, 24), lop="1.5")
    assert result["attendance"]["active_days"] == 15 and result["attendance"]["paid_days"] == "13.5"
    for line, rupees in zip(result["earnings"], SALARY.values(), strict=True):
        assert line["amount_minor"] == expected(rupees, Decimal("13.5"), 30)


def test_loss_of_pay_cannot_exceed_days_on_the_rolls():
    with pytest.raises(ComputationBlocked):
        slip(date(2026, 11, 1), joining=date(2026, 11, 21), lop="11")
    zero = slip(date(2026, 11, 1), joining=date(2026, 11, 21), lop="10")
    assert zero["totals"]["gross_minor"] == 0 and zero["totals"]["net_minor"] == 0


def test_not_on_the_rolls_means_no_pay_and_non_prorated_components_are_paid_whole():
    gone = attendance(date(2026, 11, 1), date(2026, 11, 30), date(2020, 1, 1), date(2026, 10, 31))
    assert gone.active_days == 0 and gone.paid_days == 0
    att = attendance(date(2026, 11, 1), date(2026, 11, 30), date(2026, 11, 16), None)
    rows = structure_earnings((segment(date(2020, 1, 1), basic=30_000, fixed=1_500),), att)
    assert [(r["component"].code, r["amount_minor"]) for r in rows] == [("BASIC", 15_000_00), ("FIXED", 1_500_00)]


def test_mid_month_revision_pays_each_segment_at_its_own_rate():
    att = attendance(date(2026, 12, 1), date(2026, 12, 31), date(2020, 1, 1), None, Fraction(2))
    rows = structure_earnings((segment(date(2020, 1, 1), basic=31_000), segment(date(2026, 12, 11), basic=62_000)), att)
    # 10 days at the old rate, 21 at the new one, 2 days of loss of pay valued at the rate in force at month end.
    assert rows[0]["amount_minor"] == 10 * 1_000_00 + 21 * 2_000_00 - 2 * 2_000_00
    assert rows[0]["rate_minor"] == 62_000_00


def test_prorate_rounds_half_up_to_the_paisa():
    assert prorate(100, 1, 3) == 33 and prorate(200, 1, 3) == 67 and prorate(1, 1, 2) == 1
    assert prorate(10_000_00, Fraction(1, 2), 31) == expected(10_000, Decimal("0.5"), 31)
