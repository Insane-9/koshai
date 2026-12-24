"""Arrears after a retroactive revision: recompute an earlier month under the salary now in force,
pay the difference, and recompute PF / ESI / gratuity provision on it under that month's own rules.
The original payslip is an input here and is never modified."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from fractions import Fraction

from koshai.modules.payroll.engine import epf as epf_mod
from koshai.modules.payroll.engine import esi as esi_mod
from koshai.modules.payroll.engine.base import Component, RuleSet, Segment, Trace
from koshai.modules.payroll.engine.gratuity import monthly_accrual
from koshai.modules.payroll.engine.payslip import STATUTORY_KEYS, ArrearMonth, EmployeeFacts
from koshai.modules.payroll.engine.proration import attendance, structure_earnings
from koshai.modules.payroll.engine.wages import WagePart, wage_base


@dataclass(frozen=True, slots=True)
class ArrearSource:
    period_start: date
    period_end: date
    original_payslip_id: str
    original_number: str
    joining_date: date
    exit_date: date | None
    lop_days: Fraction
    revised_segments: tuple[Segment, ...]
    paid_by_component: Mapping[str, int]   # structure earnings already paid for the month (incl. earlier arrears)
    paid_statutory: Mapping[str, int]      # the month's own PF / ESI / provision already booked
    other_parts: tuple[WagePart, ...] = ()  # the month's non-structure earnings (overtime, one-time)
    esi_covered: bool = False


def compute_arrear_month(src: ArrearSource, employee: EmployeeFacts, rules: RuleSet, *,
                         gratuity_accrual: bool = True) -> ArrearMonth | None:
    """``None`` when nothing more is owed for the month (already settled, or the revision lowers pay)."""
    att = attendance(src.period_start, src.period_end, src.joining_date, src.exit_date, src.lop_days)
    revised = structure_earnings(src.revised_segments, att)
    lines: list[tuple[Component, int]] = []
    for row in revised:
        diff = row["amount_minor"] - int(src.paid_by_component.get(row["component"].code, 0))
        if diff != 0:
            lines.append((row["component"], diff))
    if sum(amount for _, amount in lines) <= 0:
        return None
    tag = f"arrears.{src.period_start:%Y-%m}"
    trace = Trace()
    for component, diff in lines:
        trace.add(f"{tag}.{component.code}", diff, "earned under the revised salary − already paid for the month",
                  {"already_paid_minor": int(src.paid_by_component.get(component.code, 0)),
                   "original_payslip": src.original_number, "paid_days": att.paid_days,
                   "days_in_month": att.days_in_month})
    parts: list[WagePart] = [(r["amount_minor"], r["component"].is_wage, r["component"].counts_in_remuneration)
                             for r in revised]
    base = wage_base([*parts, *src.other_parts], rules.get("wages"), trace, figure=f"{tag}.wages")
    wages = base["statutory_wages_minor"]
    fresh = dict.fromkeys(STATUTORY_KEYS, 0)
    if employee.pf_applicable and wages > 0:
        e = epf_mod.compute_epf(statutory_wages_minor=wages, wage_basis=employee.pf_wage_basis,
                                eps_member=employee.eps_member, vpf_rate_bps=employee.vpf_rate_bps,
                                vpf_fixed_minor=employee.vpf_fixed_minor, rule=rules.get("epf"), trace=trace,
                                prefix=f"{tag}.epf")
        fresh.update(epf_employee=e["employee_minor"], vpf=e["vpf_minor"], epf_employer=e["employer_epf_minor"],
                     eps=e["eps_minor"], edli=e["edli_minor"], epf_admin=e["admin_minor"])
    if employee.esi_applicable and src.esi_covered:
        rule = rules.get("esi")
        gross = sum(r["amount_minor"] for r in revised) + sum(p[0] for p in src.other_parts)
        s = esi_mod.compute_esi(
            wages_minor=esi_mod.basis_amounts(rule, gross_minor=gross, statutory_wages_minor=wages),
            monthly_rate_minor=0, prior_covered=True, paid_days=att.paid_days, rule=rule, trace=trace,
            prefix=f"{tag}.esi")
        fresh.update(esi_employee=s["employee_minor"], esi_employer=s["employer_minor"])
    if gratuity_accrual and wages > 0:
        fresh["gratuity_accrual"] = monthly_accrual(wages, rules.get("gratuity"), trace, figure=f"{tag}.gratuity_accrual")
    statutory = {}
    for key in STATUTORY_KEYS:
        already = int(src.paid_statutory.get(key, 0))
        statutory[key] = max(0, fresh[key] - already)
        if statutory[key]:
            trace.add(f"{tag}.{key}", statutory[key], "recomputed for the month − already booked",
                      {"recomputed_minor": fresh[key], "already_booked_minor": already})
    return ArrearMonth(period_start=src.period_start, original_payslip_id=src.original_payslip_id,
                       original_number=src.original_number, lines=tuple(lines), statutory=statutory, trace=trace)
