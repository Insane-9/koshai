"""Payroll adjustment providers and capture consumers for the people module."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any

from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.deps import Principal
from koshai.core.registry import CAPTURE_CONSUMERS
from koshai.modules.payroll.adjustments import (
    Adjustment,
    AppliedAdjustment,
    FinalisedPayslip,
    PayPeriod,
    adjustment_provider,
    on_payslip_finalised,
)
from koshai.modules.people import service


@adjustment_provider("salary_advance")
async def _advance_instalments(tx: Tx, employee: dict[str, Any], period: PayPeriod) -> list[Adjustment]:
    rows = await tx.fetch_all(
        "SELECT id, amount_minor, instalment_minor, recovered_minor FROM salary_advances "
        "WHERE org_id = app.current_org() AND employee_id = %(e)s AND status = 'disbursed' "
        "AND disbursed_on <= %(end)s AND recovered_minor < amount_minor ORDER BY disbursed_on, created_at",
        {"e": employee["id"], "end": period.end},
    )
    out: list[Adjustment] = []
    for r in rows:
        remaining = int(r["amount_minor"]) - int(r["recovered_minor"])
        ask = remaining if period.kind == "fnf" else min(int(r["instalment_minor"]), remaining)
        if ask > 0:
            out.append(Adjustment(
                kind="deduction",
                code="SALARY_ADVANCE",
                label="Salary advance recovery",
                amount_minor=ask,
                cap_priority=20,
                reference_type="salary_advance",
                reference_id=r["id"],
                account="employee_advances",
            ))
    return out


@on_payslip_finalised("salary_advance")
async def _record_advance_recovery(tx: Tx, payslip: FinalisedPayslip, applied: list[AppliedAdjustment]) -> None:
    for item in applied:
        adv_id = uuid.UUID(str(item.adjustment.reference_id))
        if item.applied_minor > 0:
            src = "fnf" if payslip.period.kind == "fnf" else "payroll"
            await tx.execute(
                "INSERT INTO advance_recoveries (org_id, advance_id, payslip_id, amount_minor, recovered_on, source) "
                "VALUES (app.current_org(), %(a)s, %(p)s, %(amt)s, %(on)s, %(src)s)",
                {"a": adv_id, "p": payslip.payslip_id, "amt": item.applied_minor, "on": payslip.period.end, "src": src},
            )
            await tx.execute(
                "UPDATE salary_advances SET recovered_minor = recovered_minor + %(amt)s, "
                " status = CASE WHEN recovered_minor + %(amt)s >= amount_minor THEN 'settled' "
                "               WHEN %(src)s = 'fnf' THEN 'shortfall' ELSE status END "
                "WHERE org_id = app.current_org() AND id = %(a)s",
                {"amt": item.applied_minor, "src": src, "a": adv_id},
            )


@adjustment_provider("expense_claim")
async def _payroll_claims(tx: Tx, employee: dict[str, Any], period: PayPeriod) -> list[Adjustment]:
    rows = await tx.fetch_all(
        "SELECT id, title, total_minor FROM expense_claims "
        "WHERE org_id = app.current_org() AND employee_id = %(e)s AND settlement_mode = 'payroll' "
        "AND status = 'posted' AND claim_date <= %(end)s ORDER BY claim_date, created_at",
        {"e": employee["id"], "end": period.end},
    )
    return [
        Adjustment(
            kind="earning",
            code="REIMBURSEMENT",
            label=f"Expense claim: {r['title']}"[:80],
            amount_minor=int(r["total_minor"]),
            taxable=False,
            reference_type="expense_claim",
            reference_id=r["id"],
            account="reimbursements_payable",
        )
        for r in rows
    ]


@on_payslip_finalised("expense_claim")
async def _mark_claim_paid(tx: Tx, payslip: FinalisedPayslip, applied: list[AppliedAdjustment]) -> None:
    for item in applied:
        if item.applied_minor > 0:
            await tx.execute(
                "UPDATE expense_claims SET status = 'paid', paid_on = %(on)s "
                "WHERE org_id = app.current_org() AND id = %(id)s AND status = 'posted'",
                {"on": payslip.period.end, "id": uuid.UUID(str(item.adjustment.reference_id))},
            )


async def _consume_capture_claim(c: Container, tx: Tx, p: Principal, draft: dict[str, Any]) -> dict[str, Any]:
    intent = draft["intent"]
    cat = intent.get("category_account") or {}
    claim = await service.create_claim(
        tx,
        p,
        service.ClaimIn(
            title=intent.get("memo") or intent.get("counterparty") or "Captured expense claim",
            claim_date=date.fromisoformat(intent["entry_date"]),
            receipt_object_id=draft.get("document_object_id"),
            lines=[
                service.ClaimLineIn(
                    description=intent.get("memo") or "Expense",
                    expense_date=date.fromisoformat(intent["entry_date"]),
                    account=str(cat.get("id") or "reimbursement_expense"),
                    amount_minor=int(intent["amount_minor"]),
                )
            ],
        ),
        claimant_user_id=draft["created_by"],
    )
    submitted = await service.submit_claim(tx, p, claim["id"])
    return {
        "type": "expense_claim",
        "id": submitted["id"],
        "status": submitted["status"],
        "posted_entry_id": submitted.get("posted_entry_id"),
        "approval_request_id": submitted.get("approval_request_id"),
    }


CAPTURE_CONSUMERS["claim"] = _consume_capture_claim
