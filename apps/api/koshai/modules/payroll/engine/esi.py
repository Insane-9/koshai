"""Employees' State Insurance: coverage by wage threshold and contribution period."""

from __future__ import annotations

from datetime import date
from fractions import Fraction
from typing import Any

from koshai.core.statutory import RuleMissing
from koshai.modules.payroll.engine.base import RuleView, Trace, bps, round_by
from koshai.modules.payroll.engine.proration import month_bounds

ZERO = {"applicable": False, "covered": False, "wages_minor": 0, "employee_minor": 0, "employer_minor": 0,
        "reason": "not_applicable"}


def contribution_period(rule: RuleView, on: date) -> tuple[date, date]:
    """The contribution period (as defined by the rule) that contains ``on``."""
    for period in rule.req("contribution_periods"):
        start_month, end_month = int(period["start_month"]), int(period["end_month"])
        if start_month <= end_month:
            if start_month <= on.month <= end_month:
                return date(on.year, start_month, 1), month_bounds(date(on.year, end_month, 1))[1]
        elif on.month >= start_month:
            return date(on.year, start_month, 1), month_bounds(date(on.year + 1, end_month, 1))[1]
        elif on.month <= end_month:
            return date(on.year - 1, start_month, 1), month_bounds(date(on.year, end_month, 1))[1]
    raise RuleMissing(f"Statutory rule '{rule.code}' defines no contribution period covering month {on.month}.",
                      details={"code": rule.code, "parameter": "contribution_periods"})


def basis_amounts(rule: RuleView, *, gross_minor: int, statutory_wages_minor: int) -> int:
    basis = rule.req("wage_basis")
    if basis == "gross_earnings":
        return gross_minor
    if basis == "statutory_wages":
        return statutory_wages_minor
    raise RuleMissing(f"Statutory rule '{rule.code}' uses an unknown wage basis '{basis}'.",
                      details={"code": rule.code, "parameter": "wage_basis"})


def compute_esi(*, wages_minor: int, monthly_rate_minor: int, prior_covered: bool, paid_days: Fraction,
                rule: RuleView, trace: Trace | None = None, prefix: str = "esi") -> dict[str, Any]:
    """``wages_minor`` is what was earned this month on the rule's basis; ``monthly_rate_minor``
    is the full-month rate on the same basis, which decides coverage against the threshold.
    An employee already covered in the running contribution period stays covered to its end."""
    t = trace if trace is not None else Trace()
    threshold = rule.int("wage_threshold_minor")
    carried = prior_covered and rule.flag("continue_until_contribution_period_end")
    covered = carried or monthly_rate_minor <= threshold
    reason = ("covered_until_contribution_period_end" if carried and monthly_rate_minor > threshold
              else "within_threshold" if covered else "above_threshold")
    t.add(f"{prefix}.covered", int(covered), "monthly wage rate ≤ threshold, or already covered this contribution period",
          {"monthly_rate_minor": monthly_rate_minor, "wage_threshold_minor": threshold, "prior_covered": prior_covered,
           "reason": reason}, rule)
    if not covered or wages_minor <= 0:
        return {"applicable": True, "covered": covered, "wages_minor": wages_minor if covered else 0,
                "employee_minor": 0, "employer_minor": 0, "reason": reason}
    employee = round_by(bps(wages_minor, rule.int("employee_rate_bps")), rule, "rounding.contribution")
    exempt_daily = rule.opt("employee_exempt_daily_wage_minor")
    daily = Fraction(wages_minor) / paid_days if paid_days > 0 else None
    exempt = exempt_daily is not None and daily is not None and daily <= exempt_daily
    if exempt:
        employee = 0
    t.add(f"{prefix}.employee", employee,
          "nil: average daily wage within the exemption" if exempt else "ESI wages × employee rate",
          {"wages_minor": wages_minor, "rate_bps": rule.int("employee_rate_bps"), "average_daily_wage_minor": daily,
           "employee_exempt_daily_wage_minor": exempt_daily}, rule)
    employer = t.add(f"{prefix}.employer",
                     round_by(bps(wages_minor, rule.int("employer_rate_bps")), rule, "rounding.contribution"),
                     "ESI wages × employer rate", {"wages_minor": wages_minor, "rate_bps": rule.int("employer_rate_bps")},
                     rule)
    return {"applicable": True, "covered": True, "wages_minor": wages_minor, "employee_minor": employee,
            "employer_minor": employer, "reason": reason}
