"""Employees: identity and employment data, encrypted identifiers, bank changes under dual
control, effective-dated work location and tax-regime elections."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any

from koshai.core import statutory
from koshai.core.clock import today_ist
from koshai.core.container import Container, get_container
from koshai.core.db import J, Tx
from koshai.core.deps import Principal
from koshai.core.errors import Conflict, Forbidden, Invalid, StepUpRequired
from koshai.modules.approvals import engine as approvals
from koshai.modules.approvals.engine import Submission
from koshai.modules.ledger import service as ledger
from koshai.modules.payroll import common
from koshai.modules.payroll.engine import gratuity as gratuity_engine
from koshai.modules.payroll.rules import GRATUITY, TDS_ELECTION, TDS_SLABS, RuleLoader
from koshai.modules.payroll.schemas import BankChangeIn, EmployeeIn, EmployeePatch, LocationIn, TaxElectionIn

_SECRET_COLUMNS = ("pan_enc", "uan_enc", "bank_account_enc", "bank_ifsc_enc", "bank_account_bidx")
_MASK = "••••••"


def _masked(last4: str | None) -> str | None:
    return f"{_MASK}{last4}" if last4 else None


def public(row: dict[str, Any]) -> dict[str, Any]:
    """An employee as any payroll reader may see it: identifiers masked, ciphertext dropped."""
    out = {k: v for k, v in row.items() if k not in _SECRET_COLUMNS and not k.endswith("_last4")}
    out["pan_masked"] = _masked(row.get("pan_last4"))
    out["uan_masked"] = _masked(row.get("uan_last4"))
    out["bank_account_masked"] = _masked(row.get("bank_account_last4"))
    out["bank_ifsc_masked"] = _masked(row.get("bank_ifsc_last4"))
    out["has_bank_details"] = row.get("bank_account_enc") is not None
    return out


async def _check_links(tx: Tx, p: Principal, *, entity_id: uuid.UUID | None, cost_center_id: uuid.UUID | None,
                       user_id: uuid.UUID | None, employee_id: uuid.UUID | None = None) -> None:
    if entity_id is not None:
        ok = await tx.fetch_val("SELECT 1 FROM entities WHERE org_id = app.current_org() AND id = %(i)s AND status = 'active'",
                                {"i": entity_id})
        if not ok or not common.entity_visible(p, entity_id):
            raise Invalid("Unknown legal entity.", code="unknown_entity")
    if cost_center_id is not None and not await tx.fetch_val(
            "SELECT 1 FROM org_nodes WHERE org_id = app.current_org() AND id = %(i)s AND status = 'active'",
            {"i": cost_center_id}):
        raise Invalid("Unknown or inactive cost centre.", code="unknown_cost_center")
    if user_id is not None:
        if not await tx.fetch_val(
                "SELECT 1 FROM memberships WHERE org_id = app.current_org() AND user_id = %(u)s AND status = 'active'",
                {"u": user_id}):
            raise Invalid("That user is not an active member of this workspace.", code="unknown_member")
        if await tx.fetch_val(
                "SELECT 1 FROM employees WHERE org_id = app.current_org() AND user_id = %(u)s AND id IS DISTINCT FROM %(e)s",
                {"u": user_id, "e": employee_id}):
            raise Conflict("That member is already linked to another employee record.")


async def create_employee(c: Container, tx: Tx, p: Principal, body: EmployeeIn) -> dict[str, Any]:
    entity_id = body.entity_id or await ledger.default_entity_id(tx)
    await _check_links(tx, p, entity_id=entity_id, cost_center_id=body.cost_center_id, user_id=body.user_id)
    if await tx.fetch_val("SELECT 1 FROM employees WHERE org_id = app.current_org() AND employee_code = %(c)s",
                          {"c": body.employee_code}):
        raise Conflict(f"Employee code {body.employee_code} is already in use.")
    cipher = await c.keyring.cipher(tx)
    row = await tx.fetch_one(
        "INSERT INTO employees (org_id, entity_id, employee_code, full_name, work_email, user_id, gender, designation, "
        " cost_center_id, employment_type, joining_date, contract_end_date, work_state, pf_applicable, pf_wage_basis, "
        " eps_member, vpf_rate_bps, vpf_fixed_minor, esi_applicable, pt_applicable, lwf_applicable, "
        " pan_enc, pan_last4, uan_enc, uan_last4, created_by) "
        "VALUES (app.current_org(), %(entity)s, %(code)s, %(name)s, %(email)s, %(user)s, %(gender)s, %(desig)s, "
        " %(cc)s, %(type)s, %(doj)s, %(ced)s, %(state)s, %(pf)s, %(pfb)s, %(eps)s, %(vr)s, %(vf)s, %(esi)s, %(pt)s, "
        " %(lwf)s, %(pan)s, %(pan4)s, %(uan)s, %(uan4)s, %(by)s) RETURNING *",
        {"entity": entity_id, "code": body.employee_code, "name": body.full_name, "email": body.work_email,
         "user": body.user_id, "gender": body.gender, "desig": body.designation, "cc": body.cost_center_id,
         "type": body.employment_type, "doj": body.joining_date, "ced": body.contract_end_date,
         "state": body.work_state, "pf": body.pf_applicable, "pfb": body.pf_wage_basis, "eps": body.eps_member,
         "vr": body.vpf_rate_bps, "vf": body.vpf_fixed_minor, "esi": body.esi_applicable, "pt": body.pt_applicable,
         "lwf": body.lwf_applicable,
         "pan": cipher.encrypt("employees.pan", body.pan) if body.pan else None, "pan4": body.pan[-4:] if body.pan else None,
         "uan": cipher.encrypt("employees.uan", body.uan) if body.uan else None, "uan4": body.uan[-4:] if body.uan else None,
         "by": p.user_id})
    assert row is not None
    await tx.execute(
        "INSERT INTO employee_locations (org_id, employee_id, state_code, effective_from, note, created_by) "
        "VALUES (app.current_org(), %(e)s, %(s)s, %(d)s, 'Joining location', %(u)s)",
        {"e": row["id"], "s": body.work_state, "d": body.joining_date, "u": p.user_id})
    await tx.audit("payroll.employee_created", "employee", row["id"],
                   {"employee_code": body.employee_code, "employment_type": body.employment_type,
                    "work_state": body.work_state, "joining_date": body.joining_date.isoformat(),
                    "pan_on_file": body.pan is not None, "uan_on_file": body.uan is not None})
    return public(row)


async def list_employees(tx: Tx, p: Principal, *, q: str | None, status: str | None, entity_id: uuid.UUID | None,
                         limit: int, offset: int) -> dict[str, Any]:
    rows = await tx.fetch_all(
        "SELECT e.*, n.name AS cost_center_name, count(*) OVER () AS total, "
        "       (SELECT a.monthly_gross_minor FROM salary_assignments a WHERE a.org_id = e.org_id AND a.employee_id = e.id "
        "          AND a.effective_from <= (now() AT TIME ZONE 'Asia/Kolkata')::date ORDER BY a.effective_from DESC LIMIT 1) AS monthly_gross_minor "
        "FROM employees e LEFT JOIN org_nodes n ON n.org_id = e.org_id AND n.id = e.cost_center_id "
        "WHERE e.org_id = app.current_org() "
        "AND (%(scope)s::uuid[] IS NULL OR e.entity_id = ANY (%(scope)s)) "
        "AND (%(entity)s::uuid IS NULL OR e.entity_id = %(entity)s) "
        "AND (%(status)s::text IS NULL OR e.status = %(status)s) "
        "AND (%(q)s::text IS NULL OR e.full_name ILIKE '%%' || %(q)s || '%%' OR e.employee_code ILIKE '%%' || %(q)s || '%%') "
        "ORDER BY e.employee_code LIMIT %(l)s OFFSET %(o)s",
        {"scope": list(p.entity_scope) if p.entity_scope is not None else None, "entity": entity_id, "status": status,
         "q": (q or "").replace("%", "").replace("_", " ").strip() or None, "l": limit, "o": offset})
    total = rows[0]["total"] if rows else 0
    items = []
    for row in rows:
        row.pop("total", None)
        items.append(public(row))
    return {"items": items, "total": total}


async def get_employee_detail(tx: Tx, p: Principal, employee_id: uuid.UUID) -> dict[str, Any]:
    row = await common.get_employee(tx, p, employee_id)
    out = public(row)
    out["current_state"] = await common.state_on(tx, row, today_ist())
    out["payroll_locked"] = bool(await tx.fetch_val("SELECT app.employee_payroll_locked(%(e)s)", {"e": employee_id}))
    out["pending_bank_change"] = bool(await tx.fetch_val(
        "SELECT 1 FROM employee_bank_changes WHERE org_id = app.current_org() AND employee_id = %(e)s AND status = 'pending'",
        {"e": employee_id}))
    return out


_PAYROLL_LOCKED_FIELDS = frozenset({
    "employment_type", "contract_end_date", "exit_date", "exit_reason",
    "pf_applicable", "pf_wage_basis", "eps_member", "vpf_rate_bps", "vpf_fixed_minor",
    "esi_applicable", "pt_applicable", "lwf_applicable",
})


async def update_employee(c: Container, tx: Tx, p: Principal, employee_id: uuid.UUID, body: EmployeePatch) -> dict[str, Any]:
    current = await common.get_employee(tx, p, employee_id, for_update=True)
    changes = body.model_dump(exclude_unset=True)
    if not changes:
        return public(current)
    if changes.keys() & _PAYROLL_LOCKED_FIELDS:
        await common.assert_unlocked(tx, employee_id)
    await _check_links(tx, p, entity_id=None, cost_center_id=changes.get("cost_center_id"),
                       user_id=changes.get("user_id"), employee_id=employee_id)
    merged = {**current, **{k: v for k, v in changes.items() if k not in ("pan", "uan")}}
    if (merged["exit_date"] is None) != (merged["exit_reason"] is None):
        raise Invalid("Give the last working day and the exit reason together.")
    if merged["exit_date"] and merged["exit_date"] < merged["joining_date"]:
        raise Invalid("The last working day is before the joining date.")
    if merged["contract_end_date"] and merged["contract_end_date"] < merged["joining_date"]:
        raise Invalid("The contract end date is before the joining date.")
    if merged["employment_type"] == "fixed_term" and merged["contract_end_date"] is None:
        raise Invalid("A fixed-term employee needs a contract end date.")
    if merged["vpf_rate_bps"] and merged["vpf_fixed_minor"]:
        raise Invalid("Choose a voluntary PF rate or a fixed amount, not both.")
    if "exit_date" in changes and await tx.fetch_val(
            "SELECT 1 FROM fnf_settlements WHERE org_id = app.current_org() AND employee_id = %(e)s AND status <> 'cancelled'",
            {"e": employee_id}):
        raise Conflict("This employee has a settlement in progress; change the exit through the settlement.")
    cipher = await c.keyring.cipher(tx)
    for field in ("pan", "uan"):
        if changes.get(field):
            merged[f"{field}_enc"] = cipher.encrypt(f"employees.{field}", changes[field])
            merged[f"{field}_last4"] = changes[field][-4:]
    merged["status"] = "exited" if merged["exit_date"] and merged["exit_date"] < today_ist() else "active"
    columns = ("full_name", "work_email", "user_id", "gender", "designation", "cost_center_id", "employment_type",
               "contract_end_date", "exit_date", "exit_reason", "pf_applicable", "pf_wage_basis", "eps_member",
               "vpf_rate_bps", "vpf_fixed_minor", "esi_applicable", "pt_applicable", "lwf_applicable", "pan_enc",
               "pan_last4", "uan_enc", "uan_last4", "status")
    assignments = ", ".join(f"{col} = %({col})s" for col in columns)  # constant identifiers, parameterised values
    row = await tx.fetch_one(
        f"UPDATE employees SET {assignments} WHERE org_id = app.current_org() AND id = %(id)s RETURNING *",  # noqa: S608
        {**{col: merged[col] for col in columns}, "id": employee_id})
    assert row is not None
    detail = {k: (v.isoformat() if isinstance(v, date) else str(v) if isinstance(v, uuid.UUID) else v)
              for k, v in changes.items() if k not in ("pan", "uan")}
    await tx.audit("payroll.employee_updated", "employee", employee_id,
                   {"changed": sorted(changes), "values": detail,
                    "identifiers_replaced": sorted(k for k in ("pan", "uan") if changes.get(k))})
    return public(row)


# --- identifiers ------------------------------------------------------------------------------------


async def reveal(c: Container, tx: Tx, p: Principal, employee_id: uuid.UUID) -> dict[str, Any]:
    """Decrypted identifiers for one employee. Caller holds payroll.pii.read and a fresh step-up."""
    if p.is_auditor or p.api_key_id is not None:
        raise Forbidden("Employee identifiers can only be revealed to a signed-in member of the payroll team.")
    row = await common.get_employee(tx, p, employee_id)
    cipher = await c.keyring.cipher(tx)
    out = {"employee_id": row["id"], "employee_code": row["employee_code"],
           "pan": cipher.decrypt("employees.pan", row["pan_enc"]),
           "uan": cipher.decrypt("employees.uan", row["uan_enc"]),
           "bank_account": cipher.decrypt("employees.bank_account", row["bank_account_enc"]),
           "bank_ifsc": cipher.decrypt("employees.bank_ifsc", row["bank_ifsc_enc"]),
           "bank_name": row["bank_name"]}
    await tx.audit("payroll.pii_revealed", "employee", employee_id,
                   {"employee_code": row["employee_code"],
                    "fields": sorted(k for k in ("pan", "uan", "bank_account", "bank_ifsc") if out[k])})
    return out


# --- bank details: maker-checker --------------------------------------------------------------------


def _bank_snapshot(change: dict[str, Any]) -> dict[str, Any]:
    """What the approval is bound to. The blind index pins the exact account without revealing it."""
    return {"change_id": str(change["id"]), "employee_id": str(change["employee_id"]),
            "account_fingerprint": bytes(change["bank_account_bidx"]).hex(),
            "account_last4": change["bank_account_last4"], "ifsc_last4": change["bank_ifsc_last4"]}


def _public_change(row: dict[str, Any]) -> dict[str, Any]:
    return {"id": row["id"], "employee_id": row["employee_id"], "status": row["status"],
            "bank_account_masked": _masked(row["bank_account_last4"]),
            "bank_ifsc_masked": _masked(row["bank_ifsc_last4"]), "bank_name": row["bank_name"],
            "reason": row["reason"], "approval_request_id": row["approval_request_id"],
            "requested_by": row["requested_by"], "created_at": row["created_at"], "resolved_at": row["resolved_at"]}


async def request_bank_change(c: Container, tx: Tx, p: Principal, employee_id: uuid.UUID,
                              body: BankChangeIn) -> dict[str, Any]:
    employee = await common.get_employee(tx, p, employee_id, for_update=True)
    await common.assert_unlocked(tx, employee_id)
    if await tx.fetch_val(
            "SELECT 1 FROM employee_bank_changes WHERE org_id = app.current_org() AND employee_id = %(e)s AND status = 'pending'",
            {"e": employee_id}):
        raise Conflict("A bank-detail change for this employee is already awaiting approval.",
                       code="bank_change_pending")
    cipher = await c.keyring.cipher(tx)
    fingerprint = cipher.blind_index("employees.bank_account", body.account_number)
    shared_with = [r["employee_code"] for r in await tx.fetch_all(
        "SELECT employee_code FROM employees WHERE org_id = app.current_org() AND bank_account_bidx = %(b)s AND id <> %(e)s "
        "ORDER BY employee_code", {"b": fingerprint, "e": employee_id})]
    change = await tx.fetch_one(
        "INSERT INTO employee_bank_changes (org_id, employee_id, bank_account_enc, bank_account_last4, bank_account_bidx, "
        " bank_ifsc_enc, bank_ifsc_last4, bank_name, reason, requested_by) "
        "VALUES (app.current_org(), %(e)s, %(acc)s, %(acc4)s, %(bidx)s, %(ifsc)s, %(ifsc4)s, %(bank)s, %(reason)s, %(u)s) "
        "RETURNING *",
        {"e": employee_id, "acc": cipher.encrypt("employees.bank_account", body.account_number),
         "acc4": body.account_number[-4:], "bidx": fingerprint,
         "ifsc": cipher.encrypt("employees.bank_ifsc", body.ifsc), "ifsc4": body.ifsc[-4:],
         "bank": body.bank_name, "reason": body.reason, "u": p.user_id})
    assert change is not None
    if shared_with:
        await tx.execute(
            "INSERT INTO security_events (org_id, kind, severity, user_id, ip, detail) "
            "VALUES (app.current_org(), 'payroll_shared_bank_account', 'medium', %(u)s, %(ip)s, %(d)s)",
            {"u": p.user_id, "ip": p.ip, "d": J({"employee_code": employee["employee_code"],
                                                  "also_used_by": shared_with})})
    await tx.audit("payroll.bank_change_requested", "employee", employee_id,
                   {"change_id": str(change["id"]), "account_last4": body.account_number[-4:],
                    "first_time": employee["bank_account_enc"] is None, "shared_with": shared_with})
    request = await approvals.submit(tx, p, Submission(
        subject_type="employee_bank_change", subject_id=change["id"],
        title=f"Bank details · {employee['full_name']} ({employee['employee_code']})",
        entity_id=employee["entity_id"],
        summary={"employee_code": employee["employee_code"], "employee_name": employee["full_name"],
                 "new_account": _masked(body.account_number[-4:]), "new_ifsc": _masked(body.ifsc[-4:]),
                 "bank_name": body.bank_name, "previous_account": _masked(employee["bank_account_last4"]),
                 "first_time": employee["bank_account_enc"] is None, "also_used_by": shared_with,
                 "reason": body.reason},
        payload=_bank_snapshot(change)))
    row = await tx.fetch_one(
        "UPDATE employee_bank_changes SET approval_request_id = %(r)s WHERE org_id = app.current_org() AND id = %(i)s "
        "RETURNING *", {"r": request["id"], "i": change["id"]})
    assert row is not None
    return {**_public_change(row), "approval_status": request["status"], "also_used_by": shared_with}


async def list_bank_changes(tx: Tx, p: Principal, employee_id: uuid.UUID) -> dict[str, Any]:
    await common.get_employee(tx, p, employee_id)
    rows = await tx.fetch_all(
        "SELECT * FROM employee_bank_changes WHERE org_id = app.current_org() AND employee_id = %(e)s "
        "ORDER BY created_at DESC", {"e": employee_id})
    return {"items": [_public_change(r) for r in rows], "total": len(rows)}


def require_fresh_step_up(actor: Principal | None) -> None:
    """Approving a bank swap or a settlement needs a human who has just proved presence."""
    if actor is None or not actor.has_fresh_step_up(get_container().settings.step_up_minutes):
        raise StepUpRequired("This approval is sensitive. Confirm with your authenticator app.")


@approvals.on_approved("employee_bank_change")
async def _apply_bank_change(tx: Tx, request: dict[str, Any], actor: Principal | None) -> None:
    require_fresh_step_up(actor)
    change = await tx.fetch_one(
        "SELECT * FROM employee_bank_changes WHERE org_id = app.current_org() AND id = %(i)s FOR UPDATE",
        {"i": request["subject_id"]})
    if change is None or change["status"] != "pending":
        raise Conflict("This bank-detail change is no longer pending.", code="bank_change_not_pending")
    approvals.assert_unchanged(request, _bank_snapshot(change))
    # A swap approved while payroll awaits payout would redirect money already signed off.
    await common.assert_unlocked(tx, change["employee_id"])
    await tx.execute(
        "UPDATE employees SET bank_account_enc = %(acc)s, bank_account_last4 = %(acc4)s, bank_account_bidx = %(bidx)s, "
        " bank_ifsc_enc = %(ifsc)s, bank_ifsc_last4 = %(ifsc4)s, bank_name = %(bank)s "
        "WHERE org_id = app.current_org() AND id = %(e)s",
        {"acc": change["bank_account_enc"], "acc4": change["bank_account_last4"], "bidx": change["bank_account_bidx"],
         "ifsc": change["bank_ifsc_enc"], "ifsc4": change["bank_ifsc_last4"], "bank": change["bank_name"],
         "e": change["employee_id"]})
    await tx.execute(
        "UPDATE employee_bank_changes SET status = 'approved', resolved_at = now(), approval_request_id = %(r)s "
        "WHERE org_id = app.current_org() AND id = %(i)s", {"r": request["id"], "i": change["id"]})
    await tx.audit("payroll.bank_change_applied", "employee", change["employee_id"],
                   {"change_id": str(change["id"]), "account_last4": change["bank_account_last4"],
                    "request_id": str(request["id"]), "resolution": request["resolution"]})


@approvals.on_rejected("employee_bank_change")
async def _reject_bank_change(tx: Tx, request: dict[str, Any], actor: Principal | None) -> None:
    status = "cancelled" if request["status"] == "cancelled" else "rejected"
    changed = await tx.execute(
        "UPDATE employee_bank_changes SET status = %(s)s, resolved_at = now() "
        "WHERE org_id = app.current_org() AND id = %(i)s AND status = 'pending'",
        {"s": status, "i": request["subject_id"]})
    if changed:
        await tx.audit(f"payroll.bank_change_{status}", "employee_bank_change", request["subject_id"],
                       {"request_id": str(request["id"])})


# --- work location -------------------------------------------------------------------------------------


async def list_locations(tx: Tx, p: Principal, employee_id: uuid.UUID) -> dict[str, Any]:
    await common.get_employee(tx, p, employee_id)
    rows = await tx.fetch_all(
        "SELECT id, state_code, effective_from, note, created_by, created_at FROM employee_locations "
        "WHERE org_id = app.current_org() AND employee_id = %(e)s ORDER BY effective_from DESC", {"e": employee_id})
    return {"items": rows, "total": len(rows)}


async def add_location(tx: Tx, p: Principal, employee_id: uuid.UUID, body: LocationIn) -> dict[str, Any]:
    employee = await common.get_employee(tx, p, employee_id, for_update=True)
    await common.assert_unlocked(tx, employee_id)
    if body.effective_from < employee["joining_date"]:
        raise Invalid("A work location cannot take effect before the joining date.")
    paid = await tx.fetch_val(
        "SELECT max(period_end) FROM payslips WHERE org_id = app.current_org() AND employee_id = %(e)s "
        "AND finalised_at IS NOT NULL AND kind = 'regular'", {"e": employee_id})
    if paid is not None and body.effective_from <= paid:
        raise Conflict(f"Payroll is already finalised up to {paid.isoformat()}; a relocation must take effect after that.",
                       code="location_in_paid_period")
    if await tx.fetch_val(
            "SELECT 1 FROM employee_locations WHERE org_id = app.current_org() AND employee_id = %(e)s AND effective_from = %(d)s",
            {"e": employee_id, "d": body.effective_from}):
        raise Conflict("A work location already takes effect on that date.")
    row = await tx.fetch_one(
        "INSERT INTO employee_locations (org_id, employee_id, state_code, effective_from, note, created_by) "
        "VALUES (app.current_org(), %(e)s, %(s)s, %(d)s, %(n)s, %(u)s) "
        "RETURNING id, state_code, effective_from, note, created_at",
        {"e": employee_id, "s": body.state_code, "d": body.effective_from, "n": body.note, "u": p.user_id})
    assert row is not None
    await tx.execute("UPDATE employees SET work_state = %(s)s WHERE org_id = app.current_org() AND id = %(e)s",
                     {"s": await common.state_on(tx, employee, today_ist()), "e": employee_id})
    await tx.audit("payroll.employee_relocated", "employee", employee_id,
                   {"state_code": body.state_code, "effective_from": body.effective_from.isoformat()})
    return row


# --- tax regime election ----------------------------------------------------------------------------------


async def list_tax_elections(tx: Tx, p: Principal, employee_id: uuid.UUID) -> dict[str, Any]:
    await common.get_employee(tx, p, employee_id)
    rows = await tx.fetch_all(
        "SELECT * FROM employee_tax_elections WHERE org_id = app.current_org() AND employee_id = %(e)s "
        "ORDER BY tax_year_start DESC", {"e": employee_id})
    return {"items": rows, "total": len(rows)}


async def set_tax_election(tx: Tx, p: Principal, employee_id: uuid.UUID, body: TaxElectionIn) -> dict[str, Any]:
    """Record the regime an employee has chosen for a tax year. Whether it may still be changed once
    payroll has run for that year is decided by the ``tds.salary.regime_election`` rule, not by code."""
    await common.get_employee(tx, p, employee_id, for_update=True)
    election_rule = await statutory.get(tx, TDS_ELECTION, on=body.on)
    if body.option not in (election_rule.get("options") or []):
        raise Invalid(f"'{body.option}' is not a tax regime option for that year.", code="unknown_tax_option",
                      details={"options": election_rule.get("options"), "rule": election_rule.citation()})
    slab_rule = await statutory.get(tx, TDS_SLABS, on=body.on, key=body.option)
    if slab_rule.effective_to is None:
        raise statutory.RuleMissing(f"Statutory rule '{TDS_SLABS}' [{body.option}] is not bounded to a tax year.")
    year_start = slab_rule.effective_from
    existing = await tx.fetch_one(
        "SELECT * FROM employee_tax_elections WHERE org_id = app.current_org() AND employee_id = %(e)s "
        "AND tax_year_start = %(y)s FOR UPDATE", {"e": employee_id, "y": year_start})
    effective_option = existing["option"] if existing else election_rule.get("default_option")
    if body.option != effective_option:
        paid = await tx.fetch_val(
            "SELECT count(*) FROM payslips WHERE org_id = app.current_org() AND employee_id = %(e)s "
            "AND finalised_at IS NOT NULL AND tax_year_start = %(y)s", {"e": employee_id, "y": year_start})
        if paid and election_rule.get("employee_may_switch_during_tax_year") is not True:
            raise Conflict(
                f"Salary has already been paid this tax year under the '{effective_option}' regime, and the rule on "
                "file does not allow the regime to be switched for TDS during the year. The employee can still choose "
                "differently when filing their return.",
                code="regime_switch_not_allowed",
                details={"rule": election_rule.citation(), "current_option": effective_option})
    row = await tx.fetch_one(
        "INSERT INTO employee_tax_elections (org_id, employee_id, tax_year_start, option, declared_deductions_minor, "
        " previous_employer_income_minor, previous_employer_tds_minor, created_by) "
        "VALUES (app.current_org(), %(e)s, %(y)s, %(o)s, %(d)s, %(pi)s, %(pt)s, %(u)s) "
        "ON CONFLICT (org_id, employee_id, tax_year_start) DO UPDATE SET option = EXCLUDED.option, "
        " declared_deductions_minor = EXCLUDED.declared_deductions_minor, "
        " previous_employer_income_minor = EXCLUDED.previous_employer_income_minor, "
        " previous_employer_tds_minor = EXCLUDED.previous_employer_tds_minor RETURNING *",
        {"e": employee_id, "y": year_start, "o": body.option, "d": body.declared_deductions_minor,
         "pi": body.previous_employer_income_minor, "pt": body.previous_employer_tds_minor, "u": p.user_id})
    assert row is not None
    await tx.audit("payroll.tax_election_set", "employee", employee_id,
                   {"tax_year_start": year_start.isoformat(), "option": body.option, "regime": slab_rule.regime,
                    "declared_deductions_minor": body.declared_deductions_minor})
    return {**row, "regime": slab_rule.regime, "tax_year": slab_rule.get("tax_year_label"),
            "rules": [election_rule.citation(), slab_rule.citation()],
            "unverified_rules": not (election_rule.verified and slab_rule.verified)}


# --- gratuity eligibility tracker --------------------------------------------------------------------------


async def gratuity_tracker(tx: Tx, p: Principal, employee_id: uuid.UUID, as_of: date | None) -> dict[str, Any]:
    employee = await common.get_employee(tx, p, employee_id)
    on = as_of or employee["exit_date"] or today_ist()
    rule = await RuleLoader(tx).view(GRATUITY, on=on)
    out = gratuity_engine.tracker(employment_type=employee["employment_type"], joining_date=employee["joining_date"],
                                  as_of=on, contract_end_date=employee["contract_end_date"], rule=rule)
    out["accrued_provision_minor"] = int(await tx.fetch_val(
        "SELECT coalesce(sum(gratuity_accrual_minor), 0) FROM payslips WHERE org_id = app.current_org() "
        "AND employee_id = %(e)s AND finalised_at IS NOT NULL", {"e": employee_id}) or 0)
    return out
