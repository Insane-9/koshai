"""Gratuity: service measurement, eligibility by employment type and exit reason, amount, accrual."""

from __future__ import annotations

from datetime import date, timedelta
from fractions import Fraction
from typing import Any

from koshai.modules.payroll.engine.base import ComputationBlocked, RuleView, Trace, round_by
from koshai.modules.payroll.engine.proration import add_months


def service(joining_date: date, last_day: date) -> dict[str, int]:
    """Service from the joining date to the last working day, both inclusive."""
    end = last_day + timedelta(days=1)
    if end <= joining_date:
        return {"completed_years": 0, "completed_months": 0, "days_in_final_year": 0, "total_days": 0}
    months = 0
    while add_months(joining_date, months + 1) <= end:
        months += 1
    years = months // 12
    return {"completed_years": years, "completed_months": months,
            "days_in_final_year": (end - add_months(joining_date, years * 12)).days,
            "total_days": (end - joining_date).days}


def _rounded_years(joining_date: date, last_day: date, rule: RuleView) -> int:
    """Completed years, plus one when the final part-year exceeds the rule's month threshold."""
    span = service(joining_date, last_day)
    threshold = rule.int("formula.part_year_round_up_after_months")
    beyond = add_months(joining_date, span["completed_years"] * 12 + threshold) < last_day + timedelta(days=1)
    return span["completed_years"] + (1 if beyond else 0)


def eligibility(*, employment_type: str, exit_reason: str, joining_date: date, last_day: date,
                rule: RuleView) -> dict[str, Any]:
    """Whether gratuity is payable, on what basis, and the service (in years) the amount is paid for."""
    span = service(joining_date, last_day)
    out: dict[str, Any] = {"eligible": False, "basis": None, "service": span, "years_for_amount": Fraction(0),
                           "employment_type": employment_type, "exit_reason": exit_reason}
    if employment_type not in rule.req("covered_employment_types"):
        return {**out, "basis": "employment_type_not_covered"}
    if exit_reason not in rule.req("qualifying_exit_reasons"):
        return {**out, "basis": "exit_reason_not_qualifying"}
    if exit_reason in rule.req("service_waiver_exit_reasons"):
        return {**out, "eligible": True, "basis": "service_requirement_waived",
                "years_for_amount": Fraction(_rounded_years(joining_date, last_day, rule))}
    spec = rule.req(f"eligibility.{employment_type}")
    special = spec.get("qualifying_exit_reasons")
    if special is not None:
        if exit_reason in special:
            needed = int(spec["min_completed_months"])
            if span["completed_months"] < needed:
                return {**out, "basis": "insufficient_service", "required_months": needed}
            if spec.get("pro_rata"):
                years = Fraction(span["completed_months"], 12) if spec.get("pro_rata_unit") == "month" \
                    else Fraction(span["total_days"], 365)
                return {**out, "eligible": True, "basis": "fixed_term_pro_rata", "years_for_amount": years,
                        "required_months": needed}
            return {**out, "eligible": True, "basis": "fixed_term",
                    "years_for_amount": Fraction(_rounded_years(joining_date, last_day, rule))}
        spec = rule.req(f"eligibility.{spec['otherwise']}")
    required = int(spec["min_completed_years"])
    final_days = spec.get("final_year_min_days")
    out["required_years"] = required
    if span["completed_years"] >= required:
        basis = "continuous_service"
    elif final_days is not None and span["completed_years"] == required - 1 and span["days_in_final_year"] >= int(final_days):
        basis = "final_year_rounding"
    else:
        return {**out, "basis": "insufficient_service", "final_year_min_days": final_days}
    return {**out, "eligible": True, "basis": basis, "final_year_min_days": final_days,
            "years_for_amount": Fraction(_rounded_years(joining_date, last_day, rule))}


def compute_gratuity(*, monthly_wages_minor: int, employment_type: str, exit_reason: str, joining_date: date,
                     last_day: date, rule: RuleView, forfeited: bool = False,
                     trace: Trace | None = None) -> dict[str, Any]:
    """Gratuity payable on exit: ``wages × days per year / divisor × years``, up to the ceiling."""
    t = trace if trace is not None else Trace()
    result = eligibility(employment_type=employment_type, exit_reason=exit_reason, joining_date=joining_date,
                         last_day=last_day, rule=rule)
    years: Fraction = result["years_for_amount"]
    days, divisor = rule.int("formula.days_wages_per_year"), rule.int("formula.month_divisor_days")
    ceiling = rule.int("ceiling_minor")
    computed = round_by(Fraction(monthly_wages_minor) * days / divisor * years, rule, "rounding.amount") \
        if result["eligible"] else 0
    amount = min(computed, ceiling)
    if forfeited:
        if exit_reason not in rule.req("forfeiture_exit_reasons"):
            raise ComputationBlocked(f"Gratuity cannot be forfeited on exit by {exit_reason}.")
        amount = 0
    t.add("gratuity.amount", amount,
          "min(last drawn wages × days per year / divisor days × years of service, ceiling)"
          if result["eligible"] else f"not payable: {result['basis']}",
          {"monthly_wages_minor": monthly_wages_minor, "days_wages_per_year": days, "month_divisor_days": divisor,
           "years_for_amount": years, "ceiling_minor": ceiling, "basis": result["basis"], "service": result["service"],
           "forfeited": forfeited}, rule)
    return {**result, "years_for_amount": str(years), "computed_minor": computed, "amount_minor": amount,
            "capped_at_ceiling": computed > ceiling, "ceiling_minor": ceiling, "forfeited": forfeited,
            "monthly_wages_minor": monthly_wages_minor}


def monthly_accrual(statutory_wages_minor: int, rule: RuleView, trace: Trace | None = None,
                    figure: str = "gratuity.accrual") -> int:
    """Monthly provision: one twelfth of a year's gratuity on the month's statutory wages."""
    t = trace if trace is not None else Trace()
    days, divisor = rule.int("formula.days_wages_per_year"), rule.int("formula.month_divisor_days")
    months = rule.int("formula.accrual_months_per_year")
    amount = round_by(Fraction(statutory_wages_minor) * days / divisor / months, rule, "rounding.accrual")
    return t.add(figure, amount, "statutory wages × days per year / divisor days / months per year",
                 {"statutory_wages_minor": statutory_wages_minor, "days_wages_per_year": days,
                  "month_divisor_days": divisor, "accrual_months_per_year": months}, rule)


def tracker(*, employment_type: str, joining_date: date, as_of: date, contract_end_date: date | None,
            rule: RuleView) -> dict[str, Any]:
    """Where an employee stands against the service thresholds, and when they are crossed."""
    span = service(joining_date, as_of)
    out: dict[str, Any] = {"employment_type": employment_type, "as_of": as_of.isoformat(), "service": span,
                           "covered": employment_type in rule.req("covered_employment_types"), "milestones": [],
                           "rule": rule.citation(), "unverified_rules": not rule.verified}
    if not out["covered"]:
        return out
    spec = rule.req(f"eligibility.{employment_type}")
    if spec.get("qualifying_exit_reasons") is not None:
        on = add_months(joining_date, int(spec["min_completed_months"])) - timedelta(days=1)
        out["milestones"].append({"basis": "fixed_term_pro_rata", "exit_reasons": spec["qualifying_exit_reasons"],
                                  "eligible_from": on.isoformat(), "reached": as_of >= on,
                                  "contract_end_date": contract_end_date.isoformat() if contract_end_date else None})
        spec = rule.req(f"eligibility.{spec['otherwise']}")
    required = int(spec["min_completed_years"])
    full = add_months(joining_date, required * 12) - timedelta(days=1)
    final_days = spec.get("final_year_min_days")
    if final_days is not None:
        early = add_months(joining_date, (required - 1) * 12) + timedelta(days=int(final_days) - 1)
        out["milestones"].append({"basis": "final_year_rounding", "eligible_from": early.isoformat(),
                                  "reached": as_of >= early})
    out["milestones"].append({"basis": "continuous_service", "eligible_from": full.isoformat(), "reached": as_of >= full})
    out["service_waiver_exit_reasons"] = rule.req("service_waiver_exit_reasons")
    return out
