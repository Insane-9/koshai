"""Payslip reads: by run, by id (own-only for employees), PDF, and the year-to-date register."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any

from koshai.core.clock import today_ist
from koshai.core.db import Tx
from koshai.core.deps import Principal
from koshai.core.errors import Forbidden, NotFound
from koshai.modules.payroll import common
from koshai.modules.payroll.pdf import render_payslip
from koshai.modules.payroll.rules import TDS_SLABS, RuleLoader
from koshai.modules.payroll.runs import get_run

_SUMMARY = (
    "s.id, s.run_id, s.fnf_settlement_id, s.kind, s.number, s.employee_id, s.period_start, s.period_end, s.pay_date, "
    "s.work_state, s.tax_regime, s.tax_option, s.gross_minor, s.adjustment_earnings_minor, s.total_earnings_minor, "
    "s.statutory_deductions_minor, s.other_deductions_minor, s.total_deductions_minor, s.net_minor, "
    "s.employer_contributions_minor, s.epf_employee_minor, s.vpf_minor, s.esi_employee_minor, s.pt_minor, "
    "s.lwf_employee_minor, s.tds_minor, s.gratuity_accrual_minor, s.shortfall_minor, s.unverified_rules, s.finalised_at")
_YTD = ("gross_minor", "total_earnings_minor", "total_deductions_minor", "net_minor", "taxable_minor",
        "epf_employee_minor", "vpf_minor", "esi_employee_minor", "pt_minor", "lwf_employee_minor", "tds_minor",
        "epf_employer_minor", "eps_minor", "esi_employer_minor", "gratuity_accrual_minor")


async def list_for_run(tx: Tx, p: Principal, run_id: uuid.UUID, *, limit: int, offset: int) -> dict[str, Any]:
    await get_run(tx, p, run_id)
    rows = await tx.fetch_all(
        f"SELECT {_SUMMARY}, e.employee_code, e.full_name, count(*) OVER () AS total "  # noqa: S608 - constant columns
        "FROM payslips s JOIN employees e ON e.org_id = s.org_id AND e.id = s.employee_id "
        "WHERE s.org_id = app.current_org() AND s.run_id = %(r)s ORDER BY e.employee_code LIMIT %(l)s OFFSET %(o)s",
        {"r": run_id, "l": limit, "o": offset})
    total = rows[0]["total"] if rows else 0
    for row in rows:
        row.pop("total", None)
    return {"items": rows, "total": total}


async def my_payslips(tx: Tx, p: Principal, *, limit: int, offset: int) -> dict[str, Any]:
    """Finalised payslips of the employee record linked to the caller — and nobody else's."""
    rows = await tx.fetch_all(
        f"SELECT {_SUMMARY}, count(*) OVER () AS total "  # noqa: S608 - constant columns
        "FROM payslips s JOIN employees e ON e.org_id = s.org_id AND e.id = s.employee_id "
        "WHERE s.org_id = app.current_org() AND e.user_id = %(u)s AND s.finalised_at IS NOT NULL "
        "ORDER BY s.period_start DESC, s.created_at DESC LIMIT %(l)s OFFSET %(o)s",
        {"u": p.user_id, "l": limit, "o": offset})
    total = rows[0]["total"] if rows else 0
    for row in rows:
        row.pop("total", None)
    return {"items": rows, "total": total}


async def _load(tx: Tx, p: Principal, payslip_id: uuid.UUID) -> dict[str, Any]:
    """A payslip the caller may see: payroll readers within their entity scope, or the employee it
    belongs to (finalised payslips only). Everything else is 'not found'."""
    row = await tx.fetch_one(
        "SELECT s.*, e.user_id AS employee_user_id FROM payslips s "
        "JOIN employees e ON e.org_id = s.org_id AND e.id = s.employee_id "
        "WHERE s.org_id = app.current_org() AND s.id = %(i)s", {"i": payslip_id})
    if not p.can("payroll.read") and not p.can("payroll.self"):
        raise Forbidden("Your role does not allow this.", details={"missing": ["payroll.read"]})
    if row is None:
        raise NotFound("Payslip not found.")
    if p.can("payroll.read"):
        if not common.entity_visible(p, row["entity_id"]):
            raise NotFound("Payslip not found.")
    elif row["employee_user_id"] != p.user_id or row["finalised_at"] is None:
        raise NotFound("Payslip not found.")
    row.pop("employee_user_id", None)
    return row


async def _ytd(tx: Tx, slip: dict[str, Any]) -> dict[str, int]:
    row = await tx.fetch_one(
        "SELECT " + ", ".join(f"coalesce(sum({c}), 0)::bigint AS {c}" for c in _YTD) +  # noqa: S608 - constant columns
        " FROM payslips WHERE org_id = app.current_org() AND employee_id = %(e)s AND tax_year_start = %(y)s "
        "AND (id = %(i)s OR (finalised_at IS NOT NULL AND (period_start, created_at) <= (%(ps)s, %(ca)s)))",
        {"e": slip["employee_id"], "y": slip["tax_year_start"], "i": slip["id"], "ps": slip["period_start"],
         "ca": slip["created_at"]})
    assert row is not None
    return {k: int(v) for k, v in row.items()}


async def get_payslip(tx: Tx, p: Principal, payslip_id: uuid.UUID) -> dict[str, Any]:
    slip = await _load(tx, p, payslip_id)
    lines = slip.pop("lines")
    return {**slip, **{k: lines.get(k) for k in ("earnings", "deductions", "employer_contributions", "adjustments",
                                                 "arrears", "carry_forwards", "statutory", "warnings", "gratuity",
                                                 "minimum_wage_check")},
            "employee": slip["snapshot"]["employee"], "attendance": slip["snapshot"]["attendance"],
            "tax": slip["snapshot"].get("tax"), "ytd": await _ytd(tx, {**slip, "lines": lines}),
            "disclaimer": "Unverified statutory rules were used — confirm with your CA." if slip["unverified_rules"] else None}


async def payslip_pdf(tx: Tx, p: Principal, payslip_id: uuid.UUID) -> tuple[bytes, str]:
    slip = await _load(tx, p, payslip_id)
    names = await tx.fetch_one(
        "SELECT o.name AS organisation, coalesce(en.legal_name, en.name) AS entity FROM organizations o "
        "LEFT JOIN entities en ON en.org_id = o.id AND en.id = %(e)s WHERE o.id = app.current_org()",
        {"e": slip["entity_id"]})
    assert names is not None
    data = render_payslip(slip, organisation=names["organisation"], entity=names["entity"] or names["organisation"],
                          ytd=await _ytd(tx, slip))
    return data, f"payslip-{slip['number']}.pdf"


async def employee_register(tx: Tx, p: Principal, employee_id: uuid.UUID, on: date | None) -> dict[str, Any]:
    """Year-to-date register for the tax year containing ``on``: one row per finalised payslip, plus totals."""
    employee = await common.get_employee(tx, p, employee_id)
    loader = RuleLoader(tx)
    day = on or today_ist()
    default = await loader.default_tax_option(day)
    slab = await loader.view(TDS_SLABS, on=day, key=default)
    election = await tx.fetch_one(
        "SELECT option, declared_deductions_minor, previous_employer_income_minor, previous_employer_tds_minor "
        "FROM employee_tax_elections WHERE org_id = app.current_org() AND employee_id = %(e)s AND tax_year_start = %(y)s",
        {"e": employee_id, "y": slab.effective_from})
    rows = await tx.fetch_all(
        f"SELECT {_SUMMARY}, s.taxable_minor, s.statutory_wages_minor, s.epf_employer_minor, s.eps_minor, "  # noqa: S608
        "s.edli_minor, s.epf_admin_minor, s.esi_employer_minor, s.lwf_employer_minor FROM payslips s "
        "WHERE s.org_id = app.current_org() AND s.employee_id = %(e)s AND s.tax_year_start = %(y)s "
        "AND s.finalised_at IS NOT NULL ORDER BY s.period_start, s.created_at", {"e": employee_id, "y": slab.effective_from})
    keys = [k for k in (rows[0] if rows else {}) if k.endswith("_minor")]
    return {
        "employee_id": employee_id, "employee_code": employee["employee_code"], "full_name": employee["full_name"],
        "tax_year": slab.opt("tax_year_label"), "tax_year_start": slab.effective_from, "tax_year_end": slab.effective_to,
        "regime": slab.regime, "option": election["option"] if election else default, "election": election,
        "items": rows, "total": len(rows), "totals": {k: sum(int(r[k]) for r in rows) for k in keys},
        "unverified_rules": any(r["unverified_rules"] for r in rows) or not slab.verified,
    }
