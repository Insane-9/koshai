"""CTC modeller: what a proposed structure costs the employer and pays the employee.

Pure — used by the payroll API and by the copilot's hiring simulator:

    model = model_ctc(CtcProposal(lines=(ProposedLine("BASIC", "Basic", 30_000_00, is_wage=True), ...),
                                  month=date(2026, 12, 1)), rules)
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from koshai.modules.payroll.engine.base import Component, RuleSet, Segment, StructureLine
from koshai.modules.payroll.engine.payslip import EmployeeFacts, PayslipInput, TaxContext, compute_payslip
from koshai.modules.payroll.engine.proration import add_months, month_bounds
from koshai.modules.payroll.engine.state_levies import compute_lwf, compute_pt


@dataclass(frozen=True, slots=True)
class ProposedLine:
    code: str
    label: str
    monthly_minor: int
    is_wage: bool = False
    counts_in_remuneration: bool = True
    taxable: bool = True


@dataclass(frozen=True, slots=True)
class CtcProposal:
    lines: tuple[ProposedLine, ...]
    month: date                       # any day of the month being modelled; rules must be loaded for it
    employment_type: str = "permanent"
    gender: str | None = None
    pf_applicable: bool = True
    pf_wage_basis: str = "statutory_ceiling"
    eps_member: bool = True
    vpf_rate_bps: int = 0
    esi_applicable: bool = True
    pt_applicable: bool = True
    lwf_applicable: bool = True
    gratuity_applicable: bool = True
    tax_option: str = "new"
    declared_deductions_minor: int = 0


def model_ctc(proposal: CtcProposal, rules: RuleSet) -> dict[str, Any]:
    """Model one steady-state month and a full year of ``proposal`` under ``rules``.

    Returns the 50%-wages-rule add-back, the employer's statutory cost, the employee's
    deductions and projected net pay, with the trace and the citations of every rule used.
    """
    start, end = month_bounds(proposal.month)
    lines = tuple(StructureLine(Component(x.code, x.label, is_wage=x.is_wage,
                                          counts_in_remuneration=x.counts_in_remuneration, taxable=x.taxable),
                                x.monthly_minor) for x in proposal.lines)
    employee = EmployeeFacts(
        employment_type=proposal.employment_type, joining_date=start, gender=proposal.gender, work_state=rules.state,
        pf_applicable=proposal.pf_applicable, pf_wage_basis=proposal.pf_wage_basis, eps_member=proposal.eps_member,
        vpf_rate_bps=proposal.vpf_rate_bps, esi_applicable=proposal.esi_applicable,
        pt_applicable=proposal.pt_applicable, lwf_applicable=proposal.lwf_applicable)
    slip = compute_payslip(PayslipInput(
        kind="model", period_start=start, period_end=end, employee=employee, segments=(Segment(start, lines),),
        tax=TaxContext(option=proposal.tax_option, declared_deductions_minor=proposal.declared_deductions_minor),
        gratuity_accrual=proposal.gratuity_applicable), rules)
    cols, totals, wages = slip["columns"], slip["totals"], slip["statutory"]["wages"]
    gross = totals["gross_minor"]
    months = [add_months(start, i).month for i in range(12)]
    pt_year = sum(compute_pt(basis_minor=gross, month=m, gender=proposal.gender, rule=rules.get("pt")) for m in months) \
        if proposal.pt_applicable and gross > 0 else 0
    lwf_year = [compute_lwf(basis_minor=gross, month=m, rule=rules.get("lwf")) for m in months] \
        if proposal.lwf_applicable and gross > 0 else []
    lwf_employee, lwf_employer = sum(x[0] for x in lwf_year), sum(x[1] for x in lwf_year)
    tds_year = slip["statutory"]["tds"]["annual_tax_minor"]

    def employer_cost(c: dict[str, Any], lwf: int) -> dict[str, int]:
        parts = {"epf_minor": c["epf_employer_minor"], "eps_minor": c["eps_minor"], "edli_minor": c["edli_minor"],
                 "epf_admin_minor": c["epf_admin_minor"], "esi_minor": c["esi_employer_minor"], "lwf_minor": lwf,
                 "gratuity_accrual_minor": c["gratuity_accrual_minor"]}
        return {**parts, "total_minor": sum(parts.values())}

    month_employer = employer_cost(cols, cols["lwf_employer_minor"])
    year_cols = {k: v * 12 for k, v in cols.items() if k.endswith("_minor")}
    year_employer = employer_cost(year_cols, lwf_employer)
    year_deductions = {"epf_minor": cols["epf_employee_minor"] * 12, "vpf_minor": cols["vpf_minor"] * 12,
                       "esi_minor": cols["esi_employee_minor"] * 12, "pt_minor": pt_year, "lwf_minor": lwf_employee,
                       "tds_minor": tds_year}
    year_deductions["total_minor"] = sum(year_deductions.values())
    month_deductions = {"epf_minor": cols["epf_employee_minor"], "vpf_minor": cols["vpf_minor"],
                        "esi_minor": cols["esi_employee_minor"], "pt_minor": cols["pt_minor"],
                        "lwf_minor": cols["lwf_employee_minor"], "tds_minor": cols["tds_minor"],
                        "total_minor": totals["total_deductions_minor"]}
    remuneration = wages["remuneration_minor"]
    return {
        "on": rules.on.isoformat(), "state": rules.state,
        "wages": {**wages, "excluded_share_bps": (wages["excluded_minor"] * 10_000 // remuneration) if remuneration else 0},
        "esi": {"covered": cols["esi_covered"], "reason": slip["statutory"]["esi"]["reason"]},
        "tax": {k: slip["statutory"]["tds"][k] for k in ("regime", "option", "tax_year", "taxable_income_minor",
                                                         "annual_tax_minor", "standard_deduction_minor")},
        "month": {"month": start.isoformat(), "gross_minor": gross, "employee_deductions": month_deductions,
                  "net_minor": totals["net_minor"], "employer_statutory_cost": month_employer,
                  "cost_to_company_minor": gross + month_employer["total_minor"]},
        "annual": {"gross_minor": gross * 12, "employee_deductions": year_deductions,
                   "net_minor": gross * 12 - year_deductions["total_minor"],
                   "employer_statutory_cost": year_employer,
                   "cost_to_company_minor": gross * 12 + year_employer["total_minor"]},
        "earnings": [{"code": e["code"], "label": e["label"], "monthly_minor": e["amount_minor"],
                      "is_wage": e["is_wage"], "taxable": e["taxable"]} for e in slip["earnings"]],
        "trace": slip["trace"], "citations": slip["citations"], "unverified_rules": slip["unverified_rules"],
        "warnings": slip["warnings"],
    }
