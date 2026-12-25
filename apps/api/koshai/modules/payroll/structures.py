"""Pay components, effective-dated salary assignments and the CTC modeller."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any

from koshai.core.clock import today_ist
from koshai.core.db import Tx
from koshai.core.deps import Principal
from koshai.core.errors import Conflict, Invalid, NotFound
from koshai.modules.ledger import service as ledger
from koshai.modules.payroll import common
from koshai.modules.payroll.engine.ctc import CtcProposal, ProposedLine, model_ctc
from koshai.modules.payroll.rules import GRATUITY, RuleLoader
from koshai.modules.payroll.schemas import ComponentIn, ComponentPatch, CtcModelIn, SalaryIn

# --- components ---------------------------------------------------------------------------------


async def list_components(tx: Tx, p: Principal) -> dict[str, Any]:
    if not p.is_auditor:
        await common.ensure_components(tx)
    rows = await tx.fetch_all(
        "SELECT * FROM pay_components WHERE org_id = app.current_org() ORDER BY is_system DESC, kind DESC, code")
    return {"items": rows, "total": len(rows)}


async def create_component(tx: Tx, p: Principal, body: ComponentIn) -> dict[str, Any]:
    await common.ensure_components(tx)
    if body.ledger_account:
        await ledger.resolve_accounts(tx, {body.ledger_account})
    if await tx.fetch_val("SELECT 1 FROM pay_components WHERE org_id = app.current_org() AND code = %(c)s",
                          {"c": body.code}):
        raise Conflict(f"A pay component with code {body.code} already exists.")
    row = await tx.fetch_one(
        "INSERT INTO pay_components (org_id, code, name, kind, is_wage, counts_in_remuneration, taxable, prorated, "
        " recurring, cap_priority, ledger_account, created_by) "
        "VALUES (app.current_org(), %(code)s, %(name)s, %(kind)s, %(w)s, %(c)s, %(t)s, %(p)s, %(r)s, %(cp)s, %(acc)s, %(u)s) "
        "RETURNING *",
        {"code": body.code, "name": body.name, "kind": body.kind, "w": body.is_wage,
         "c": body.counts_in_remuneration, "t": body.taxable, "p": body.prorated, "r": body.recurring,
         "cp": body.cap_priority, "acc": body.ledger_account, "u": p.user_id})
    assert row is not None
    await tx.audit("payroll.component_created", "pay_component", row["id"],
                   {"code": body.code, "kind": body.kind, "is_wage": body.is_wage, "taxable": body.taxable})
    return row


async def update_component(tx: Tx, p: Principal, component_id: uuid.UUID, body: ComponentPatch) -> dict[str, Any]:
    current = await tx.fetch_one(
        "SELECT * FROM pay_components WHERE org_id = app.current_org() AND id = %(i)s FOR UPDATE", {"i": component_id})
    if current is None:
        raise NotFound("Pay component not found.")
    changes = body.model_dump(exclude_unset=True)
    if not changes:
        return current
    statutory_flags = {"is_wage", "counts_in_remuneration", "taxable", "prorated"} & changes.keys()
    if statutory_flags:
        # The nature of a component must not shift under payslips that are awaiting payout.
        locked = await tx.fetch_val(
            "SELECT 1 FROM payroll_runs r WHERE r.org_id = app.current_org() AND r.status IN ('submitted', 'approved', 'posted') LIMIT 1")
        if locked:
            raise Conflict("A payroll run is awaiting payout; component flags cannot change until it is paid.",
                           code="payroll_locked")
    if changes.get("is_wage") and current["kind"] == "deduction":
        raise Invalid("A deduction cannot be a wage component.")
    if changes.get("ledger_account"):
        await ledger.resolve_accounts(tx, {changes["ledger_account"]})
    merged = {**current, **changes}
    row = await tx.fetch_one(
        "UPDATE pay_components SET name = %(name)s, is_wage = %(is_wage)s, "
        " counts_in_remuneration = %(counts_in_remuneration)s, taxable = %(taxable)s, prorated = %(prorated)s, "
        " cap_priority = %(cap_priority)s, ledger_account = nullif(%(ledger_account)s, ''), active = %(active)s "
        "WHERE org_id = app.current_org() AND id = %(id)s RETURNING *",
        {k: merged[k] for k in ("name", "is_wage", "counts_in_remuneration", "taxable", "prorated", "cap_priority",
                                "ledger_account", "active", "id")})
    assert row is not None
    await tx.audit("payroll.component_updated", "pay_component", component_id,
                   {"code": current["code"], "changed": sorted(changes)})
    return row


# --- salary assignments ---------------------------------------------------------------------------


async def _assignment(tx: Tx, assignment_id: uuid.UUID) -> dict[str, Any]:
    row = await tx.fetch_one("SELECT * FROM salary_assignments WHERE org_id = app.current_org() AND id = %(i)s",
                             {"i": assignment_id})
    assert row is not None
    row["lines"] = await tx.fetch_all(
        "SELECT c.code AS component_code, c.name, c.is_wage, c.taxable, c.prorated, l.monthly_minor "
        "FROM salary_assignment_lines l JOIN pay_components c ON c.org_id = l.org_id AND c.id = l.component_id "
        "WHERE l.org_id = app.current_org() AND l.assignment_id = %(i)s ORDER BY l.position, c.code", {"i": assignment_id})
    return row


async def salary_history(tx: Tx, p: Principal, employee_id: uuid.UUID) -> dict[str, Any]:
    await common.get_employee(tx, p, employee_id)
    ids = await tx.fetch_all(
        "SELECT id FROM salary_assignments WHERE org_id = app.current_org() AND employee_id = %(e)s "
        "ORDER BY effective_from DESC", {"e": employee_id})
    items = [await _assignment(tx, r["id"]) for r in ids]
    today = today_ist()
    current = next((a for a in items if a["effective_from"] <= today), None)
    return {"items": items, "total": len(items), "current_id": current["id"] if current else None}


async def assign_salary(tx: Tx, p: Principal, employee_id: uuid.UUID, body: SalaryIn) -> dict[str, Any]:
    await common.ensure_components(tx)
    employee = await common.get_employee(tx, p, employee_id, for_update=True)
    await common.assert_unlocked(tx, employee_id)
    if body.effective_from < employee["joining_date"]:
        raise Invalid("A salary cannot take effect before the joining date.")
    if employee["exit_date"] and body.effective_from > employee["exit_date"]:
        raise Invalid("A salary cannot take effect after the last working day.")
    if await tx.fetch_val(
            "SELECT 1 FROM salary_assignments WHERE org_id = app.current_org() AND employee_id = %(e)s "
            "AND effective_from = %(d)s", {"e": employee_id, "d": body.effective_from}):
        raise Conflict("A salary revision already takes effect on that date. Revisions are never overwritten; "
                       "use a different effective date.", code="salary_revision_exists")
    components = {r["code"]: r for r in await tx.fetch_all(
        "SELECT * FROM pay_components WHERE org_id = app.current_org() AND code = ANY (%(c)s)",
        {"c": [x.component_code for x in body.lines]})}
    for line in body.lines:
        component = components.get(line.component_code)
        if component is None or not component["active"]:
            raise Invalid(f"Unknown or inactive pay component {line.component_code}.", code="unknown_component")
        if component["kind"] != "earning" or not component["recurring"]:
            raise Invalid(f"{line.component_code} is not a recurring earning; enter it on the payroll run instead.",
                          code="component_not_recurring")
    gross = sum(x.monthly_minor for x in body.lines)
    if gross <= 0:
        raise Invalid("A salary structure needs at least one non-zero component.")
    row = await tx.fetch_one(
        "INSERT INTO salary_assignments (org_id, employee_id, effective_from, annual_ctc_minor, monthly_gross_minor, "
        " reason, created_by) VALUES (app.current_org(), %(e)s, %(d)s, %(ctc)s, %(g)s, %(r)s, %(u)s) RETURNING id",
        {"e": employee_id, "d": body.effective_from, "ctc": body.annual_ctc_minor, "g": gross, "r": body.reason,
         "u": p.user_id})
    assert row is not None
    for position, line in enumerate(body.lines):
        await tx.execute(
            "INSERT INTO salary_assignment_lines (org_id, assignment_id, component_id, monthly_minor, position) "
            "VALUES (app.current_org(), %(a)s, %(c)s, %(m)s, %(p)s)",
            {"a": row["id"], "c": components[line.component_code]["id"], "m": line.monthly_minor, "p": position})
    retroactive = bool(await tx.fetch_val(
        "SELECT 1 FROM payslips WHERE org_id = app.current_org() AND employee_id = %(e)s AND finalised_at IS NOT NULL "
        "AND kind = 'regular' AND period_end >= %(d)s LIMIT 1", {"e": employee_id, "d": body.effective_from}))
    await tx.audit("payroll.salary_assigned", "employee", employee_id,
                   {"assignment_id": str(row["id"]), "effective_from": body.effective_from.isoformat(),
                    "monthly_gross_minor": gross, "annual_ctc_minor": body.annual_ctc_minor,
                    "retroactive": retroactive, "components": [x.component_code for x in body.lines]})
    out = await _assignment(tx, row["id"])
    out["retroactive"] = retroactive
    out["note"] = ("This revision reaches back into months that are already paid. The difference will be paid as "
                   "arrears in the next regular payroll run; the original payslips are not changed."
                   if retroactive else None)
    return out


async def delete_assignment(tx: Tx, p: Principal, employee_id: uuid.UUID, assignment_id: uuid.UUID) -> None:
    await common.get_employee(tx, p, employee_id, for_update=True)
    await common.assert_unlocked(tx, employee_id)
    row = await tx.fetch_one(
        "SELECT * FROM salary_assignments WHERE org_id = app.current_org() AND id = %(i)s AND employee_id = %(e)s "
        "FOR UPDATE", {"i": assignment_id, "e": employee_id})
    if row is None:
        raise NotFound("Salary revision not found.")
    used = await tx.fetch_val(
        "SELECT 1 FROM payslips WHERE org_id = app.current_org() AND employee_id = %(e)s AND finalised_at IS NOT NULL "
        "AND period_end >= %(d)s LIMIT 1", {"e": employee_id, "d": row["effective_from"]})
    if used:
        raise Conflict("This revision has already been used on a finalised payslip. Add a new revision instead.",
                       code="salary_revision_in_use")
    await tx.execute("DELETE FROM salary_assignments WHERE org_id = app.current_org() AND id = %(i)s", {"i": assignment_id})
    await tx.audit("payroll.salary_revision_deleted", "employee", employee_id,
                   {"assignment_id": str(assignment_id), "effective_from": row["effective_from"].isoformat()})


# --- CTC modeller -----------------------------------------------------------------------------------


async def model_ctc_on(tx: Tx, proposal: CtcProposal, *, on: date, state: str) -> dict[str, Any]:
    """Load the rules in force on ``on`` in ``state`` and run the pure modeller (``engine.ctc.model_ctc``)."""
    loader = RuleLoader(tx)
    rules = await loader.rule_set(on=on, state=state, tax_option=proposal.tax_option, pf=proposal.pf_applicable,
                                  esi=proposal.esi_applicable, pt=proposal.pt_applicable, lwf=proposal.lwf_applicable)
    return model_ctc(proposal, rules)


async def model_ctc_request(tx: Tx, p: Principal, body: CtcModelIn) -> dict[str, Any]:
    known = await common.components_by_code(tx)
    lines: list[ProposedLine] = []
    for item in body.lines:
        base = known.get(item.code)
        if base is None and (item.is_wage is None or item.label is None):
            raise Invalid(f"{item.code} is not a known pay component; give its label and flags to model it.",
                          code="unknown_component")
        lines.append(ProposedLine(
            code=item.code, label=item.label or (base.label if base else item.code), monthly_minor=item.monthly_minor,
            is_wage=item.is_wage if item.is_wage is not None else bool(base and base.is_wage),
            counts_in_remuneration=item.counts_in_remuneration if item.counts_in_remuneration is not None
            else (base.counts_in_remuneration if base else True),
            taxable=item.taxable if item.taxable is not None else (base.taxable if base else True)))
    loader = RuleLoader(tx)

    async def run(on: date) -> dict[str, Any]:
        proposal = CtcProposal(
            lines=tuple(lines), month=on, employment_type=body.employment_type, gender=body.gender,
            pf_applicable=body.pf_applicable, pf_wage_basis=body.pf_wage_basis, eps_member=body.eps_member,
            vpf_rate_bps=body.vpf_rate_bps, esi_applicable=body.esi_applicable, pt_applicable=body.pt_applicable,
            lwf_applicable=body.lwf_applicable,
            gratuity_applicable=body.employment_type in (await loader.view(GRATUITY, on=on)).req("covered_employment_types"),
            tax_option=body.tax_option or await loader.default_tax_option(on),
            declared_deductions_minor=body.declared_deductions_minor)
        return await model_ctc_on(tx, proposal, on=on, state=body.state)

    on = body.on or today_ist()
    out = await run(on)
    if body.compare_on is not None:
        other = await run(body.compare_on)
        out["comparison"] = {
            "on": body.compare_on.isoformat(), "model": other,
            "difference": {
                "statutory_wages_minor": out["wages"]["statutory_wages_minor"] - other["wages"]["statutory_wages_minor"],
                "add_back_minor": out["wages"]["add_back_minor"] - other["wages"]["add_back_minor"],
                "monthly_net_minor": out["month"]["net_minor"] - other["month"]["net_minor"],
                "monthly_employer_statutory_cost_minor": out["month"]["employer_statutory_cost"]["total_minor"]
                - other["month"]["employer_statutory_cost"]["total_minor"],
                "annual_cost_to_company_minor": out["annual"]["cost_to_company_minor"] - other["annual"]["cost_to_company_minor"],
            }}
    return out
