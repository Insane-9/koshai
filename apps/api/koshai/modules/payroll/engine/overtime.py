"""Overtime at the statutory multiple of the ordinary rate of wages."""

from __future__ import annotations

from fractions import Fraction

from koshai.core.statutory import RuleMissing
from koshai.modules.payroll.engine.base import RuleView, Trace, round_by


def compute_overtime(*, hours: Fraction, gross_rate_minor: int, wage_rate_minor: int, rule: RuleView,
                     trace: Trace | None = None) -> int:
    t = trace if trace is not None else Trace()
    basis = rule.req("wage_basis")
    if basis == "gross_rate":
        monthly = gross_rate_minor
    elif basis == "wage_rate":
        monthly = wage_rate_minor
    else:
        raise RuleMissing(f"Statutory rule '{rule.code}' uses an unknown wage basis '{basis}'.",
                          details={"code": rule.code, "parameter": "wage_basis"})
    divisor = rule.int("monthly_divisor_days") * rule.int("hours_per_day")
    amount = Fraction(monthly) / divisor * hours * rule.int("multiplier_bps") / 10_000
    return t.add("earning.OVERTIME", round_by(amount, rule, "rounding.amount"),
                 "monthly rate / (divisor days × hours per day) × hours × multiplier",
                 {"monthly_rate_minor": monthly, "hours": hours, "monthly_divisor_days": rule.int("monthly_divisor_days"),
                  "hours_per_day": rule.int("hours_per_day"), "multiplier_bps": rule.int("multiplier_bps")}, rule)
