"""One payslip: earnings → statutory wage base → contributions and taxes → capped deductions → net.

Pure: the caller supplies the employee's facts, salary segments, year-to-date figures and the
:class:`RuleSet` in force on the statutory date. The result is a plain dict that can be stored
as JSON; ``trace`` explains every figure and ``citations`` lists every rule that was used.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, timedelta
from fractions import Fraction
from typing import Any, Literal

from koshai.core.statutory import RuleMissing
from koshai.modules.payroll.engine import epf as epf_mod
from koshai.modules.payroll.engine import esi as esi_mod
from koshai.modules.payroll.engine.base import Component, RuleSet, Segment, Trace, to_paisa
from koshai.modules.payroll.engine.gratuity import monthly_accrual
from koshai.modules.payroll.engine.netpay import apply_deductions
from koshai.modules.payroll.engine.overtime import compute_overtime
from koshai.modules.payroll.engine.proration import (
    add_months,
    attendance,
    current_segment,
    month_bounds,
    structure_earnings,
)
from koshai.modules.payroll.engine.state_levies import compute_lwf, compute_pt
from koshai.modules.payroll.engine.tds import compute_tds
from koshai.modules.payroll.engine.wages import wage_base

OVERTIME = Component("OVERTIME", "Overtime", is_wage=False, counts_in_remuneration=True, taxable=True,
                     prorated=False, recurring=False)

# Order in which deductions are met when earnings fall short (policy, not statute): mandatory
# statutory deductions first, voluntary PF next, then everything else by its own cap priority.
_ORDER = {"EPF": 10, "EPF_ARREARS": 11, "ESI": 20, "ESI_ARREARS": 21, "PT": 30, "LWF": 40, "TDS": 50,
          "VPF": 60, "VPF_ARREARS": 61}

STATUTORY_KEYS = ("epf_employee", "vpf", "epf_employer", "eps", "edli", "epf_admin", "esi_employee",
                  "esi_employer", "gratuity_accrual")


@dataclass(frozen=True, slots=True)
class EmployeeFacts:
    employment_type: str
    joining_date: date
    exit_date: date | None = None
    exit_reason: str | None = None
    contract_end_date: date | None = None
    gender: str | None = None
    work_state: str | None = None
    pf_applicable: bool = True
    pf_wage_basis: str = "statutory_ceiling"
    eps_member: bool = True
    vpf_rate_bps: int = 0
    vpf_fixed_minor: int = 0
    esi_applicable: bool = True
    pt_applicable: bool = True
    lwf_applicable: bool = True


@dataclass(frozen=True, slots=True)
class TaxContext:
    option: str = "new"
    taxable_ytd_minor: int = 0
    tds_ytd_minor: int = 0
    pt_ytd_minor: int = 0
    previous_employer_income_minor: int = 0
    previous_employer_tds_minor: int = 0
    declared_deductions_minor: int = 0


@dataclass(frozen=True, slots=True)
class OneTime:
    component: Component
    amount_minor: int
    note: str | None = None
    exempt_minor: int = 0  # tax-exempt part of a taxable earning


@dataclass(frozen=True, slots=True)
class AdjustmentLine:
    provider: str
    kind: Literal["earning", "deduction"]
    code: str
    label: str
    amount_minor: int
    cap_priority: int = 100
    taxable: bool = False
    reference_type: str = ""
    reference_id: str = ""
    account: str | None = None


@dataclass(frozen=True, slots=True)
class CarryForward:
    id: str
    code: str
    label: str
    amount_minor: int
    cap_priority: int = 100
    account: str | None = None


@dataclass(frozen=True, slots=True)
class ArrearMonth:
    """Difference owed for an earlier month after a retroactive revision (see ``arrears.py``)."""

    period_start: date
    original_payslip_id: str
    original_number: str
    lines: tuple[tuple[Component, int], ...]
    statutory: Mapping[str, int]
    trace: Trace

    @property
    def gross_minor(self) -> int:
        return sum(amount for _, amount in self.lines)


@dataclass(frozen=True, slots=True)
class PayslipInput:
    kind: Literal["regular", "off_cycle", "fnf", "model"]
    period_start: date
    period_end: date
    employee: EmployeeFacts
    segments: tuple[Segment, ...]
    tax: TaxContext = field(default_factory=TaxContext)
    lop_days: Fraction = Fraction(0)
    overtime_hours: Fraction = Fraction(0)
    one_time: tuple[OneTime, ...] = ()
    adjustments: tuple[AdjustmentLine, ...] = ()
    carry_forwards: tuple[CarryForward, ...] = ()
    arrears: tuple[ArrearMonth, ...] = ()
    esi_prior_covered: bool = False
    gratuity_accrual: bool = True
    project_current_month: bool = False  # off-cycle only: the month's regular salary is still to be paid
    overtime_component: Component = OVERTIME


def _future_months(inp: PayslipInput, tax_year_end: date) -> list[tuple[date, Fraction]]:
    """Pay months after this one that the employee is expected to be paid for, with the part of each."""
    emp = inp.employee
    if inp.kind == "model":
        return [(add_months(inp.period_start, i), Fraction(1)) for i in range(1, 12)]
    if inp.kind == "fnf" or (emp.exit_date is not None and emp.exit_date <= inp.period_end):
        return []
    limit = min(d for d in (tax_year_end, emp.exit_date, emp.contract_end_date) if d is not None)
    out: list[tuple[date, Fraction]] = []
    first = inp.period_start if (inp.kind == "off_cycle" and inp.project_current_month) else add_months(inp.period_start, 1)
    cursor = first.replace(day=1)
    while cursor <= limit:
        start, end = month_bounds(cursor)
        days = (min(end, limit) - max(start, emp.joining_date)).days + 1
        if days > 0:
            out.append((start, Fraction(days, end.day)))
        cursor = end + timedelta(days=1)
    return out


def _earning(component: Component, amount: int, source: str, **extra: Any) -> dict[str, Any]:
    return {"code": component.code, "label": component.label, "amount_minor": amount, "source": source,
            "taxable": component.taxable, "is_wage": component.is_wage,
            "counts_in_remuneration": component.counts_in_remuneration, "account": component.account, **extra}


def compute_payslip(inp: PayslipInput, rules: RuleSet, trace: Trace | None = None) -> dict[str, Any]:
    trace = trace if trace is not None else Trace()
    warnings: list[str] = []
    emp = inp.employee
    att = attendance(inp.period_start, inp.period_end, emp.joining_date, emp.exit_date, inp.lop_days)
    wage_rule = rules.get("wages")

    # ---- full-month rates of the salary in force at the end of the period ------------------
    segment = current_segment(inp.segments, att.active_to or inp.period_end)
    rate_lines = [x for x in (segment.lines if segment else ()) if x.component.kind == "earning" and x.component.recurring]
    gross_rate = sum(x.monthly_minor for x in rate_lines)
    taxable_rate = sum(x.monthly_minor for x in rate_lines if x.component.taxable)
    rate_base = wage_base([(x.monthly_minor, x.component.is_wage, x.component.counts_in_remuneration) for x in rate_lines],
                          wage_rule)

    # ---- earnings ---------------------------------------------------------------------------
    earnings: list[dict[str, Any]] = []
    if inp.kind != "off_cycle":
        for row in structure_earnings(inp.segments, att):
            component: Component = row["component"]
            trace.add(f"earning.{component.code}", row["amount_minor"], row["formula"],
                      {"rate_minor": row["rate_minor"], "days_in_month": att.days_in_month,
                       "active_days": att.active_days, "lop_days": att.lop_days, "paid_days": att.paid_days,
                       "segments": row["segments"]})
            earnings.append(_earning(component, row["amount_minor"], "structure", rate_minor=row["rate_minor"]))
    if inp.overtime_hours > 0:
        amount = compute_overtime(hours=inp.overtime_hours, gross_rate_minor=gross_rate,
                                  wage_rate_minor=rate_base["wage_components_minor"], rule=rules.get("overtime"),
                                  trace=trace)
        earnings.append(_earning(inp.overtime_component, amount, "overtime", hours=str(inp.overtime_hours)))
    for item in inp.one_time:
        if item.component.kind == "earning" and item.amount_minor > 0:
            trace.add(f"earning.{item.component.code}", item.amount_minor, "one-time amount entered for this run",
                      {"note": item.note, "exempt_minor": item.exempt_minor})
            earnings.append(_earning(item.component, item.amount_minor, "one_time", note=item.note,
                                     exempt_minor=min(item.exempt_minor, item.amount_minor)))
    arrear_statutory = dict.fromkeys(STATUTORY_KEYS, 0)
    arrears_out: list[dict[str, Any]] = []
    for month in inp.arrears:
        trace.extend(month.trace)
        label = month.period_start.strftime("%b %Y")
        for component, diff in month.lines:
            earnings.append({**_earning(component, diff, "arrears"), "code": "ARREARS",
                             "label": f"Arrears · {component.label} ({label})", "component_code": component.code,
                             "for_period": month.period_start.isoformat(),
                             "original_payslip_id": month.original_payslip_id})
        for key in STATUTORY_KEYS:
            arrear_statutory[key] += int(month.statutory.get(key, 0))
        arrears_out.append({"for_period": month.period_start.isoformat(), "original_payslip_id": month.original_payslip_id,
                            "original_number": month.original_number, "gross_minor": month.gross_minor,
                            "lines": [{"component_code": c.code, "label": c.label, "amount_minor": a} for c, a in month.lines],
                            "statutory": {k: int(month.statutory.get(k, 0)) for k in STATUTORY_KEYS}})
    for adj in inp.adjustments:
        if adj.kind == "earning":
            earnings.append({"code": adj.code, "label": adj.label, "amount_minor": adj.amount_minor,
                             "source": "adjustment", "taxable": adj.taxable, "is_wage": False,
                             "counts_in_remuneration": False, "account": adj.account, "provider": adj.provider,
                             "reference_type": adj.reference_type, "reference_id": adj.reference_id})

    gross = sum(e["amount_minor"] for e in earnings if e["source"] != "adjustment")
    adjustment_earnings = sum(e["amount_minor"] for e in earnings if e["source"] == "adjustment")
    arrears_gross = sum(e["amount_minor"] for e in earnings if e["source"] == "arrears")
    current_gross = gross - arrears_gross
    # Base for ESI (gross basis), professional tax and welfare-fund slabs: this month's remuneration,
    # leaving out arrears (settled under their own month) and terminal payments such as gratuity.
    levy_basis = sum(e["amount_minor"] for e in earnings if e["source"] in ("structure", "overtime", "one_time")
                     and (e["is_wage"] or e["counts_in_remuneration"]))
    trace.add("gross", gross, "sum(earnings excluding provider adjustments)",
              {"current_month_minor": current_gross, "arrears_minor": arrears_gross, "levy_basis_minor": levy_basis})

    # ---- statutory wage base -------------------------------------------------------------------
    base = wage_base([(e["amount_minor"], e["is_wage"], e["counts_in_remuneration"]) for e in earnings
                      if e["source"] in ("structure", "overtime", "one_time")], wage_rule, trace)
    statutory_wages = base["statutory_wages_minor"]

    # ---- provident fund ------------------------------------------------------------------------
    if emp.pf_applicable and statutory_wages > 0:
        epf = epf_mod.compute_epf(statutory_wages_minor=statutory_wages, wage_basis=emp.pf_wage_basis,
                                  eps_member=emp.eps_member, vpf_rate_bps=emp.vpf_rate_bps,
                                  vpf_fixed_minor=emp.vpf_fixed_minor, rule=rules.get("epf"), trace=trace)
    else:
        epf = dict(epf_mod.ZERO)

    # ---- ESI -----------------------------------------------------------------------------------
    if emp.esi_applicable:
        esi_rule = rules.get("esi")
        esi = esi_mod.compute_esi(
            wages_minor=esi_mod.basis_amounts(esi_rule, gross_minor=levy_basis, statutory_wages_minor=statutory_wages),
            monthly_rate_minor=esi_mod.basis_amounts(esi_rule, gross_minor=gross_rate,
                                                     statutory_wages_minor=rate_base["statutory_wages_minor"]),
            prior_covered=inp.esi_prior_covered, paid_days=att.paid_days, rule=esi_rule, trace=trace)
    else:
        esi = dict(esi_mod.ZERO)

    # ---- state levies (once a month, never on an off-cycle run) -------------------------------
    pt = lwf_employee = lwf_employer = 0
    levies = inp.kind != "off_cycle" and levy_basis > 0
    if emp.pt_applicable and levies:
        pt = compute_pt(basis_minor=levy_basis, month=inp.period_start.month, gender=emp.gender,
                        rule=rules.get("pt"), trace=trace)
    if emp.lwf_applicable and levies:
        lwf_employee, lwf_employer = compute_lwf(basis_minor=levy_basis, month=inp.period_start.month,
                                                 rule=rules.get("lwf"), trace=trace)

    # ---- gratuity provision -------------------------------------------------------------------
    accrual = monthly_accrual(statutory_wages, rules.get("gratuity"), trace) \
        if inp.gratuity_accrual and statutory_wages > 0 else 0

    # ---- TDS -------------------------------------------------------------------------------------
    tds_rule = rules.get("tds")
    if tds_rule.effective_to is None:
        raise RuleMissing(f"Statutory rule '{tds_rule.code}' [{tds_rule.key}] must be bounded to one tax year "
                          "(effective_from to effective_to).", details={"code": tds_rule.code, "key": tds_rule.key})
    current_taxable = sum(e["amount_minor"] - e.get("exempt_minor", 0) for e in earnings if e["taxable"])
    future = _future_months(inp, tds_rule.effective_to)
    projected = to_paisa(sum((Fraction(taxable_rate) * part for _, part in future), Fraction(0)))
    pt_year = inp.tax.pt_ytd_minor + pt
    if tds_rule.flag("professional_tax_deductible") and emp.pt_applicable and rules.has("pt"):
        pt_year += sum(compute_pt(basis_minor=gross_rate, month=start.month, gender=emp.gender, rule=rules.get("pt"))
                       for start, _ in future)
    tds = compute_tds(kind=inp.kind, current_taxable_minor=current_taxable,
                      taxable_ytd_minor=inp.tax.taxable_ytd_minor, projected_future_minor=projected,
                      instalments=1 + len(future), tds_ytd_minor=inp.tax.tds_ytd_minor,
                      previous_employer_income_minor=inp.tax.previous_employer_income_minor,
                      previous_employer_tds_minor=inp.tax.previous_employer_tds_minor,
                      declared_deductions_minor=inp.tax.declared_deductions_minor,
                      professional_tax_minor=pt_year, rule=tds_rule, trace=trace)

    # ---- deductions, capped so that net pay cannot go negative ----------------------------------
    requests: list[dict[str, Any]] = []

    def statutory(code: str, label: str, amount: int) -> None:
        if amount > 0:
            requests.append({"code": code, "label": label, "requested_minor": amount, "statutory": True,
                             "priority": _ORDER[code], "source": "statutory"})

    statutory("EPF", "Provident fund (employee)", epf["employee_minor"])
    statutory("EPF_ARREARS", "Provident fund on arrears", arrear_statutory["epf_employee"])
    statutory("ESI", "ESI (employee)", esi["employee_minor"])
    statutory("ESI_ARREARS", "ESI on arrears", arrear_statutory["esi_employee"])
    statutory("PT", "Professional tax", pt)
    statutory("LWF", "Labour welfare fund (employee)", lwf_employee)
    statutory("TDS", "Income tax (TDS)", tds["monthly_tds_minor"])
    statutory("VPF", "Voluntary provident fund", epf["vpf_minor"])
    statutory("VPF_ARREARS", "Voluntary provident fund on arrears", arrear_statutory["vpf"])
    requests.sort(key=lambda r: r["priority"])

    other: list[dict[str, Any]] = []
    for cf in inp.carry_forwards:
        other.append({"code": cf.code, "label": f"{cf.label} (carried forward)", "base_label": cf.label,
                      "requested_minor": cf.amount_minor, "statutory": False, "priority": cf.cap_priority,
                      "source": "carry_forward", "carry_forward_id": cf.id, "account": cf.account})
    for item in inp.one_time:
        if item.component.kind == "deduction" and item.amount_minor > 0:
            other.append({"code": item.component.code, "label": item.component.label,
                          "base_label": item.component.label, "requested_minor": item.amount_minor,
                          "statutory": False, "priority": item.component.cap_priority, "source": "one_time",
                          "account": item.component.account, "note": item.note})
    for index, adj in enumerate(inp.adjustments):
        if adj.kind == "deduction":
            other.append({"code": adj.code, "label": adj.label, "base_label": adj.label,
                          "requested_minor": adj.amount_minor, "statutory": False, "priority": adj.cap_priority,
                          "source": "adjustment", "account": adj.account, "provider": adj.provider,
                          "reference_type": adj.reference_type, "reference_id": adj.reference_id,
                          "adjustment_index": index})
    other.sort(key=lambda r: r["priority"])  # stable: equal priorities keep their order

    available = gross + adjustment_earnings
    deductions = apply_deductions(available, requests + other)
    applied = {d["code"]: d["amount_minor"] for d in deductions if d["statutory"]}
    for d in deductions:
        if d["shortfall_minor"] > 0:
            trace.add(f"deduction.{d['code']}.capped", d["amount_minor"],
                      "capped: deductions may not exceed earnings; the balance is carried forward",
                      {"requested_minor": d["requested_minor"], "shortfall_minor": d["shortfall_minor"],
                       "available_earnings_minor": available})
            if d["statutory"]:
                warnings.append(f"{d['label']} could not be deducted in full "
                                f"(short by {d['shortfall_minor']} paise); earnings were insufficient.")
    statutory_total = sum(d["amount_minor"] for d in deductions if d["statutory"])
    other_total = sum(d["amount_minor"] for d in deductions if not d["statutory"])
    net = available - statutory_total - other_total
    trace.add("net_pay", net, "earnings + adjustment earnings − deductions applied",
              {"gross_minor": gross, "adjustment_earnings_minor": adjustment_earnings,
               "statutory_deductions_minor": statutory_total, "other_deductions_minor": other_total})

    # ---- employer contributions ----------------------------------------------------------------
    columns = {
        "epf_employee_minor": applied.get("EPF", 0) + applied.get("EPF_ARREARS", 0),
        "vpf_minor": applied.get("VPF", 0) + applied.get("VPF_ARREARS", 0),
        "epf_employer_minor": epf["employer_epf_minor"] + arrear_statutory["epf_employer"],
        "eps_minor": epf["eps_minor"] + arrear_statutory["eps"],
        "edli_minor": epf["edli_minor"] + arrear_statutory["edli"],
        "epf_admin_minor": epf["admin_minor"] + arrear_statutory["epf_admin"],
        "esi_employee_minor": applied.get("ESI", 0) + applied.get("ESI_ARREARS", 0),
        "esi_employer_minor": esi["employer_minor"] + arrear_statutory["esi_employer"],
        "esi_covered": bool(esi["covered"]),
        "pt_minor": applied.get("PT", 0),
        "lwf_employee_minor": applied.get("LWF", 0),
        "lwf_employer_minor": lwf_employer,
        "tds_minor": applied.get("TDS", 0),
        "gratuity_accrual_minor": accrual + arrear_statutory["gratuity_accrual"],
    }
    employer = [
        {"code": "EPF_ER", "label": "Provident fund (employer)", "amount_minor": columns["epf_employer_minor"]},
        {"code": "EPS", "label": "Pension scheme (employer)", "amount_minor": columns["eps_minor"]},
        {"code": "EDLI", "label": "EDLI (employer)", "amount_minor": columns["edli_minor"]},
        {"code": "EPF_ADMIN", "label": "PF administrative charges", "amount_minor": columns["epf_admin_minor"]},
        {"code": "ESI_ER", "label": "ESI (employer)", "amount_minor": columns["esi_employer_minor"]},
        {"code": "LWF_ER", "label": "Labour welfare fund (employer)", "amount_minor": columns["lwf_employer_minor"]},
        {"code": "GRATUITY_ACCRUAL", "label": "Gratuity provision", "amount_minor": columns["gratuity_accrual_minor"]},
    ]
    employer = [x for x in employer if x["amount_minor"] > 0]
    employer_total = sum(x["amount_minor"] for x in employer)

    # ---- what providers are told, and what is carried forward ------------------------------------
    by_index = {d["adjustment_index"]: d for d in deductions if d.get("source") == "adjustment"}
    adjustments: list[dict[str, Any]] = []
    for index, adj in enumerate(inp.adjustments):
        hit = by_index.get(index)
        applied_minor = adj.amount_minor if adj.kind == "earning" else (hit["amount_minor"] if hit else 0)
        adjustments.append({"provider": adj.provider, "kind": adj.kind, "code": adj.code, "label": adj.label,
                            "requested_minor": adj.amount_minor, "applied_minor": applied_minor,
                            "carried_forward_minor": adj.amount_minor - applied_minor, "taxable": adj.taxable,
                            "cap_priority": adj.cap_priority, "reference_type": adj.reference_type,
                            "reference_id": adj.reference_id, "account": adj.account})
    carry_forwards = [{"code": d["code"], "label": d["base_label"], "amount_minor": d["shortfall_minor"],
                       "cap_priority": d["priority"], "account": d.get("account")}
                      for d in deductions if not d["statutory"] and d["source"] != "adjustment" and d["shortfall_minor"] > 0]
    recovered = [{"id": d["carry_forward_id"], "applied_minor": d["amount_minor"]}
                 for d in deductions if d.get("source") == "carry_forward"]
    shortfall = sum(d["shortfall_minor"] for d in deductions if not d["statutory"])

    totals = {
        "gross_minor": gross, "adjustment_earnings_minor": adjustment_earnings, "total_earnings_minor": available,
        "statutory_deductions_minor": statutory_total, "other_deductions_minor": other_total,
        "total_deductions_minor": statutory_total + other_total, "net_minor": net,
        "employer_contributions_minor": employer_total, "cost_to_company_minor": gross + employer_total,
        "taxable_minor": current_taxable, "statutory_wages_minor": statutory_wages, "shortfall_minor": shortfall,
    }
    own = {"epf_employee": epf["employee_minor"], "vpf": epf["vpf_minor"], "epf_employer": epf["employer_epf_minor"],
           "eps": epf["eps_minor"], "edli": epf["edli_minor"], "epf_admin": epf["admin_minor"],
           "esi_employee": esi["employee_minor"], "esi_employer": esi["employer_minor"], "gratuity_accrual": accrual}
    return {
        "kind": inp.kind,
        "attendance": att.as_dict(),
        "rates": {"gross_rate_minor": gross_rate, "taxable_rate_minor": taxable_rate,
                  "wage_rate_minor": rate_base["wage_components_minor"],
                  "statutory_wage_rate_minor": rate_base["statutory_wages_minor"]},
        "earnings": earnings,
        "deductions": [{k: v for k, v in d.items() if k not in ("adjustment_index", "base_label")} for d in deductions],
        "employer_contributions": employer,
        "totals": totals,
        "columns": columns,
        "statutory": {"wages": base, "epf": epf, "esi": esi, "pt_minor": pt,
                      "lwf": {"employee_minor": lwf_employee, "employer_minor": lwf_employer}, "tds": tds,
                      "gratuity_accrual_minor": accrual, "own": own},
        "adjustments": adjustments,
        "carry_forwards": carry_forwards,
        "recovered_carry_forwards": recovered,
        "arrears": arrears_out,
        "trace": trace.items,
        "citations": trace.citations(),
        "unverified_rules": trace.unverified(),
        "warnings": warnings,
    }
