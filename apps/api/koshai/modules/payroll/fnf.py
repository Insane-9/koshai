"""Full-and-final settlement workflow: computed → submitted → approved (journal posted) → paid.

A dispute **hold** can be placed at any point before payout; while it stands the settlement can
be neither submitted, approved nor paid (the database refuses the transition as well).
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import replace
from datetime import date
from fractions import Fraction
from typing import Any

from koshai.core import jsonio
from koshai.core.clock import today_ist
from koshai.core.db import J, Tx
from koshai.core.deps import Principal
from koshai.core.errors import Conflict, Invalid, NotFound
from koshai.core.money import format_inr
from koshai.modules.approvals import engine as approvals
from koshai.modules.approvals.engine import Submission
from koshai.modules.ledger import service as ledger
from koshai.modules.payroll import common, journal, runs
from koshai.modules.payroll.adjustments import PayPeriod
from koshai.modules.payroll.employees import require_fresh_step_up
from koshai.modules.payroll.engine.fnf import FnfInput, compute_fnf
from koshai.modules.payroll.engine.payslip import PayslipInput
from koshai.modules.payroll.engine.proration import month_bounds
from koshai.modules.payroll.rules import RuleLoader
from koshai.modules.payroll.schemas import FnfIn, PayIn

_TERMINAL_COMPONENTS = ("LEAVE_ENCASHMENT", "NOTICE_PAY", "NOTICE_RECOVERY", "GRATUITY")


async def settings(tx: Tx, p: Principal) -> dict[str, Any]:
    """Workspace conventions for leave encashment and notice pay (company policy, not statute)."""
    if p.is_auditor:  # read-only role: show what exists, create nothing
        row = await tx.fetch_one("SELECT * FROM payroll_settings WHERE org_id = app.current_org()")
        return row or {"configured": False}
    return await _conventions(tx)


async def save_settings(tx: Tx, p: Principal, values: dict[str, Any]) -> dict[str, Any]:
    row = await tx.fetch_one(
        "INSERT INTO payroll_settings (org_id, leave_encashment_divisor_days, notice_pay_divisor_days, notice_pay_basis, "
        " updated_by) VALUES (app.current_org(), %(l)s, %(n)s, %(b)s, %(u)s) "
        "ON CONFLICT (org_id) DO UPDATE SET leave_encashment_divisor_days = EXCLUDED.leave_encashment_divisor_days, "
        " notice_pay_divisor_days = EXCLUDED.notice_pay_divisor_days, notice_pay_basis = EXCLUDED.notice_pay_basis, "
        " updated_by = EXCLUDED.updated_by, updated_at = now() RETURNING *",
        {"l": values["leave_encashment_divisor_days"], "n": values["notice_pay_divisor_days"],
         "b": values["notice_pay_basis"], "u": p.user_id})
    assert row is not None
    await tx.audit("payroll.settings_updated", "payroll_settings", None, values)
    return row


async def _conventions(tx: Tx) -> dict[str, Any]:
    await tx.execute("INSERT INTO payroll_settings (org_id) VALUES (app.current_org()) ON CONFLICT (org_id) DO NOTHING")
    row = await tx.fetch_one("SELECT * FROM payroll_settings WHERE org_id = app.current_org()")
    assert row is not None
    return row


def _fingerprint(result: dict[str, Any]) -> str:
    document = {k: result[k] for k in ("earnings", "deductions", "employer_contributions", "totals", "adjustments")}
    return hashlib.sha256(jsonio.dumps(document, sort_keys=True, default=str)).hexdigest()


async def _compute(tx: Tx, p: Principal, employee: dict[str, Any], body: FnfIn,
                   settlement_id: uuid.UUID | None) -> dict[str, Any]:
    await common.ensure_components(tx)
    last_day = body.last_working_day
    if last_day < employee["joining_date"]:
        raise Invalid("The last working day is before the joining date.")
    period_start = month_bounds(last_day)[0]
    components = await common.components_by_code(tx)
    conventions = await _conventions(tx)
    loader = RuleLoader(tx)
    segments = await common.segments_for(tx, employee["id"], upto=last_day)
    if not segments:
        raise Conflict("This employee has no salary structure; a settlement cannot be computed.",
                       code="no_salary_structure")
    state = await common.state_on(tx, employee, last_day)
    tax, year_start = await runs._tax_context(tx, loader, employee["id"], last_day)
    rules = await loader.rule_set(
        on=last_day, state=state, tax_option=tax.option, pf=employee["pf_applicable"], esi=employee["esi_applicable"],
        pt=employee["pt_applicable"], lwf=employee["lwf_applicable"], settlement=True,
        leave_exemption=body.leave_exempt_minor > 0)
    warnings: list[str] = []
    lop = Fraction(body.lop_days)
    already_paid = await tx.fetch_val(
        "SELECT number FROM payslips WHERE org_id = app.current_org() AND employee_id = %(e)s AND kind = 'regular' "
        "AND finalised_at IS NOT NULL AND period_start = %(s)s", {"e": employee["id"], "s": period_start})
    if already_paid:
        # The month's salary went out in the regular run: the settlement covers terminal dues only.
        active_from = max(period_start, employee["joining_date"])
        lop = Fraction((last_day - active_from).days + 1)
        warnings.append(f"Salary for {period_start:%B %Y} was already paid on payslip {already_paid}; this settlement "
                        "covers terminal dues only. Recover any pay for days after the last working day separately.")
    unpaid = await tx.fetch_val(
        "WITH paid AS (SELECT period_start FROM payslips WHERE org_id = app.current_org() AND employee_id = %(e)s "
        "              AND kind = 'regular' AND finalised_at IS NOT NULL) "
        "SELECT count(*) FROM generate_series((SELECT min(period_start) FROM paid)::timestamp, "
        "                                     %(to)s::date - interval '1 month', interval '1 month') m "
        "WHERE m::date NOT IN (SELECT period_start FROM paid)", {"to": period_start, "e": employee["id"]})
    if unpaid:
        warnings.append(f"{unpaid} earlier month(s) have no finalised payslip; they are not part of this settlement.")
    period = PayPeriod(start=period_start, end=last_day, pay_date=last_day, kind="fnf", entity_id=employee["entity_id"],
                       fnf_settlement_id=settlement_id)
    facts = common.facts(employee, state=state, exit_date=last_day, exit_reason=body.exit_reason)
    if already_paid:  # professional tax and welfare fund were deducted on the month's regular payslip
        facts = replace(facts, pt_applicable=False, lwf_applicable=False)
    payslip_input = PayslipInput(
        kind="fnf", period_start=period_start, period_end=last_day, employee=facts,
        segments=segments, tax=tax, lop_days=lop,
        one_time=runs._one_time([x.model_dump() for x in body.one_time], components),
        adjustments=await runs.provider_adjustments(tx, employee, period),
        carry_forwards=await runs.open_carry_forwards(tx, employee["id"]),
        esi_prior_covered=employee["esi_applicable"] and await runs._esi_prior_covered(tx, loader, employee["id"], last_day),
        gratuity_accrual=False)
    result = compute_fnf(FnfInput(
        payslip=payslip_input, components={c: components[c] for c in _TERMINAL_COMPONENTS},
        leave_encashment_days=Fraction(body.leave_encashment_days),
        leave_divisor_days=conventions["leave_encashment_divisor_days"], leave_exempt_minor=body.leave_exempt_minor,
        notice_pay_days=Fraction(body.notice_pay_days), notice_recovery_days=Fraction(body.notice_recovery_days),
        notice_divisor_days=conventions["notice_pay_divisor_days"], notice_basis=conventions["notice_pay_basis"],
        gratuity_forfeited=body.gratuity_forfeited,
        gratuity_covered=employee["employment_type"] in rules.get("gratuity").req("covered_employment_types")), rules)
    result["warnings"] = [*warnings, *result["warnings"]]
    result["meta"] = {"state": state, "tax_year_start": year_start.isoformat(), "period_start": period_start.isoformat(),
                      "conventions": {k: conventions[k] for k in ("leave_encashment_divisor_days",
                                                                  "notice_pay_divisor_days", "notice_pay_basis")}}
    result["fingerprint"] = _fingerprint(result)
    return result


def _public(row: dict[str, Any], *, full: bool = True) -> dict[str, Any]:
    out = dict(row)
    result = out.pop("result") or {}
    if full:
        out.update({k: result.get(k) for k in ("earnings", "deductions", "employer_contributions", "totals", "gratuity",
                                               "minimum_wage_check", "adjustments", "statutory", "warnings", "trace",
                                               "citations", "attendance")})
    else:
        out.pop("inputs", None)
    return out


async def _get(tx: Tx, p: Principal, settlement_id: uuid.UUID, *, for_update: bool = False) -> dict[str, Any]:
    row = await tx.fetch_one(
        "SELECT * FROM fnf_settlements WHERE org_id = app.current_org() AND id = %(i)s FOR UPDATE" if for_update
        else "SELECT * FROM fnf_settlements WHERE org_id = app.current_org() AND id = %(i)s", {"i": settlement_id})
    if row is None or not common.entity_visible(p, row["entity_id"]):
        raise NotFound("Settlement not found.")
    return row


async def detail(tx: Tx, p: Principal, settlement_id: uuid.UUID) -> dict[str, Any]:
    row = await _get(tx, p, settlement_id)
    out = _public(row)
    employee = await tx.fetch_one(
        "SELECT employee_code, full_name, employment_type, joining_date FROM employees "
        "WHERE org_id = app.current_org() AND id = %(e)s", {"e": row["employee_id"]})
    out["employee"] = employee
    out["payslip_id"] = await tx.fetch_val(
        "SELECT id FROM payslips WHERE org_id = app.current_org() AND fnf_settlement_id = %(i)s", {"i": settlement_id})
    return out


async def list_settlements(tx: Tx, p: Principal, *, status: str | None, limit: int, offset: int) -> dict[str, Any]:
    rows = await tx.fetch_all(
        "SELECT f.*, e.employee_code, e.full_name, count(*) OVER () AS total FROM fnf_settlements f "
        "JOIN employees e ON e.org_id = f.org_id AND e.id = f.employee_id "
        "WHERE f.org_id = app.current_org() AND (%(scope)s::uuid[] IS NULL OR f.entity_id = ANY (%(scope)s)) "
        "AND (%(status)s::text IS NULL OR f.status = %(status)s) ORDER BY f.created_at DESC LIMIT %(l)s OFFSET %(o)s",
        {"scope": list(p.entity_scope) if p.entity_scope is not None else None, "status": status, "l": limit, "o": offset})
    total = rows[0]["total"] if rows else 0
    items = []
    for row in rows:
        row.pop("total", None)
        items.append(_public(row, full=False))
    return {"items": items, "total": total}


async def preview(tx: Tx, p: Principal, body: FnfIn) -> dict[str, Any]:
    """The calculator on its own: nothing is stored."""
    employee = await common.get_employee(tx, p, body.employee_id)
    result = await _compute(tx, p, employee, body, None)
    return {k: v for k, v in result.items() if k not in ("columns", "meta")}


def _columns(result: dict[str, Any]) -> dict[str, Any]:
    totals = result["totals"]
    return {"gross": totals["gross_minor"], "te": totals["total_earnings_minor"], "td": totals["total_deductions_minor"],
            "net": totals["net_minor"], "grat": int(result["gratuity"]["amount_minor"]),
            "rec": int(result["recoverable_from_employee_minor"]), "unv": result["unverified_rules"]}


async def create(tx: Tx, p: Principal, body: FnfIn) -> dict[str, Any]:
    employee = await common.get_employee(tx, p, body.employee_id, for_update=True)
    if await tx.fetch_val(
            "SELECT 1 FROM fnf_settlements WHERE org_id = app.current_org() AND employee_id = %(e)s AND status <> 'cancelled'",
            {"e": employee["id"]}):
        raise Conflict("This employee already has a settlement.", code="settlement_exists")
    later = await tx.fetch_val(
        "SELECT max(period_end) FROM payslips WHERE org_id = app.current_org() AND employee_id = %(e)s "
        "AND finalised_at IS NOT NULL AND kind = 'regular'", {"e": employee["id"]})
    if later is not None and later > month_bounds(body.last_working_day)[1]:
        raise Conflict(f"Payroll is already finalised up to {later.isoformat()}, after the last working day.",
                       code="paid_beyond_exit")
    settlement_id = uuid.uuid4()
    result = await _compute(tx, p, employee, body, settlement_id)
    result["meta"]["exit_before"] = {"date": employee["exit_date"].isoformat() if employee["exit_date"] else None,
                                     "reason": employee["exit_reason"]}
    await tx.execute(
        "UPDATE employees SET exit_date = %(d)s, exit_reason = %(r)s WHERE org_id = app.current_org() AND id = %(e)s",
        {"d": body.last_working_day, "r": body.exit_reason, "e": employee["id"]})
    await tx.execute(
        "INSERT INTO fnf_settlements (id, org_id, entity_id, employee_id, last_working_day, exit_reason, period_start, "
        " inputs, result, gross_minor, total_earnings_minor, total_deductions_minor, net_minor, gratuity_minor, "
        " recoverable_minor, unverified_rules, created_by) "
        "VALUES (%(i)s, app.current_org(), %(entity)s, %(e)s, %(lwd)s, %(reason)s, %(ps)s, %(inputs)s, %(result)s, "
        " %(gross)s, %(te)s, %(td)s, %(net)s, %(grat)s, %(rec)s, %(unv)s, %(u)s)",
        {"i": settlement_id, "entity": employee["entity_id"], "e": employee["id"], "lwd": body.last_working_day,
         "reason": body.exit_reason, "ps": result["meta"]["period_start"], "inputs": J(body.model_dump(mode="json")),
         "result": J(result), **_columns(result), "u": p.user_id})
    await tx.audit("payroll.fnf_created", "fnf_settlement", settlement_id,
                   {"employee_code": employee["employee_code"], "last_working_day": body.last_working_day.isoformat(),
                    "exit_reason": body.exit_reason, "net_minor": result["totals"]["net_minor"],
                    "gratuity_minor": int(result["gratuity"]["amount_minor"]),
                    "gratuity_basis": result["gratuity"].get("basis")})
    return await detail(tx, p, settlement_id)


async def recompute(tx: Tx, p: Principal, settlement_id: uuid.UUID, body: FnfIn) -> dict[str, Any]:
    row = await _get(tx, p, settlement_id, for_update=True)
    if row["status"] != "computed":
        raise Conflict(f"This settlement is {row['status']}; it can no longer be recomputed.", code="settlement_locked")
    if body.employee_id != row["employee_id"]:
        raise Invalid("A settlement cannot be moved to another employee.")
    employee = await common.get_employee(tx, p, row["employee_id"], for_update=True)
    result = await _compute(tx, p, employee, body, settlement_id)
    result["meta"]["exit_before"] = row["result"]["meta"].get("exit_before")
    await tx.execute(
        "UPDATE employees SET exit_date = %(d)s, exit_reason = %(r)s WHERE org_id = app.current_org() AND id = %(e)s",
        {"d": body.last_working_day, "r": body.exit_reason, "e": employee["id"]})
    await tx.execute(
        "UPDATE fnf_settlements SET last_working_day = %(lwd)s, exit_reason = %(reason)s, period_start = %(ps)s, "
        " inputs = %(inputs)s, result = %(result)s, gross_minor = %(gross)s, total_earnings_minor = %(te)s, "
        " total_deductions_minor = %(td)s, net_minor = %(net)s, gratuity_minor = %(grat)s, recoverable_minor = %(rec)s, "
        " unverified_rules = %(unv)s, computed_at = now() WHERE org_id = app.current_org() AND id = %(i)s",
        {"i": settlement_id, "lwd": body.last_working_day, "reason": body.exit_reason,
         "ps": result["meta"]["period_start"], "inputs": J(body.model_dump(mode="json")), "result": J(result),
         **_columns(result)})
    await tx.audit("payroll.fnf_recomputed", "fnf_settlement", settlement_id,
                   {"net_minor": result["totals"]["net_minor"], "gratuity_minor": int(result["gratuity"]["amount_minor"])})
    return await detail(tx, p, settlement_id)


async def hold(tx: Tx, p: Principal, settlement_id: uuid.UUID, reason: str) -> dict[str, Any]:
    row = await _get(tx, p, settlement_id, for_update=True)
    if row["status"] in ("paid", "cancelled"):
        raise Conflict(f"This settlement is already {row['status']}.", code="settlement_closed")
    await tx.execute(
        "UPDATE fnf_settlements SET on_hold = true, hold_reason = %(r)s, held_by = %(u)s, held_at = now() "
        "WHERE org_id = app.current_org() AND id = %(i)s", {"r": reason, "u": p.user_id, "i": settlement_id})
    await tx.audit("payroll.fnf_held", "fnf_settlement", settlement_id, {"reason": reason, "status": row["status"]})
    return await detail(tx, p, settlement_id)


async def release(tx: Tx, p: Principal, settlement_id: uuid.UUID, reason: str) -> dict[str, Any]:
    row = await _get(tx, p, settlement_id, for_update=True)
    if not row["on_hold"]:
        raise Conflict("This settlement is not on hold.", code="not_on_hold")
    await tx.execute(
        "UPDATE fnf_settlements SET on_hold = false WHERE org_id = app.current_org() AND id = %(i)s", {"i": settlement_id})
    await tx.audit("payroll.fnf_hold_released", "fnf_settlement", settlement_id,
                   {"reason": reason, "held_reason": row["hold_reason"]})
    return await detail(tx, p, settlement_id)


def _snapshot(row: dict[str, Any]) -> dict[str, Any]:
    return {"settlement_id": str(row["id"]), "employee_id": str(row["employee_id"]),
            "last_working_day": row["last_working_day"].isoformat(), "exit_reason": row["exit_reason"],
            "fingerprint": row["result"]["fingerprint"], "net_minor": row["net_minor"],
            "gratuity_minor": row["gratuity_minor"]}


def _assert_not_held(row: dict[str, Any]) -> None:
    if row["on_hold"]:
        raise Conflict("This settlement is on hold pending a dispute. Release the hold before it can move forward.",
                       code="settlement_on_hold", details={"reason": row["hold_reason"]})


async def submit(tx: Tx, p: Principal, settlement_id: uuid.UUID) -> dict[str, Any]:
    row = await _get(tx, p, settlement_id, for_update=True)
    if row["status"] != "computed":
        raise Conflict(f"This settlement is already {row['status']}.", code="settlement_not_computed")
    _assert_not_held(row)
    check = row["result"]["minimum_wage_check"]
    if not check["ok"]:
        raise Conflict("The employee's monthly pay is below the minimum-wage reference on file. Correct the pay "
                       "before settling.", code="below_minimum_wage", details=check)
    employee = await common.get_employee(tx, p, row["employee_id"], for_update=True)
    fresh = await _compute(tx, p, employee, FnfIn.model_validate(row["inputs"]), settlement_id)
    if fresh["fingerprint"] != row["result"]["fingerprint"]:
        raise Conflict("Pay data, adjustments or statutory rules changed after this settlement was computed. "
                       "Recompute it before submitting.", code="settlement_stale")
    row = await tx.fetch_one(
        "UPDATE fnf_settlements SET status = 'submitted', submitted_by = %(u)s, submitted_at = now() "
        "WHERE org_id = app.current_org() AND id = %(i)s RETURNING *", {"u": p.user_id, "i": settlement_id})
    assert row is not None
    request = await approvals.submit(tx, p, Submission(
        subject_type="fnf_settlement", subject_id=settlement_id,
        title=f"Full & final · {employee['full_name']} ({employee['employee_code']}) · net {format_inr(row['net_minor'])}",
        amount_minor=row["total_earnings_minor"], entity_id=row["entity_id"], cost_center_id=employee["cost_center_id"],
        summary={"employee_code": employee["employee_code"], "last_working_day": row["last_working_day"].isoformat(),
                 "exit_reason": row["exit_reason"], "net_minor": row["net_minor"], "gratuity_minor": row["gratuity_minor"],
                 "recoverable_minor": row["recoverable_minor"], "unverified_rules": row["unverified_rules"]},
        payload=_snapshot(row)))
    await tx.execute(
        "UPDATE fnf_settlements SET approval_request_id = %(r)s WHERE org_id = app.current_org() AND id = %(i)s "
        "AND approval_request_id IS DISTINCT FROM %(r)s", {"r": request["id"], "i": settlement_id})
    await tx.audit("payroll.fnf_submitted", "fnf_settlement", settlement_id,
                   {"request_id": str(request["id"]), "net_minor": row["net_minor"], "resolution": request["resolution"]})
    return await detail(tx, p, settlement_id)


@approvals.on_approved("fnf_settlement")
async def _approved(tx: Tx, request: dict[str, Any], actor: Principal | None) -> None:
    require_fresh_step_up(actor)
    row = await tx.fetch_one(
        "SELECT * FROM fnf_settlements WHERE org_id = app.current_org() AND id = %(i)s FOR UPDATE",
        {"i": request["subject_id"]})
    if row is None or row["status"] != "submitted":
        raise Conflict("This settlement is not awaiting approval.", code="settlement_not_submitted")
    _assert_not_held(row)
    approvals.assert_unchanged(request, _snapshot(row))
    employee = await tx.fetch_one("SELECT * FROM employees WHERE org_id = app.current_org() AND id = %(e)s FOR UPDATE",
                                  {"e": row["employee_id"]})
    assert employee is not None
    result = row["result"]
    accrued = int(await tx.fetch_val(
        "SELECT coalesce(sum(gratuity_accrual_minor), 0) FROM payslips WHERE org_id = app.current_org() "
        "AND employee_id = %(e)s AND finalised_at IS NOT NULL", {"e": row["employee_id"]}) or 0)
    await tx.execute(
        "UPDATE fnf_settlements SET status = 'approved', approved_at = now(), approval_request_id = %(r)s "
        "WHERE org_id = app.current_org() AND id = %(i)s", {"r": request["id"], "i": row["id"]})
    payslip_id = await runs.store_payslip(
        tx, result=result, employee=employee, state=result["meta"]["state"], kind="fnf",
        number=f"FNF-{employee['employee_code']}", period_start=row["period_start"], period_end=row["last_working_day"],
        pay_date=row["last_working_day"], tax_year_start=date.fromisoformat(result["meta"]["tax_year_start"]),
        inputs={**row["inputs"], "lop_days": result["attendance"]["lop_days"]}, fnf_settlement_id=row["id"])
    slip = await tx.fetch_one("SELECT * FROM payslips WHERE org_id = app.current_org() AND id = %(i)s", {"i": payslip_id})
    assert slip is not None
    entry_id: uuid.UUID | None = None
    if slip["total_earnings_minor"] or slip["employer_contributions_minor"] or accrued:
        entry = journal.settlement_journal(row, slip, accrued_provision_minor=accrued, gratuity_minor=row["gratuity_minor"])
        entry_id = await ledger.post(tx, entry, approval_request_id=request["id"],
                                     allow_soft_closed=bool(actor and actor.can("ledger.periods.manage")))
        await tx.execute("UPDATE fnf_settlements SET journal_entry_id = %(e)s WHERE org_id = app.current_org() AND id = %(i)s",
                         {"e": entry_id, "i": row["id"]})
    await runs.finalise_payslips(tx, "settlement", row["id"], period_kind="fnf", journal_entry_id=entry_id)
    await tx.audit("payroll.fnf_approved", "fnf_settlement", row["id"],
                   {"request_id": str(request["id"]), "journal_entry_id": str(entry_id) if entry_id else None,
                    "net_minor": row["net_minor"], "gratuity_minor": row["gratuity_minor"],
                    "provision_released_minor": accrued})
    await tx.emit("payroll.fnf_approved", {"settlement_id": str(row["id"]), "employee_id": str(row["employee_id"]),
                                           "net_minor": row["net_minor"]})


@approvals.on_rejected("fnf_settlement")
async def _rejected(tx: Tx, request: dict[str, Any], actor: Principal | None) -> None:
    changed = await tx.execute(
        "UPDATE fnf_settlements SET status = 'computed' WHERE org_id = app.current_org() AND id = %(i)s AND status = 'submitted'",
        {"i": request["subject_id"]})
    if changed:
        await tx.audit("payroll.fnf_returned", "fnf_settlement", request["subject_id"],
                       {"request_id": str(request["id"]), "outcome": request["status"]})


async def pay(tx: Tx, p: Principal, settlement_id: uuid.UUID, body: PayIn) -> dict[str, Any]:
    row = await _get(tx, p, settlement_id, for_update=True)
    if row["status"] == "paid":
        return await detail(tx, p, settlement_id)
    if row["status"] != "approved":
        raise Conflict("Only an approved settlement can be paid.", code="settlement_not_approved")
    _assert_not_held(row)
    paid_on = body.paid_on or today_ist()
    entry_id = await runs.post_payment(
        tx, p, entity_id=row["entity_id"], paid_on=paid_on, net_minor=row["net_minor"], bank_account=body.bank_account,
        approval_request_id=row["approval_request_id"], narration="Full and final settlement payout",
        source_type="fnf_settlement", source_id=settlement_id)
    await tx.execute(
        "UPDATE fnf_settlements SET status = 'paid', paid_at = now(), payment_entry_id = %(e)s "
        "WHERE org_id = app.current_org() AND id = %(i)s", {"e": entry_id, "i": settlement_id})
    await tx.execute("UPDATE employees SET status = 'exited' WHERE org_id = app.current_org() AND id = %(e)s",
                     {"e": row["employee_id"]})
    await tx.audit("payroll.fnf_paid", "fnf_settlement", settlement_id,
                   {"payment_entry_id": str(entry_id) if entry_id else None, "net_minor": row["net_minor"],
                    "paid_on": paid_on.isoformat()})
    return await detail(tx, p, settlement_id)


async def cancel(tx: Tx, p: Principal, settlement_id: uuid.UUID, reason: str) -> dict[str, Any]:
    row = await _get(tx, p, settlement_id, for_update=True)
    if row["status"] in ("approved", "paid"):
        raise Conflict("An approved settlement cannot be cancelled; correct it with a reversal journal.",
                       code="settlement_locked")
    if row["status"] == "cancelled":
        return await detail(tx, p, settlement_id)
    if row["status"] == "submitted" and row["approval_request_id"]:
        await approvals.cancel(tx, p, row["approval_request_id"])
    await tx.execute(
        "UPDATE fnf_settlements SET status = 'cancelled', cancelled_at = now() WHERE org_id = app.current_org() AND id = %(i)s",
        {"i": settlement_id})
    # The leaving date came from this settlement. Left behind, it would drop the employee from later payroll runs.
    before = row["result"]["meta"].get("exit_before") or {"date": None, "reason": None}
    await tx.execute(
        "UPDATE employees SET exit_date = %(d)s, exit_reason = %(r)s WHERE org_id = app.current_org() AND id = %(e)s",
        {"d": before["date"], "r": before["reason"], "e": row["employee_id"]})
    await tx.audit("payroll.fnf_cancelled", "fnf_settlement", settlement_id, {"reason": reason, "was": row["status"]})
    return await detail(tx, p, settlement_id)
