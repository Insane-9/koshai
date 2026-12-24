"""Shared lookups for the payroll services."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any

from koshai.core.db import Tx
from koshai.core.deps import Principal
from koshai.core.errors import Conflict, NotFound
from koshai.modules.payroll.engine.base import Component, Segment, StructureLine
from koshai.modules.payroll.engine.payslip import EmployeeFacts

# Pay components every workspace starts with. Flags describe the component's nature (is it part of
# wages, is it counted in remuneration); every rate and threshold applied to them comes from rules.
SYSTEM_COMPONENTS: tuple[dict[str, Any], ...] = (
    {"code": "BASIC", "name": "Basic", "is_wage": True},
    {"code": "DA", "name": "Dearness allowance", "is_wage": True},
    {"code": "HRA", "name": "House rent allowance"},
    {"code": "SPECIAL", "name": "Special allowance"},
    {"code": "FLEXI", "name": "Flexi-benefits"},
    {"code": "VARIABLE", "name": "Variable pay", "prorated": False, "recurring": False},
    {"code": "ARREARS", "name": "Arrears", "prorated": False, "recurring": False},
    {"code": "OVERTIME", "name": "Overtime", "prorated": False, "recurring": False},
    {"code": "LEAVE_ENCASHMENT", "name": "Leave encashment", "prorated": False, "recurring": False,
     "counts_in_remuneration": False},
    {"code": "NOTICE_PAY", "name": "Notice pay", "prorated": False, "recurring": False,
     "counts_in_remuneration": False},
    {"code": "GRATUITY", "name": "Gratuity", "prorated": False, "recurring": False, "counts_in_remuneration": False},
    {"code": "NOTICE_RECOVERY", "name": "Notice period recovery", "kind": "deduction", "prorated": False,
     "recurring": False, "taxable": False, "counts_in_remuneration": False, "cap_priority": 50},
)

LOCK_MESSAGE = ("This employee is in a payroll run (or settlement) that has been submitted and not yet paid. "
                "Salary and bank details are frozen until it is paid, rejected or cancelled.")


async def ensure_components(tx: Tx) -> None:
    for position, spec in enumerate(SYSTEM_COMPONENTS):
        await tx.execute(
            "INSERT INTO pay_components (org_id, code, name, kind, is_wage, counts_in_remuneration, taxable, prorated, "
            " recurring, cap_priority, is_system) "
            "VALUES (app.current_org(), %(code)s, %(name)s, %(kind)s, %(w)s, %(c)s, %(t)s, %(p)s, %(r)s, %(cp)s, true) "
            "ON CONFLICT (org_id, code) DO NOTHING",
            {"code": spec["code"], "name": spec["name"], "kind": spec.get("kind", "earning"),
             "w": spec.get("is_wage", False), "c": spec.get("counts_in_remuneration", True),
             "t": spec.get("taxable", True), "p": spec.get("prorated", True), "r": spec.get("recurring", True),
             "cp": spec.get("cap_priority", 100 + position)})


def to_component(row: dict[str, Any]) -> Component:
    return Component(code=row["code"], label=row["name"], kind=row["kind"], is_wage=row["is_wage"],
                     counts_in_remuneration=row["counts_in_remuneration"], taxable=row["taxable"],
                     prorated=row["prorated"], recurring=row["recurring"], cap_priority=row["cap_priority"],
                     account=row["ledger_account"])


async def components_by_code(tx: Tx) -> dict[str, Component]:
    rows = await tx.fetch_all("SELECT * FROM pay_components WHERE org_id = app.current_org()")
    return {r["code"]: to_component(r) for r in rows}


def entity_visible(p: Principal, entity_id: uuid.UUID) -> bool:
    return p.can_see_entity(entity_id)


async def get_employee(tx: Tx, p: Principal, employee_id: uuid.UUID, *, for_update: bool = False) -> dict[str, Any]:
    row = await tx.fetch_one(
        "SELECT * FROM employees WHERE org_id = app.current_org() AND id = %(i)s FOR UPDATE" if for_update
        else "SELECT * FROM employees WHERE org_id = app.current_org() AND id = %(i)s", {"i": employee_id})
    if row is None or not entity_visible(p, row["entity_id"]):
        raise NotFound("Employee not found.")
    return row


async def assert_unlocked(tx: Tx, employee_id: uuid.UUID) -> None:
    if await tx.fetch_val("SELECT app.employee_payroll_locked(%(e)s)", {"e": employee_id}):
        raise Conflict(LOCK_MESSAGE, code="payroll_locked")


async def state_on(tx: Tx, employee: dict[str, Any], on: date) -> str:
    """Work state in force on ``on`` (effective-dated history; falls back to the earliest record)."""
    state = await tx.fetch_val(
        "SELECT state_code FROM employee_locations WHERE org_id = app.current_org() AND employee_id = %(e)s "
        "AND effective_from <= %(d)s ORDER BY effective_from DESC LIMIT 1", {"e": employee["id"], "d": on})
    if state is None:
        state = await tx.fetch_val(
            "SELECT state_code FROM employee_locations WHERE org_id = app.current_org() AND employee_id = %(e)s "
            "ORDER BY effective_from LIMIT 1", {"e": employee["id"]})
    return str(state or employee["work_state"])


async def segments_for(tx: Tx, employee_id: uuid.UUID, *, upto: date) -> tuple[Segment, ...]:
    """Salary assignments effective on or before ``upto``, oldest first, as engine segments."""
    rows = await tx.fetch_all(
        "SELECT a.id AS assignment_id, a.effective_from, l.monthly_minor, c.* "
        "FROM salary_assignments a "
        "JOIN salary_assignment_lines l ON l.org_id = a.org_id AND l.assignment_id = a.id "
        "JOIN pay_components c ON c.org_id = l.org_id AND c.id = l.component_id "
        "WHERE a.org_id = app.current_org() AND a.employee_id = %(e)s AND a.effective_from <= %(d)s "
        "ORDER BY a.effective_from, l.position, c.code", {"e": employee_id, "d": upto})
    grouped: dict[tuple[date, str], list[StructureLine]] = {}
    for row in rows:
        grouped.setdefault((row["effective_from"], str(row["assignment_id"])), []).append(
            StructureLine(to_component(row), row["monthly_minor"]))
    return tuple(Segment(start, tuple(lines), assignment) for (start, assignment), lines in grouped.items())


def facts(employee: dict[str, Any], *, state: str, exit_date: date | None = None,
          exit_reason: str | None = None) -> EmployeeFacts:
    return EmployeeFacts(
        employment_type=employee["employment_type"], joining_date=employee["joining_date"],
        exit_date=exit_date if exit_date is not None else employee["exit_date"],
        exit_reason=exit_reason if exit_reason is not None else employee["exit_reason"],
        contract_end_date=employee["contract_end_date"], gender=employee["gender"], work_state=state,
        pf_applicable=employee["pf_applicable"], pf_wage_basis=employee["pf_wage_basis"],
        eps_member=employee["eps_member"], vpf_rate_bps=employee["vpf_rate_bps"],
        vpf_fixed_minor=employee["vpf_fixed_minor"], esi_applicable=employee["esi_applicable"],
        pt_applicable=employee["pt_applicable"], lwf_applicable=employee["lwf_applicable"])


def provider_view(employee: dict[str, Any]) -> dict[str, Any]:
    """What adjustment providers may see about an employee: no identifiers, no bank details."""
    return {k: employee[k] for k in ("id", "employee_code", "full_name", "user_id", "entity_id", "cost_center_id",
                                     "employment_type", "joining_date", "exit_date")}
