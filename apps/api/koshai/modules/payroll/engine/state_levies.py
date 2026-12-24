"""State levies: professional tax and labour welfare fund. Slabs are data, keyed by state."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from koshai.core.statutory import RuleMissing
from koshai.modules.payroll.engine.base import RuleView, Trace


def _slab(rule: RuleView, slabs: Any, basis_minor: int) -> Mapping[str, Any]:
    if not isinstance(slabs, list) or not slabs:
        raise RuleMissing(f"Statutory rule '{rule.code}' ({rule.jurisdiction}) has no slabs.",
                          details={"code": rule.code, "parameter": "slabs"})
    chosen: Mapping[str, Any] | None = None
    for slab in sorted(slabs, key=lambda s: int(s["from_minor"])):
        if basis_minor >= int(slab["from_minor"]):
            chosen = slab
    if chosen is None:
        raise RuleMissing(f"Statutory rule '{rule.code}' ({rule.jurisdiction}) has no slab for this amount.",
                          details={"code": rule.code, "parameter": "slabs"})
    return chosen


def _in_deduction_month(rule: RuleView, month: int) -> bool:
    months = rule.opt("deduction_months")
    return months is None or month in months


def _check_basis(rule: RuleView) -> None:
    if rule.req("basis") != "gross_earnings":
        raise RuleMissing(f"Statutory rule '{rule.code}' ({rule.jurisdiction}) uses an unsupported basis "
                          f"'{rule.req('basis')}'.", details={"code": rule.code, "parameter": "basis"})


def compute_pt(*, basis_minor: int, month: int, gender: str | None, rule: RuleView,
               trace: Trace | None = None) -> int:
    """Professional tax for the month under the state's slab rule. Gender-specific slabs apply only
    to employees recorded with that gender; everyone else is on the general slabs."""
    t = trace if trace is not None else Trace()
    if not rule.flag("levied"):
        return t.add("pt.employee", 0, "state does not levy professional tax", {"state": rule.jurisdiction}, rule)
    _check_basis(rule)
    if not _in_deduction_month(rule, month):
        return t.add("pt.employee", 0, "not a deduction month", {"month": month}, rule)
    by_gender = rule.opt("slabs_by_gender") or {}
    slabs = by_gender.get(gender) if gender and gender in by_gender else rule.req("slabs")
    slab = _slab(rule, slabs, basis_minor)
    amount = int((slab.get("month_amounts_minor") or {}).get(str(month), slab["amount_minor"]))
    return t.add("pt.employee", amount, "slab amount for the month's gross earnings",
                 {"basis_minor": basis_minor, "month": month, "slab_from_minor": slab["from_minor"],
                  "gender_slabs": bool(gender and gender in by_gender), "state": rule.jurisdiction}, rule)


def compute_lwf(*, basis_minor: int, month: int, rule: RuleView, trace: Trace | None = None) -> tuple[int, int]:
    """(employee, employer) labour welfare fund contribution; non-zero only in the rule's deduction months."""
    t = trace if trace is not None else Trace()
    if not rule.flag("levied"):
        t.add("lwf.employee", 0, "state does not levy a labour welfare fund", {"state": rule.jurisdiction}, rule)
        return 0, 0
    _check_basis(rule)
    if not _in_deduction_month(rule, month):
        t.add("lwf.employee", 0, "not a deduction month",
              {"month": month, "deduction_months": rule.opt("deduction_months")}, rule)
        return 0, 0
    slab = _slab(rule, rule.req("slabs"), basis_minor)
    inputs = {"basis_minor": basis_minor, "month": month, "slab_from_minor": slab["from_minor"],
              "frequency": rule.opt("frequency"), "state": rule.jurisdiction}
    employee = t.add("lwf.employee", int(slab["employee_minor"]), "slab amount (employee)", inputs, rule)
    employer = t.add("lwf.employer", int(slab["employer_minor"]), "slab amount (employer)", inputs, rule)
    return employee, employer
