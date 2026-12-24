"""Employees' Provident Fund, Pension Scheme, EDLI and administrative charges."""

from __future__ import annotations

from typing import Any

from koshai.modules.payroll.engine.base import ComputationBlocked, RuleView, Trace, bps, round_by

ZERO = {"applicable": False, "contribution_wages_minor": 0, "employee_minor": 0, "vpf_minor": 0,
        "employer_total_minor": 0, "eps_wages_minor": 0, "eps_minor": 0, "employer_epf_minor": 0,
        "edli_minor": 0, "admin_minor": 0}


def compute_epf(*, statutory_wages_minor: int, wage_basis: str, eps_member: bool, vpf_rate_bps: int,
                vpf_fixed_minor: int, rule: RuleView, trace: Trace | None = None, prefix: str = "epf") -> dict[str, Any]:
    """Contributions on the month's statutory wages.

    ``wage_basis``: ``statutory_ceiling`` contributes on wages up to the ceiling, ``actual`` on
    full wages. The employer's share is split: the pension part on wages up to the pension
    ceiling, the balance to the provident fund.
    """
    if wage_basis not in ("statutory_ceiling", "actual"):
        raise ComputationBlocked(f"Unknown PF wage basis '{wage_basis}'.")
    t = trace if trace is not None else Trace()
    ceiling = rule.int("wage_ceiling_minor")
    base = statutory_wages_minor if wage_basis == "actual" else min(statutory_wages_minor, ceiling)
    t.add(f"{prefix}.contribution_wages", base,
          "statutory wages" if wage_basis == "actual" else "min(statutory wages, wage ceiling)",
          {"statutory_wages_minor": statutory_wages_minor, "wage_ceiling_minor": ceiling, "wage_basis": wage_basis}, rule)
    rounding = "rounding.contribution"
    employee = t.add(f"{prefix}.employee", round_by(bps(base, rule.int("employee_rate_bps")), rule, rounding),
                     "contribution wages × employee rate",
                     {"contribution_wages_minor": base, "rate_bps": rule.int("employee_rate_bps")}, rule)
    employer_total = round_by(bps(base, rule.int("employer_rate_bps")), rule, rounding)
    eps_wages = min(base, rule.int("eps_wage_ceiling_minor")) if eps_member else 0
    eps = t.add(f"{prefix}.eps", min(employer_total, round_by(bps(eps_wages, rule.int("eps_rate_bps")), rule, rounding)),
                "min(contribution wages, pension ceiling) × pension rate",
                {"eps_wages_minor": eps_wages, "rate_bps": rule.int("eps_rate_bps"), "eps_member": eps_member}, rule)
    employer_epf = t.add(f"{prefix}.employer", employer_total - eps, "contribution wages × employer rate − pension share",
                         {"employer_total_minor": employer_total, "eps_minor": eps,
                          "rate_bps": rule.int("employer_rate_bps")}, rule)
    edli_wages = min(base, rule.int("edli_wage_ceiling_minor"))
    edli = t.add(f"{prefix}.edli", round_by(bps(edli_wages, rule.int("edli_rate_bps")), rule, "rounding.charges"),
                 "min(contribution wages, EDLI ceiling) × EDLI rate",
                 {"edli_wages_minor": edli_wages, "rate_bps": rule.int("edli_rate_bps")}, rule)
    admin = t.add(f"{prefix}.admin", round_by(bps(base, rule.int("admin_rate_bps")), rule, "rounding.charges"),
                  "contribution wages × administrative charge rate",
                  {"contribution_wages_minor": base, "rate_bps": rule.int("admin_rate_bps")}, rule)
    vpf = 0
    if vpf_rate_bps or vpf_fixed_minor:
        vpf = t.add(f"{prefix}.vpf",
                    vpf_fixed_minor or round_by(bps(statutory_wages_minor, vpf_rate_bps), rule, rounding),
                    "fixed voluntary amount" if vpf_fixed_minor else "statutory wages × voluntary rate",
                    {"statutory_wages_minor": statutory_wages_minor, "vpf_rate_bps": vpf_rate_bps,
                     "vpf_fixed_minor": vpf_fixed_minor}, rule)
    return {"applicable": True, "contribution_wages_minor": base, "employee_minor": employee, "vpf_minor": vpf,
            "employer_total_minor": employer_total, "eps_wages_minor": eps_wages, "eps_minor": eps,
            "employer_epf_minor": employer_epf, "edli_minor": edli, "admin_minor": admin}
