"""People domain logic: salary advances and expense claims."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any

from pydantic import BaseModel, Field

from koshai.core import storage
from koshai.core.clock import today_ist
from koshai.core.container import Container
from koshai.core.db import J, Tx
from koshai.core.deps import Principal
from koshai.core.errors import Conflict, Forbidden, Invalid, NotFound
from koshai.core.filesafety import DOCUMENT_TYPES
from koshai.core.money import convert, format_inr
from koshai.modules.approvals import engine as approvals
from koshai.modules.approvals.engine import Submission
from koshai.modules.commerce import common
from koshai.modules.ledger import service as ledger
from koshai.modules.ledger.service import JournalBuilder


class AdvanceIn(BaseModel):
    employee_id: uuid.UUID
    amount_minor: int = Field(gt=0)
    instalment_minor: int = Field(gt=0)
    bank_account_id: uuid.UUID | None = None
    disbursed_on: date
    reason: str = Field(min_length=3, max_length=1000)
    funding_source: str = Field(default="company_interest_free", pattern=r"^(company_interest_free|external_nbfc)$")
    interest_bps: int = Field(default=0, ge=0, le=10000)


class ClaimLineIn(BaseModel):
    description: str = Field(min_length=1, max_length=500)
    expense_date: date
    account: str = Field(default="reimbursement_expense", max_length=64)
    amount_minor: int = Field(gt=0)
    cost_center_id: uuid.UUID | None = None
    project_id: uuid.UUID | None = None


class ClaimIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    claim_date: date
    employee_id: uuid.UUID | None = None
    # A foreign-currency claim: line amounts are in this currency's minor units and are converted to
    # INR at ``fx_rate_e8`` (INR per unit x 10^8) or, when omitted, the workspace's latest rate on or
    # before the claim date. The payout settles at the payout-date rate; the difference is realised FX.
    currency: str = Field(default="INR", pattern=r"^[A-Z]{3}$")
    fx_rate_e8: int | None = Field(default=None, gt=0)
    settlement_mode: str = Field(default="direct", pattern=r"^(direct|payroll)$")
    receipt_object_id: uuid.UUID | None = None
    notes: str | None = Field(default=None, max_length=2000)
    lines: list[ClaimLineIn] = Field(min_length=1, max_length=100)


class PayoutIn(BaseModel):
    bank_account_id: uuid.UUID | None = None
    paid_on: date
    fx_rate_e8: int | None = Field(default=None, gt=0)  # settlement rate for a foreign-currency claim


class CloseIn(BaseModel):
    reason: str = Field(min_length=3, max_length=1000)


class RecoveryIn(BaseModel):
    amount_minor: int = Field(gt=0)
    received_on: date
    bank_account_id: uuid.UUID | None = None


class PolicyRuleIn(BaseModel):
    account: str | None = Field(default=None, max_length=64)  # id, system_key or code; None = every line
    max_per_line_minor: int | None = Field(default=None, gt=0)
    receipt_required_above_minor: int | None = Field(default=None, ge=0)
    note: str | None = Field(default=None, max_length=500)


class PolicyIn(BaseModel):
    rules: list[PolicyRuleIn] = Field(default_factory=list, max_length=50)


# ---------------------------------------------------------------------------------------
# Salary advances
# ---------------------------------------------------------------------------------------


async def create_advance(tx: Tx, p: Principal, body: AdvanceIn) -> dict[str, Any]:
    if body.funding_source == "external_nbfc" or body.interest_bps > 0:
        raise Invalid(
            "Interest-bearing or externally funded salary advances require a configured RBI-licensed NBFC partner.",
            code="rbi_lending_boundary",
        )
    if body.instalment_minor > body.amount_minor:
        raise Invalid("Instalment amount cannot exceed the advance amount.")

    emp = await tx.fetch_one(
        "SELECT id, entity_id, full_name, status FROM employees WHERE org_id = app.current_org() AND id = %(i)s",
        {"i": body.employee_id},
    )
    if emp is None:
        raise NotFound("Employee not found.")
    if emp["status"] != "active":
        raise Conflict("Cannot issue a salary advance to an exited employee.", code="employee_inactive")

    bank_ref = body.bank_account_id or "bank_primary"
    bank = await common.require_account(tx, bank_ref, types=("asset",))

    row = await tx.fetch_one(
        "INSERT INTO salary_advances (org_id, entity_id, employee_id, funding_source, interest_bps, amount_minor, "
        " instalment_minor, bank_account_id, disbursed_on, reason, created_by) "
        "VALUES (app.current_org(), %(ent)s, %(emp)s, 'company_interest_free', 0, %(amt)s, %(inst)s, %(bank)s, "
        " %(on)s, %(r)s, %(u)s) RETURNING *",
        {
            "ent": emp["entity_id"], "emp": emp["id"], "amt": body.amount_minor,
            "inst": body.instalment_minor, "bank": bank["id"], "on": body.disbursed_on,
            "r": body.reason, "u": p.user_id,
        },
    )
    assert row is not None
    await tx.audit("people.advance_created", "salary_advance", row["id"], {"amount_minor": body.amount_minor})
    return await get_advance(tx, p, row["id"])


async def get_advance(tx: Tx, p: Principal, advance_id: uuid.UUID) -> dict[str, Any]:
    row = await tx.fetch_one(
        "SELECT sa.*, e.full_name AS employee_name, e.employee_code, e.user_id AS employee_user_id "
        "FROM salary_advances sa JOIN employees e ON e.org_id = sa.org_id AND e.id = sa.employee_id "
        "WHERE sa.org_id = app.current_org() AND sa.id = %(i)s",
        {"i": advance_id},
    )
    if row is None:
        raise NotFound("Salary advance not found.")
    if not (p.can("payroll.advances.manage") or p.can("payroll.read") or row["employee_user_id"] == p.user_id):
        raise Forbidden("You cannot view this salary advance.")
    row["remaining_minor"] = int(row["amount_minor"]) - int(row["recovered_minor"])
    row["recoveries"] = await tx.fetch_all(
        "SELECT ar.id, ar.amount_minor, ar.recovered_on, ar.source, ar.entry_id, p.number AS payslip_number "
        "FROM advance_recoveries ar "
        "LEFT JOIN payslips p ON p.org_id = ar.org_id AND p.id = ar.payslip_id "
        "WHERE ar.org_id = app.current_org() AND ar.advance_id = %(i)s "
        "ORDER BY ar.recovered_on ASC, ar.created_at ASC, ar.id ASC",
        {"i": advance_id},
    )
    return row


async def list_advances(tx: Tx, p: Principal, *, limit: int = 50, offset: int = 0) -> dict[str, Any]:
    clauses = ["sa.org_id = app.current_org()"]
    params: dict[str, Any] = {"l": max(1, min(limit, 200)), "o": max(0, offset), "u": p.user_id}
    if not (p.can("payroll.advances.manage") or p.can("payroll.read")):
        clauses.append("e.user_id = %(u)s")
    rows = await tx.fetch_all(
        "SELECT sa.*, e.full_name AS employee_name, e.employee_code, "  # noqa: S608
        "(sa.amount_minor - sa.recovered_minor) AS remaining_minor, count(*) OVER () AS total "
        "FROM salary_advances sa JOIN employees e ON e.org_id = sa.org_id AND e.id = sa.employee_id "
        f"WHERE {' AND '.join(clauses)} ORDER BY sa.created_at DESC LIMIT %(l)s OFFSET %(o)s",
        params,
    )
    return common.paged(rows)


def _advance_snapshot(adv: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(adv["id"]),
        "employee_id": str(adv["employee_id"]),
        "amount_minor": int(adv["amount_minor"]),
        "disbursed_on": adv["disbursed_on"].isoformat(),
        "bank_account_id": str(adv["bank_account_id"]),
    }


async def submit_advance(tx: Tx, p: Principal, advance_id: uuid.UUID) -> dict[str, Any]:
    adv = await get_advance(tx, p, advance_id)
    if adv["status"] not in ("draft", "rejected"):
        raise Conflict("Only draft or rejected advances can be submitted.", code="invalid_status")
    await tx.execute("UPDATE salary_advances SET status = 'submitted' WHERE org_id = app.current_org() AND id = %(i)s", {"i": advance_id})
    req = await approvals.submit(
        tx,
        p,
        Submission(
            subject_type="salary_advance",
            subject_id=advance_id,
            title=f"Salary advance for {adv['employee_name']}",
            amount_minor=int(adv["amount_minor"]),
            entity_id=adv["entity_id"],
            payload=_advance_snapshot(adv),
            summary={"employee": adv["employee_name"], "amount_minor": int(adv["amount_minor"])},
        ),
    )
    await tx.execute(
        "UPDATE salary_advances SET approval_request_id = %(r)s WHERE org_id = app.current_org() AND id = %(i)s",
        {"r": req["id"], "i": advance_id},
    )
    return await get_advance(tx, p, advance_id)


@approvals.on_approved("salary_advance")
async def _disburse_advance(tx: Tx, request: dict[str, Any], actor: Principal | None) -> None:
    adv = await tx.fetch_one(
        "SELECT sa.*, e.full_name AS employee_name FROM salary_advances sa "
        "JOIN employees e ON e.org_id = sa.org_id AND e.id = sa.employee_id "
        "WHERE sa.org_id = app.current_org() AND sa.id = %(i)s FOR UPDATE",
        {"i": request["subject_id"]},
    )
    if adv is None or adv["status"] != "submitted":
        raise Conflict("Advance is not awaiting approval.", code="invalid_status")
    approvals.assert_unchanged(request, _advance_snapshot(adv))

    jb = JournalBuilder(
        entry_date=adv["disbursed_on"],
        narration=f"Salary advance — {adv['employee_name']}",
        source_type="salary_advance",
        source_id=adv["id"],
        idempotency_key=f"salary_advance:{adv['id']}",
        entity_id=adv["entity_id"],
    )
    jb.debit("employee_advances", int(adv["amount_minor"]), party_type="employee", party_id=adv["employee_id"])
    jb.credit(str(adv["bank_account_id"]), int(adv["amount_minor"]))
    entry_id = await ledger.post(tx, jb.build(), approval_request_id=request["id"])

    await tx.execute(
        "UPDATE salary_advances SET status = 'disbursed', posted_entry_id = %(e)s "
        "WHERE org_id = app.current_org() AND id = %(i)s",
        {"e": entry_id, "i": adv["id"]},
    )
    await tx.audit("people.advance_disbursed", "salary_advance", adv["id"], {"entry_id": str(entry_id)})


@approvals.on_rejected("salary_advance")
async def _reject_advance(tx: Tx, request: dict[str, Any], actor: Principal | None) -> None:
    await tx.execute(
        "UPDATE salary_advances SET status = 'rejected' WHERE org_id = app.current_org() AND id = %(i)s AND status = 'submitted'",
        {"i": request["subject_id"]},
    )


async def _lock_advance(tx: Tx, advance_id: uuid.UUID) -> dict[str, Any]:
    adv = await tx.fetch_one(
        "SELECT sa.*, e.full_name AS employee_name FROM salary_advances sa "
        "JOIN employees e ON e.org_id = sa.org_id AND e.id = sa.employee_id "
        "WHERE sa.org_id = app.current_org() AND sa.id = %(i)s FOR UPDATE OF sa", {"i": advance_id})
    if adv is None:
        raise NotFound("Salary advance not found.")
    return adv


async def cancel_advance(tx: Tx, p: Principal, advance_id: uuid.UUID, body: CloseIn) -> dict[str, Any]:
    """The candidate withdrew before the money went out: close the advance. No ledger entry exists or is made."""
    adv = await _lock_advance(tx, advance_id)
    if adv["status"] not in ("draft", "submitted", "rejected"):
        raise Conflict("This advance has already been paid out. Record a recovery or a no-show instead.",
                       code="already_disbursed")
    if adv["status"] == "submitted" and adv["approval_request_id"]:
        await approvals.cancel(tx, p, adv["approval_request_id"])
    await tx.execute("UPDATE salary_advances SET status = 'cancelled', close_reason = %(r)s "
                     "WHERE org_id = app.current_org() AND id = %(i)s", {"r": body.reason, "i": advance_id})
    await tx.audit("people.advance_cancelled", "salary_advance", advance_id, {"from": adv["status"]})
    return await get_advance(tx, p, advance_id)


async def mark_no_show(tx: Tx, p: Principal, advance_id: uuid.UUID, body: CloseIn) -> dict[str, Any]:
    """The advance was paid but the person never joined (or left before any recovery): start recovery.

    Payroll deductions stop (there is no salary to deduct from). The balance stays a receivable until it
    is recovered directly or written off through an approved bad-debt entry.
    """
    adv = await _lock_advance(tx, advance_id)
    if adv["status"] != "disbursed":
        raise Conflict("Only a paid-out advance with nothing recovered yet can be marked as a no-show.", code="invalid_status")
    outstanding = int(adv["amount_minor"]) - int(adv["recovered_minor"])
    await tx.execute("UPDATE salary_advances SET status = 'recovery_due', no_show_at = now(), close_reason = %(r)s "
                     "WHERE org_id = app.current_org() AND id = %(i)s", {"r": body.reason, "i": advance_id})
    await tx.execute(
        "INSERT INTO notifications (org_id, audience_permission, kind, severity, title, body, link) "
        "VALUES (app.current_org(), 'payroll.advances.manage', 'people.advance_recovery_due', 'warning', %(t)s, %(b)s, %(l)s)",
        {"t": f"Recover {format_inr(outstanding)} from {adv['employee_name']}",
         "b": f"{body.reason} The advance cannot be recovered through payroll. Recover it directly, or write it off "
              "as a bad debt with approval.", "l": f"/people?advance={advance_id}"})
    await tx.audit("people.advance_no_show", "salary_advance", advance_id, {"outstanding_minor": outstanding})
    await tx.emit("people.advance_recovery_due", {"advance_id": str(advance_id), "outstanding_minor": outstanding})
    return await get_advance(tx, p, advance_id)


def _writeoff_snapshot(adv: dict[str, Any]) -> dict[str, Any]:
    return {"id": str(adv["id"]), "outstanding_minor": int(adv["amount_minor"]) - int(adv["recovered_minor"])}


async def request_write_off(tx: Tx, p: Principal, advance_id: uuid.UUID, body: CloseIn) -> dict[str, Any]:
    adv = await _lock_advance(tx, advance_id)
    if adv["status"] not in ("recovery_due", "shortfall", "disbursed"):
        raise Conflict("Only an advance with an unrecovered balance can be written off.", code="invalid_status")
    snapshot = _writeoff_snapshot(adv)
    if snapshot["outstanding_minor"] <= 0:
        raise Conflict("Nothing is outstanding on this advance.", code="nothing_outstanding")
    await approvals.submit(tx, p, Submission(
        subject_type="salary_advance_writeoff", subject_id=advance_id,
        title=f"Write off {format_inr(snapshot['outstanding_minor'])} advance to {adv['employee_name']}",
        amount_minor=snapshot["outstanding_minor"], entity_id=adv["entity_id"], payload=snapshot,
        summary={"employee": adv["employee_name"], "outstanding_minor": snapshot["outstanding_minor"], "reason": body.reason}))
    return await get_advance(tx, p, advance_id)


@approvals.on_approved("salary_advance_writeoff")
async def _post_write_off(tx: Tx, request: dict[str, Any], actor: Principal | None) -> None:
    adv = await _lock_advance(tx, request["subject_id"])
    approvals.assert_unchanged(request, _writeoff_snapshot(adv))
    outstanding = int(adv["amount_minor"]) - int(adv["recovered_minor"])
    jb = JournalBuilder(entry_date=today_ist(), narration=f"Bad debt — unrecovered salary advance, {adv['employee_name']}",
                        source_type="salary_advance", source_id=adv["id"], idempotency_key=f"salary_advance_writeoff:{adv['id']}",
                        entity_id=adv["entity_id"], entry_type="adjustment")
    jb.debit("bad_debts", outstanding)
    jb.credit("employee_advances", outstanding, party_type="employee", party_id=adv["employee_id"])
    entry_id = await ledger.post(tx, jb.build(), approval_request_id=request["id"])
    await tx.execute("UPDATE salary_advances SET status = 'written_off', written_off_minor = %(w)s, writeoff_entry_id = %(e)s "
                     "WHERE org_id = app.current_org() AND id = %(i)s", {"w": outstanding, "e": entry_id, "i": adv["id"]})
    await tx.audit("people.advance_written_off", "salary_advance", adv["id"], {"amount_minor": outstanding, "entry_id": str(entry_id)})


def _recovery_snapshot(adv: dict[str, Any], body: RecoveryIn, bank_id: Any) -> dict[str, Any]:
    return {"id": str(adv["id"]), "amount_minor": body.amount_minor, "received_on": body.received_on.isoformat(),
            "bank_account_id": str(bank_id)}


async def request_recovery(tx: Tx, p: Principal, advance_id: uuid.UUID, body: RecoveryIn) -> dict[str, Any]:
    """Money received back outside payroll (bank transfer, cash). Posts only after approval."""
    adv = await _lock_advance(tx, advance_id)
    if adv["status"] not in ("disbursed", "recovery_due", "shortfall", "written_off"):
        raise Conflict("This advance has nothing to recover.", code="invalid_status")
    outstanding = int(adv["amount_minor"]) - int(adv["recovered_minor"])
    if body.amount_minor > outstanding:
        raise Invalid(f"Only {format_inr(outstanding)} is outstanding.", code="over_recovery")
    bank = await common.require_account(tx, body.bank_account_id or "bank_primary", types=("asset",))
    snapshot = _recovery_snapshot(adv, body, bank["id"])
    await approvals.submit(tx, p, Submission(
        subject_type="salary_advance_recovery", subject_id=advance_id,
        title=f"Recovery of {format_inr(body.amount_minor)} from {adv['employee_name']}",
        amount_minor=body.amount_minor, entity_id=adv["entity_id"], payload=snapshot, summary=snapshot))
    return await get_advance(tx, p, advance_id)


@approvals.on_approved("salary_advance_recovery")
async def _post_recovery(tx: Tx, request: dict[str, Any], actor: Principal | None) -> None:
    adv = await _lock_advance(tx, request["subject_id"])
    data = request["summary"]
    amount = int(data["amount_minor"])
    if amount > int(adv["amount_minor"]) - int(adv["recovered_minor"]):
        raise Conflict("The recovery is larger than what is now outstanding.", code="over_recovery")
    jb = JournalBuilder(entry_date=date.fromisoformat(data["received_on"]),
                        narration=f"Salary advance recovered — {adv['employee_name']}", source_type="salary_advance",
                        source_id=adv["id"], idempotency_key=f"salary_advance_recovery:{request['id']}", entity_id=adv["entity_id"])
    jb.debit(data["bank_account_id"], amount)
    if adv["status"] == "written_off":
        jb.credit("other_income", amount)  # a bad debt recovered after write-off is income, not a receivable
    else:
        jb.credit("employee_advances", amount, party_type="employee", party_id=adv["employee_id"])
    entry_id = await ledger.post(tx, jb.build(), approval_request_id=request["id"])
    await tx.execute(
        "INSERT INTO advance_recoveries (org_id, advance_id, amount_minor, recovered_on, source, entry_id) "
        "VALUES (app.current_org(), %(a)s, %(m)s, %(d)s, 'direct', %(e)s)",
        {"a": adv["id"], "m": amount, "d": data["received_on"], "e": entry_id})
    await tx.execute(
        "UPDATE salary_advances SET recovered_minor = recovered_minor + %(m)s, status = CASE "
        " WHEN status = 'written_off' THEN status WHEN recovered_minor + %(m)s >= amount_minor THEN 'settled' ELSE status END "
        "WHERE org_id = app.current_org() AND id = %(i)s", {"m": amount, "i": adv["id"]})
    await tx.audit("people.advance_recovered", "salary_advance", adv["id"], {"amount_minor": amount, "entry_id": str(entry_id)})


# ---------------------------------------------------------------------------------------
# Expense claims
# ---------------------------------------------------------------------------------------


async def _resolve_claim_target(
    tx: Tx, p: Principal, body: ClaimIn, *, claimant_user_id: uuid.UUID
) -> tuple[uuid.UUID | None, uuid.UUID]:
    emp_id = body.employee_id
    entity_id: uuid.UUID | None = None
    if emp_id:
        emp = await tx.fetch_one(
            "SELECT id, entity_id, user_id FROM employees WHERE org_id = app.current_org() AND id = %(i)s", {"i": emp_id}
        )
        if emp is None:
            raise NotFound("Employee not found.")
        if not p.can("payroll.claims.manage") and emp["user_id"] != p.user_id:
            raise NotFound("Employee not found.")  # you can only claim for yourself; do not reveal others exist
        entity_id = emp["entity_id"]
    elif body.settlement_mode == "payroll":
        emp = await tx.fetch_one(
            "SELECT id, entity_id FROM employees WHERE org_id = app.current_org() AND user_id = %(u)s AND status = 'active' LIMIT 1",
            {"u": claimant_user_id},
        )
        if emp is None:
            raise Invalid("Payroll reimbursement requires a linked active employee profile.")
        emp_id, entity_id = emp["id"], emp["entity_id"]

    entity = await common.resolve_entity(tx, p, entity_id)
    return emp_id, entity["id"]


async def _resolve_claim_lines(
    tx: Tx, body: ClaimIn
) -> tuple[int, int | None, int | None, list[dict[str, Any]]]:
    await common.check_dimensions(
        tx,
        {ln.cost_center_id for ln in body.lines if ln.cost_center_id},
        {ln.project_id for ln in body.lines if ln.project_id},
    )
    foreign = body.currency != "INR"
    rate = (body.fx_rate_e8 or await _latest_rate(tx, body.currency, body.claim_date)) if foreign else None
    resolved_lines: list[dict[str, Any]] = []
    for idx, ln in enumerate(body.lines, start=1):
        acc = await common.require_account(tx, ln.account, types=("expense", "asset"))
        resolved_lines.append({
            "line_no": idx,
            "description": ln.description,
            "expense_date": ln.expense_date,
            "account_id": acc["id"],
            # Each line converts on its own; the INR total is the sum of converted lines (no residual).
            "amount_minor": convert(ln.amount_minor, rate) if rate else ln.amount_minor,
            "txn_amount_minor": ln.amount_minor if foreign else None,
            "cost_center_id": ln.cost_center_id,
            "project_id": ln.project_id,
        })
    total = sum(x["amount_minor"] for x in resolved_lines)
    if total <= 0:
        raise Invalid("The claim converts to less than one paisa.", code="claim_too_small")
    txn_total = sum(ln.amount_minor for ln in body.lines) if foreign else None
    return total, rate, txn_total, resolved_lines


async def _write_claim_lines(
    tx: Tx, claim_id: uuid.UUID, resolved_lines: list[dict[str, Any]], *, replace: bool = False
) -> None:
    if replace:
        await tx.execute("DELETE FROM expense_claim_lines WHERE org_id = app.current_org() AND claim_id = %(i)s", {"i": claim_id})
    for ln in resolved_lines:
        await tx.execute(
            "INSERT INTO expense_claim_lines (org_id, claim_id, line_no, description, expense_date, account_id, "
            " amount_minor, txn_amount_minor, cost_center_id, project_id) "
            "VALUES (app.current_org(), %(cid)s, %(no)s, %(desc)s, %(ed)s, %(acc)s, %(amt)s, %(txn)s, %(cc)s, %(pr)s)",
            {"cid": claim_id, "no": ln["line_no"], "desc": ln["description"], "ed": ln["expense_date"],
             "acc": ln["account_id"], "amt": ln["amount_minor"], "txn": ln["txn_amount_minor"],
             "cc": ln["cost_center_id"], "pr": ln["project_id"]},
        )


async def _lock_claim(tx: Tx, claim_id: uuid.UUID) -> dict[str, Any]:
    row = await tx.fetch_one(
        "SELECT * FROM expense_claims WHERE org_id = app.current_org() AND id = %(i)s FOR UPDATE",
        {"i": claim_id},
    )
    if row is None:
        raise NotFound("Expense claim not found.")
    return row


async def create_claim(tx: Tx, p: Principal, body: ClaimIn, *, claimant_user_id: uuid.UUID | None = None) -> dict[str, Any]:
    uid = claimant_user_id or p.user_id
    emp_id, entity_id = await _resolve_claim_target(tx, p, body, claimant_user_id=uid)
    total, rate, txn_total, resolved_lines = await _resolve_claim_lines(tx, body)
    row = await tx.fetch_one(
        "INSERT INTO expense_claims (org_id, entity_id, employee_id, claimant_user_id, title, claim_date, "
        " settlement_mode, total_minor, currency, fx_rate_e8, txn_total_minor, receipt_object_id, notes, created_by) "
        "VALUES (app.current_org(), %(ent)s, %(emp)s, %(cu)s, %(t)s, %(cd)s, %(sm)s, %(tot)s, %(cur)s, %(rate)s, "
        " %(txn)s, %(rec)s, %(n)s, %(u)s) RETURNING *",
        {
            "ent": entity_id, "emp": emp_id, "cu": uid, "t": body.title, "cd": body.claim_date,
            "sm": body.settlement_mode, "tot": total, "cur": body.currency, "rate": rate,
            "txn": txn_total, "rec": body.receipt_object_id, "n": body.notes, "u": p.user_id,
        },
    )
    assert row is not None
    await _write_claim_lines(tx, row["id"], resolved_lines)
    await refresh_flags(tx, row["id"])
    await tx.audit("people.claim_created", "expense_claim", row["id"],
                   {"total_minor": total, "currency": body.currency, "fx_rate_e8": rate})
    return await get_claim(tx, p, row["id"])


async def check_own_upload(tx: Tx, p: Principal, object_id: uuid.UUID) -> None:
    """A claim shows its receipt to everyone who can open the claim, so it may only point at the sender's own upload."""
    if not await tx.fetch_val(
            "SELECT 1 FROM stored_objects WHERE org_id = app.current_org() AND id = %(i)s AND uploaded_by = %(u)s",
            {"i": object_id, "u": p.user_id}):
        raise NotFound("That receipt was not found among your uploads.")


async def update_claim(tx: Tx, p: Principal, claim_id: uuid.UUID, body: ClaimIn) -> dict[str, Any]:
    claim = await _lock_claim(tx, claim_id)
    if claim["claimant_user_id"] != p.user_id and not p.can("payroll.claims.manage"):
        raise Forbidden("Only the claimant can change this claim.")
    if claim["status"] not in ("draft", "rejected"):
        raise Conflict("Only draft or rejected claims can be changed.", code="invalid_status")

    emp_id, entity_id = await _resolve_claim_target(tx, p, body, claimant_user_id=claim["claimant_user_id"])
    total, rate, txn_total, resolved_lines = await _resolve_claim_lines(tx, body)
    receipt_id = body.receipt_object_id or claim["receipt_object_id"]
    if receipt_id is not None and receipt_id != claim["receipt_object_id"]:
        await check_own_upload(tx, p, receipt_id)

    await tx.execute(
        "UPDATE expense_claims SET entity_id = %(ent)s, employee_id = %(emp)s, title = %(t)s, claim_date = %(cd)s, "
        " settlement_mode = %(sm)s, total_minor = %(tot)s, currency = %(cur)s, fx_rate_e8 = %(rate)s, "
        " txn_total_minor = %(txn)s, receipt_object_id = %(rec)s, notes = %(n)s, status = 'draft' "
        "WHERE org_id = app.current_org() AND id = %(i)s",
        {
            "ent": entity_id, "emp": emp_id, "t": body.title, "cd": body.claim_date,
            "sm": body.settlement_mode, "tot": total, "cur": body.currency, "rate": rate,
            "txn": txn_total, "rec": receipt_id, "n": body.notes, "i": claim_id,
        },
    )
    await _write_claim_lines(tx, claim_id, resolved_lines, replace=True)
    await refresh_flags(tx, claim_id)
    await tx.audit(
        "people.claim_updated",
        "expense_claim",
        claim_id,
        {"total_minor": total, "currency": body.currency, "fx_rate_e8": rate, "from": claim["status"]},
    )
    return await get_claim(tx, p, claim_id)


async def delete_claim(tx: Tx, p: Principal, claim_id: uuid.UUID) -> None:
    claim = await _lock_claim(tx, claim_id)
    if claim["claimant_user_id"] != p.user_id and not p.can("payroll.claims.manage"):
        raise Forbidden("Only the claimant can delete this claim.")
    if claim["status"] not in ("draft", "rejected"):
        raise Conflict("Only draft or rejected claims can be deleted.", code="invalid_status")
    if claim["approval_request_id"] is not None:
        raise Conflict("This claim was submitted for approval and cannot be deleted.", code="already_submitted")

    await tx.execute("DELETE FROM expense_claims WHERE org_id = app.current_org() AND id = %(i)s", {"i": claim_id})
    await tx.audit(
        "people.claim_deleted",
        "expense_claim",
        claim_id,
        {"title": claim["title"], "total_minor": int(claim["total_minor"])},
    )


async def _latest_rate(tx: Tx, currency: str, on: date) -> int:
    rate = await tx.fetch_val(
        "SELECT rate_e8 FROM fx_rates WHERE org_id = app.current_org() AND currency = %(c)s AND rate_date <= %(d)s "
        "ORDER BY rate_date DESC LIMIT 1", {"c": currency, "d": on})
    if rate is None:
        raise Invalid(f"No {currency} exchange rate is on file for {on.isoformat()} or earlier. Enter the rate used.",
                      code="fx_rate_missing")
    return int(rate)


# ---- claim policy and duplicate receipts ------------------------------------------------------------------------


async def get_policy(tx: Tx) -> dict[str, Any]:
    rows = await tx.fetch_all(
        "SELECT r.id, r.account_id, a.code AS account_code, a.name AS account_name, r.max_per_line_minor, "
        "r.receipt_required_above_minor, r.note, r.updated_at FROM expense_policy_rules r "
        "LEFT JOIN accounts a ON a.org_id = r.org_id AND a.id = r.account_id "
        "WHERE r.org_id = app.current_org() ORDER BY a.code NULLS FIRST")
    return {"rules": rows}


async def put_policy(tx: Tx, p: Principal, body: PolicyIn) -> dict[str, Any]:
    """Replace the claim policy. Rules apply to new and re-submitted claims, never retroactively."""
    seen: set[Any] = set()
    resolved = []
    for rule in body.rules:
        account = await common.require_account(tx, rule.account, types=("expense", "asset")) if rule.account else None
        key = account["id"] if account else None
        if key in seen:
            raise Invalid("Each account can have only one policy rule.", code="duplicate_rule")
        seen.add(key)
        resolved.append((key, rule))
    await tx.execute("DELETE FROM expense_policy_rules WHERE org_id = app.current_org()")
    for key, rule in resolved:
        await tx.execute(
            "INSERT INTO expense_policy_rules (org_id, account_id, max_per_line_minor, receipt_required_above_minor, note, updated_by) "
            "VALUES (app.current_org(), %(a)s, %(m)s, %(r)s, %(n)s, %(u)s)",
            {"a": key, "m": rule.max_per_line_minor, "r": rule.receipt_required_above_minor, "n": rule.note, "u": p.user_id})
    await tx.audit("people.claim_policy_updated", "expense_policy", None, {"rules": len(resolved)})
    return await get_policy(tx)


async def refresh_flags(tx: Tx, claim_id: uuid.UUID) -> list[dict[str, Any]]:
    """Recompute what an approver must see: policy breaches and receipts already used elsewhere."""
    claim = await tx.fetch_one("SELECT * FROM expense_claims WHERE org_id = app.current_org() AND id = %(i)s", {"i": claim_id})
    assert claim is not None
    lines = await tx.fetch_all("SELECT * FROM expense_claim_lines WHERE org_id = app.current_org() AND claim_id = %(i)s "
                               "ORDER BY line_no", {"i": claim_id})
    rules = {r["account_id"]: r for r in await tx.fetch_all(
        "SELECT account_id, max_per_line_minor, receipt_required_above_minor FROM expense_policy_rules "
        "WHERE org_id = app.current_org()")}
    flags: list[dict[str, Any]] = []
    for ln in lines:
        rule = rules.get(ln["account_id"]) or rules.get(None)
        if rule is None:
            continue
        amount = int(ln["amount_minor"])
        if rule["max_per_line_minor"] and amount > rule["max_per_line_minor"]:
            flags.append({"code": "over_policy_limit", "severity": "warn", "line_no": ln["line_no"],
                          "message": f"Line {ln['line_no']} is {format_inr(amount)}, above the policy limit of "
                                     f"{format_inr(rule['max_per_line_minor'])}."})
        threshold = rule["receipt_required_above_minor"]
        if threshold is not None and amount > threshold and claim["receipt_object_id"] is None:
            flags.append({"code": "receipt_required", "severity": "block", "line_no": ln["line_no"],
                          "message": f"Line {ln['line_no']} is above {format_inr(threshold)}: attach the receipt before submitting."})
    if claim["receipt_object_id"] is not None:
        obj = await tx.fetch_one("SELECT encode(sha256, 'hex') AS sha FROM stored_objects WHERE org_id = app.current_org() "
                                 "AND id = %(o)s", {"o": claim["receipt_object_id"]})
        others = await storage.duplicates(tx, obj["sha"], exclude_id=claim["receipt_object_id"]) if obj else []
        used = await tx.fetch_all(
            "SELECT ec.id, ec.title, ec.claimant_user_id, u.full_name FROM expense_claims ec JOIN users u ON u.id = ec.claimant_user_id "
            "WHERE ec.org_id = app.current_org() AND ec.id <> %(c)s AND ec.status <> 'rejected' AND ec.receipt_object_id = ANY (%(o)s)",
            {"c": claim_id, "o": [o["id"] for o in others]}) if others else []
        for other in used:
            whose = "the same person" if other["claimant_user_id"] == claim["claimant_user_id"] else other["full_name"]
            flags.append({"code": "duplicate_receipt", "severity": "block", "claim_id": str(other["id"]),
                          "message": f"This exact receipt was already claimed in “{other['title']}” by {whose}."})
        if others and not used:
            flags.append({"code": "receipt_seen_before", "severity": "warn",
                          "message": f"This exact file was uploaded before ({len(others)} time{'s' if len(others) > 1 else ''}) "
                                     "for another purpose. Check it is not being claimed twice."})
    await tx.execute("UPDATE expense_claims SET flags = %(f)s WHERE org_id = app.current_org() AND id = %(i)s",
                     {"f": J(flags), "i": claim_id})
    return flags


async def attach_receipt(c: Container, tx: Tx, p: Principal, claim_id: uuid.UUID, data: bytes,
                         filename: str | None) -> dict[str, Any]:
    claim = await get_claim(tx, p, claim_id)
    if claim["status"] not in ("draft", "rejected"):
        raise Conflict("A receipt can only be attached before the claim is submitted.", code="invalid_status")
    if claim["claimant_user_id"] != p.user_id and not p.can("payroll.claims.manage"):
        raise Forbidden("Only the claimant can attach a receipt.")
    obj = await storage.put(c, tx, data, filename=filename, purpose="receipt", uploaded_by=p.user_id, allowed=DOCUMENT_TYPES)
    await tx.execute("UPDATE expense_claims SET receipt_object_id = %(o)s WHERE org_id = app.current_org() AND id = %(i)s",
                     {"o": obj["id"], "i": claim_id})
    flags = await refresh_flags(tx, claim_id)
    await tx.audit("people.claim_receipt_attached", "expense_claim", claim_id,
                   {"sha256": obj["sha256"], "flags": [f["code"] for f in flags]})
    return await get_claim(tx, p, claim_id)


async def get_claim_receipt(c: Container, tx: Tx, p: Principal, claim_id: uuid.UUID) -> tuple[bytes, dict[str, Any]]:
    claim = await get_claim(tx, p, claim_id)
    if claim["receipt_object_id"] is None:
        raise NotFound("No receipt is attached to this claim.")
    data, meta = await storage.get(c, tx, claim["receipt_object_id"])
    await tx.audit(
        "people.claim_receipt_downloaded",
        "expense_claim",
        claim_id,
        {"object_id": str(claim["receipt_object_id"]), "sha256": meta["sha256"]},
    )
    return data, meta


async def get_claim(tx: Tx, p: Principal, claim_id: uuid.UUID) -> dict[str, Any]:
    row = await tx.fetch_one(
        "SELECT ec.*, u.full_name AS claimant_name FROM expense_claims ec "
        "JOIN users u ON u.id = ec.claimant_user_id WHERE ec.org_id = app.current_org() AND ec.id = %(i)s",
        {"i": claim_id},
    )
    if row is None:
        raise NotFound("Expense claim not found.")
    if not (p.can("payroll.claims.manage") or p.can("payroll.read") or row["claimant_user_id"] == p.user_id):
        raise Forbidden("You cannot view this expense claim.")
    row["lines"] = await tx.fetch_all(
        "SELECT cl.*, a.code AS account_code, a.name AS account_name FROM expense_claim_lines cl "
        "JOIN accounts a ON a.org_id = cl.org_id AND a.id = cl.account_id "
        "WHERE cl.org_id = app.current_org() AND cl.claim_id = %(i)s ORDER BY cl.line_no",
        {"i": claim_id},
    )
    return row


async def list_claims(tx: Tx, p: Principal, *, limit: int = 50, offset: int = 0) -> dict[str, Any]:
    clauses = ["ec.org_id = app.current_org()"]
    params: dict[str, Any] = {"l": max(1, min(limit, 200)), "o": max(0, offset), "u": p.user_id}
    if not (p.can("payroll.claims.manage") or p.can("payroll.read")):
        clauses.append("ec.claimant_user_id = %(u)s")
    rows = await tx.fetch_all(
        "SELECT ec.*, u.full_name AS claimant_name, count(*) OVER () AS total FROM expense_claims ec "  # noqa: S608
        f"JOIN users u ON u.id = ec.claimant_user_id WHERE {' AND '.join(clauses)} "
        "ORDER BY ec.claim_date DESC, ec.created_at DESC LIMIT %(l)s OFFSET %(o)s",
        params,
    )
    return common.paged(rows)


def _claim_snapshot(claim: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(claim["id"]),
        "claim_date": claim["claim_date"].isoformat(),
        "total_minor": int(claim["total_minor"]),
        "lines": [[ln["line_no"], str(ln["account_id"]), int(ln["amount_minor"])] for ln in claim["lines"]],
    }


async def submit_claim(tx: Tx, p: Principal, claim_id: uuid.UUID) -> dict[str, Any]:
    claim = await get_claim(tx, p, claim_id)
    if claim["status"] not in ("draft", "rejected"):
        raise Conflict("Only draft or rejected claims can be submitted.", code="invalid_status")
    flags = await refresh_flags(tx, claim_id)
    blocking = [f for f in flags if f["severity"] == "block"]
    if blocking:
        raise Invalid(blocking[0]["message"], code=blocking[0]["code"], details={"flags": blocking})
    await tx.execute("UPDATE expense_claims SET status = 'submitted' WHERE org_id = app.current_org() AND id = %(i)s", {"i": claim_id})
    req = await approvals.submit(
        tx,
        p,
        Submission(
            subject_type="expense_claim",
            subject_id=claim_id,
            title=f"Expense claim: {claim['title']}",
            amount_minor=int(claim["total_minor"]),
            entity_id=claim["entity_id"],
            payload=_claim_snapshot(claim),
            summary={"claimant": claim["claimant_name"], "total_minor": int(claim["total_minor"]),
                     "currency": claim["currency"], "flags": [f["message"] for f in flags]},
        ),
    )
    await tx.execute(
        "UPDATE expense_claims SET approval_request_id = %(r)s WHERE org_id = app.current_org() AND id = %(i)s",
        {"r": req["id"], "i": claim_id},
    )
    return await get_claim(tx, p, claim_id)


@approvals.on_approved("expense_claim")
async def _post_claim(tx: Tx, request: dict[str, Any], actor: Principal | None) -> None:
    row = await tx.fetch_one(
        "SELECT ec.*, u.full_name AS claimant_name FROM expense_claims ec "
        "JOIN users u ON u.id = ec.claimant_user_id WHERE ec.org_id = app.current_org() AND ec.id = %(i)s FOR UPDATE",
        {"i": request["subject_id"]},
    )
    if row is None or row["status"] != "submitted":
        raise Conflict("Expense claim is not awaiting approval.", code="invalid_status")
    lines = await tx.fetch_all(
        "SELECT * FROM expense_claim_lines WHERE org_id = app.current_org() AND claim_id = %(i)s ORDER BY line_no",
        {"i": row["id"]},
    )
    row["lines"] = lines
    approvals.assert_unchanged(request, _claim_snapshot(row))

    jb = JournalBuilder(
        entry_date=row["claim_date"],
        narration=f"Expense claim — {row['title']} ({row['claimant_name']})",
        source_type="expense_claim",
        source_id=row["id"],
        idempotency_key=f"expense_claim:{row['id']}",
        entity_id=row["entity_id"],
    )
    for ln in lines:
        jb.debit(str(ln["account_id"]), int(ln["amount_minor"]), cost_center_id=ln["cost_center_id"], project_id=ln["project_id"])
    jb.credit("reimbursements_payable", int(row["total_minor"]))
    entry_id = await ledger.post(tx, jb.build(), approval_request_id=request["id"])
    await tx.execute(
        "UPDATE expense_claims SET status = 'posted', posted_entry_id = %(e)s WHERE org_id = app.current_org() AND id = %(i)s",
        {"e": entry_id, "i": row["id"]},
    )
    await tx.audit("people.claim_posted", "expense_claim", row["id"], {"entry_id": str(entry_id)})


@approvals.on_rejected("expense_claim")
async def _reject_claim(tx: Tx, request: dict[str, Any], actor: Principal | None) -> None:
    await tx.execute(
        "UPDATE expense_claims SET status = 'rejected' WHERE org_id = app.current_org() AND id = %(i)s AND status = 'submitted'",
        {"i": request["subject_id"]},
    )


async def payout_claim(tx: Tx, p: Principal, claim_id: uuid.UUID, body: PayoutIn) -> dict[str, Any]:
    claim = await get_claim(tx, p, claim_id)
    if claim["status"] != "posted" or claim["settlement_mode"] != "direct":
        raise Conflict("Only posted direct-settlement claims can be paid out.", code="invalid_status")
    bank = await common.require_account(tx, body.bank_account_id or "bank_primary", types=("asset",))
    payout = int(claim["total_minor"])
    rate = None
    if claim["currency"] != "INR":
        rate = body.fx_rate_e8 or await _latest_rate(tx, claim["currency"], body.paid_on)
        payout = convert(int(claim["txn_total_minor"]), rate)
    snap = {"claim_id": str(claim_id), "bank_account_id": str(bank["id"]), "paid_on": body.paid_on.isoformat(),
            "amount_minor": int(claim["total_minor"]), "payout_minor": payout, "fx_rate_e8": rate}
    # Store the payout terms first: in a solo workspace the approval (and its handler) runs inside submit().
    await tx.execute(
        "UPDATE expense_claims SET paid_on = %(d)s, payout_fx_rate_e8 = %(rate)s, payout_minor = %(pm)s "
        "WHERE org_id = app.current_org() AND id = %(i)s", {"d": body.paid_on, "rate": rate, "pm": payout, "i": claim_id})
    req = await approvals.submit(
        tx,
        p,
        Submission(
            subject_type="expense_claim_payout",
            subject_id=claim_id,
            title=f"Reimburse {claim['claimant_name']}: {claim['title']}",
            amount_minor=int(claim["total_minor"]),
            entity_id=claim["entity_id"],
            payload=snap,
            summary=snap,
        ),
    )
    await tx.execute(
        "UPDATE expense_claims SET payout_approval_id = %(r)s WHERE org_id = app.current_org() AND id = %(i)s",
        {"r": req["id"], "i": claim_id},
    )
    return await get_claim(tx, p, claim_id)


@approvals.on_approved("expense_claim_payout")
async def _post_claim_payout(tx: Tx, request: dict[str, Any], actor: Principal | None) -> None:
    row = await tx.fetch_one(
        "SELECT * FROM expense_claims WHERE org_id = app.current_org() AND id = %(i)s FOR UPDATE",
        {"i": request["subject_id"]},
    )
    if row is None or row["status"] != "posted":
        raise Conflict("Claim is not ready for payout.", code="invalid_status")
    payload = request["summary"]
    approvals.assert_unchanged(request, {
        "claim_id": str(row["id"]),
        "bank_account_id": str(payload["bank_account_id"]),
        "paid_on": str(payload["paid_on"]),
        "amount_minor": int(row["total_minor"]),
        "payout_minor": int(row["payout_minor"] or row["total_minor"]),
        "fx_rate_e8": row["payout_fx_rate_e8"],
    })
    booked, paid = int(row["total_minor"]), int(row["payout_minor"] or row["total_minor"])
    jb = JournalBuilder(
        entry_date=date.fromisoformat(payload["paid_on"]),
        narration=f"Reimbursement payout — {row['title']}",
        source_type="expense_claim_payout",
        source_id=row["id"],
        idempotency_key=f"expense_claim_payout:{row['id']}",
        entity_id=row["entity_id"],
    )
    jb.debit("reimbursements_payable", booked)
    jb.credit(str(payload["bank_account_id"]), paid)
    if paid > booked:  # the rupee weakened between booking and payout
        jb.debit("fx_loss_realized", paid - booked)
    elif booked > paid:
        jb.credit("fx_gain_realized", booked - paid)
    entry_id = await ledger.post(tx, jb.build(), approval_request_id=request["id"])
    await tx.execute(
        "UPDATE expense_claims SET status = 'paid', payout_entry_id = %(e)s WHERE org_id = app.current_org() AND id = %(i)s",
        {"e": entry_id, "i": row["id"]},
    )
    await tx.audit("people.claim_paid", "expense_claim", row["id"], {"entry_id": str(entry_id)})
