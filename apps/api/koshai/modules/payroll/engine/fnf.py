"""Full-and-final settlement: pay earned to the last working day, leave encashment, gratuity,
notice pay or recovery, provider adjustments, statutory deductions and the final tax instalment."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from fractions import Fraction
from typing import Any

from koshai.core.statutory import RuleMissing
from koshai.modules.payroll.engine.base import Component, ComputationBlocked, RuleSet, Trace, to_paisa
from koshai.modules.payroll.engine.gratuity import compute_gratuity
from koshai.modules.payroll.engine.payslip import OneTime, PayslipInput, compute_payslip
from koshai.modules.payroll.engine.proration import current_segment
from koshai.modules.payroll.engine.wages import wage_base


@dataclass(frozen=True, slots=True)
class FnfInput:
    payslip: PayslipInput                 # kind 'fnf'; employee.exit_date / exit_reason set
    components: Mapping[str, Component]   # LEAVE_ENCASHMENT, NOTICE_PAY, NOTICE_RECOVERY, GRATUITY
    leave_divisor_days: int               # workspace convention (payroll settings), not statute
    notice_divisor_days: int
    notice_basis: str                     # 'gross' | 'wage'
    leave_encashment_days: Fraction = Fraction(0)
    leave_exempt_minor: int = 0           # exempt part accepted by the employer (capped by the rule)
    notice_pay_days: Fraction = Fraction(0)       # employer pays in lieu of notice
    notice_recovery_days: Fraction = Fraction(0)  # employee did not serve notice
    gratuity_forfeited: bool = False
    gratuity_covered: bool = True


def minimum_wage_check(gross_rate_minor: int, rules: RuleSet, trace: Trace) -> dict[str, Any]:
    rule = rules.get("minimum_wage")
    if rule.req("basis") != "gross_rate":
        raise RuleMissing(f"Statutory rule '{rule.code}' uses an unsupported basis.", details={"code": rule.code})
    floor = rule.int("daily_rate_minor") * rule.int("monthly_divisor_days")
    ok = gross_rate_minor >= floor
    trace.add("minimum_wage.check", int(ok), "monthly gross rate ≥ daily reference wage × divisor days",
              {"monthly_gross_rate_minor": gross_rate_minor, "reference_monthly_minor": floor,
               "daily_rate_minor": rule.int("daily_rate_minor"), "monthly_divisor_days": rule.int("monthly_divisor_days")},
              rule)
    return {"ok": ok, "monthly_gross_rate_minor": gross_rate_minor, "reference_monthly_minor": floor,
            "shortfall_minor": max(0, floor - gross_rate_minor), "binding": bool(rule.opt("binding")),
            "rule": rule.citation()}


def compute_fnf(inp: FnfInput, rules: RuleSet) -> dict[str, Any]:
    base_in = inp.payslip
    emp = base_in.employee
    if base_in.kind != "fnf" or emp.exit_date is None or emp.exit_reason is None:
        raise ComputationBlocked("A settlement needs the last working day and the exit reason.")
    trace = Trace()
    segment = current_segment(base_in.segments, emp.exit_date)
    lines = [x for x in (segment.lines if segment else ()) if x.component.kind == "earning" and x.component.recurring]
    gross_rate = sum(x.monthly_minor for x in lines)
    rate_base = wage_base([(x.monthly_minor, x.component.is_wage, x.component.counts_in_remuneration) for x in lines],
                          rules.get("wages"), trace, figure="wages.last_drawn")
    wage_rate = rate_base["wage_components_minor"]
    extra: list[OneTime] = []

    if inp.leave_encashment_days > 0:
        amount = to_paisa(Fraction(wage_rate) * inp.leave_encashment_days / inp.leave_divisor_days)
        limit = rules.get("exempt_leave").int("exempt_limit_minor") if inp.leave_exempt_minor else 0
        exempt = min(inp.leave_exempt_minor, amount, limit)
        trace.add("fnf.leave_encashment", amount, "wage components rate × leave days / divisor days",
                  {"wage_rate_minor": wage_rate, "days": inp.leave_encashment_days,
                   "divisor_days": inp.leave_divisor_days, "exempt_minor": exempt},
                  rules.get("exempt_leave") if inp.leave_exempt_minor else None)
        extra.append(OneTime(inp.components["LEAVE_ENCASHMENT"], amount, exempt_minor=exempt))

    notice_rate = gross_rate if inp.notice_basis == "gross" else wage_rate
    for days, code, figure in ((inp.notice_pay_days, "NOTICE_PAY", "fnf.notice_pay"),
                               (inp.notice_recovery_days, "NOTICE_RECOVERY", "fnf.notice_recovery")):
        if days > 0:
            amount = to_paisa(Fraction(notice_rate) * days / inp.notice_divisor_days)
            trace.add(figure, amount, "monthly rate × notice days / divisor days",
                      {"monthly_rate_minor": notice_rate, "basis": inp.notice_basis, "days": days,
                       "divisor_days": inp.notice_divisor_days})
            extra.append(OneTime(inp.components[code], amount))

    if inp.gratuity_covered:
        gratuity = compute_gratuity(monthly_wages_minor=rate_base["statutory_wages_minor"],
                                    employment_type=emp.employment_type, exit_reason=emp.exit_reason,
                                    joining_date=emp.joining_date, last_day=emp.exit_date, rule=rules.get("gratuity"),
                                    forfeited=inp.gratuity_forfeited, trace=trace)
    else:
        gratuity = {"eligible": False, "basis": "not_covered_by_policy", "amount_minor": 0, "computed_minor": 0}
    if gratuity["amount_minor"] > 0:
        exempt_rule = rules.get("exempt_gratuity")
        exempt = min(gratuity["amount_minor"], exempt_rule.int("exempt_limit_minor"))
        trace.add("fnf.gratuity_exempt", exempt, "min(gratuity, exempt limit)",
                  {"gratuity_minor": gratuity["amount_minor"], "exempt_limit_minor": exempt_rule.int("exempt_limit_minor")},
                  exempt_rule)
        extra.append(OneTime(inp.components["GRATUITY"], gratuity["amount_minor"], exempt_minor=exempt))

    check = minimum_wage_check(gross_rate, rules, trace)
    result = compute_payslip(replace(base_in, one_time=(*base_in.one_time, *extra)), rules, trace)
    result["gratuity"] = gratuity
    result["minimum_wage_check"] = check
    result["recoverable_from_employee_minor"] = result["totals"]["shortfall_minor"]
    return result
