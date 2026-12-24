"""Deterministic journal construction for capture drafts.

Simple, explicit rules — the same input always yields the same entry, balanced to the paisa:

    expense   DR category (+ DR GST input)        CR payment account (bank / cash / card)
    income    DR payment account                   CR revenue (+ CR GST output)
    transfer  DR destination cash account          CR source cash account
    bill      DR category (+ DR GST input)        CR accounts payable          (fallback path)
    invoice   DR accounts receivable               CR revenue (+ CR GST output) (fallback path)
    claim     DR category / reimbursement expense  CR employee reimbursements payable (fallback)

"Fallback" kinds are normally claimed by the commerce / payroll modules through
``CAPTURE_CONSUMERS``; these rules only apply when nobody has.

GST is split with integer arithmetic (``koshai.core.money``). The rate is whatever the
intent carries — stated by the user, read from a document or resolved from a statutory rule
by the service. No rate appears in this file.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from koshai.core.money import allocate, percent_of, round_half_up
from koshai.modules.capture.nlu.intent import EXPENSE_LIKE, CaptureIntent, TaxIntent, WorkspaceContext
from koshai.modules.ledger.service import JournalBuilder, JournalIn

GST_INPUT = {"cgst": "gst_input_cgst", "sgst": "gst_input_sgst", "igst": "gst_input_igst"}
GST_OUTPUT = {"cgst": "gst_output_cgst", "sgst": "gst_output_sgst", "igst": "gst_output_igst"}


@dataclass(frozen=True, slots=True)
class TaxSplit:
    base_minor: int
    tax_minor: int
    gross_minor: int
    components: dict[str, int]  # cgst / sgst / igst -> paise (only non-zero parts)


class NotReady(Exception):
    """The intent is not complete enough to build an entry. ``field`` says what is missing."""

    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field


def split_tax(amount_minor: int, tax: TaxIntent | None) -> TaxSplit:
    """Base / tax / gross for a stated amount. Raises ``NotReady('tax')`` when GST applies but no rate is known."""
    if tax is None or tax.treatment == "none":
        return TaxSplit(amount_minor, 0, amount_minor, {})
    if tax.components:  # explicit amounts read from a document
        components = {k: v for k, v in tax.components.items() if k in GST_INPUT and v > 0}
        total_tax = sum(components.values())
        if tax.treatment == "inclusive":
            if total_tax >= amount_minor:
                raise NotReady("tax", "The tax on this document is not smaller than its total.")
            return TaxSplit(amount_minor - total_tax, total_tax, amount_minor, components)
        return TaxSplit(amount_minor, total_tax, amount_minor + total_tax, components)
    if tax.tax_minor is not None:
        tax_minor = tax.tax_minor
    elif tax.rate_bps is not None:
        if tax.treatment == "inclusive":
            # gross = base × (1 + rate): take the base half-up to the paisa, the tax is the remainder.
            base = round_half_up(Decimal(amount_minor) * 10_000 / Decimal(10_000 + tax.rate_bps))
            tax_minor = amount_minor - base
        else:
            tax_minor = percent_of(amount_minor, tax.rate_bps)
    else:
        raise NotReady("tax", "The GST rate is not known.")
    if tax.treatment == "inclusive":
        if tax_minor >= amount_minor:
            raise NotReady("tax", "The GST amount is not smaller than the total.")
        base, gross = amount_minor - tax_minor, amount_minor
    else:
        base, gross = amount_minor, amount_minor + tax_minor
    if tax_minor == 0:
        return TaxSplit(base, 0, gross, {})
    if tax.supply == "inter":
        components = {"igst": tax_minor}
    else:  # intra-state: CGST and SGST in equal halves; an odd paisa goes to CGST
        cgst, sgst = allocate(tax_minor, [1, 1])
        components = {"cgst": cgst, "sgst": sgst}
    return TaxSplit(base, tax_minor, gross, {k: v for k, v in components.items() if v > 0})


def narration(intent: CaptureIntent) -> str:
    labels = {"expense": "Paid", "income": "Received", "transfer": "Transfer", "bill": "Bill", "invoice": "Invoice",
              "claim": "Expense claim"}
    parts = [labels.get(intent.kind, "Entry")]
    if intent.kind == "transfer" and intent.payment_account and intent.transfer_to_account:
        parts.append(f"{intent.payment_account.name} → {intent.transfer_to_account.name}")
    elif intent.counterparty:
        parts.append(intent.counterparty)
    if intent.reference:
        parts.append(f"#{intent.reference}")
    if intent.category_account and intent.kind != "transfer":
        parts.append(f"· {intent.category_account.name}")
    text = " ".join(parts)
    return text[:200]


def build_journal(intent: CaptureIntent, ctx: WorkspaceContext, *, draft_id: uuid.UUID, source: str) -> JournalIn:
    """The balanced entry this intent describes. Raises ``NotReady`` naming the first missing field."""
    kind = intent.kind
    if kind not in ("expense", "income", "transfer", "bill", "invoice", "claim"):
        raise NotReady("kind", "This capture does not describe a transaction.")
    if intent.amount_minor is None:
        raise NotReady("amount_minor", "The amount is missing.")
    if intent.entry_date is None:
        raise NotReady("entry_date", "The date is missing.")

    def need(ref: Any, field: str, message: str) -> str:
        if ref is None or ctx.account(ref.id) is None:
            raise NotReady(field, message)
        return str(ref.id)

    def system(key: str) -> str:
        account = ctx.by_key(key)
        if account is None:
            raise NotReady("category_account", f"This workspace has no '{key}' account.")
        return str(account.id)

    dims: dict[str, Any] = {}
    if intent.cost_center_id is not None:
        dims["cost_center_id"] = intent.cost_center_id
    if intent.project_id is not None:
        dims["project_id"] = intent.project_id
    memo = (intent.memo or "")[:500] or None
    jb = JournalBuilder(entry_date=intent.entry_date, narration=narration(intent), source_type="capture",
                        source_id=draft_id, idempotency_key=f"capture:{draft_id}",
                        metadata={"capture_draft_id": str(draft_id), "capture_source": source, "capture_kind": kind})

    if kind == "transfer":
        source_account = need(intent.payment_account, "payment_account", "Which account did the money leave?")
        target_account = need(intent.transfer_to_account, "transfer_to_account", "Which account did the money go to?")
        if source_account == target_account:
            raise NotReady("transfer_to_account", "A transfer needs two different accounts.")
        jb.debit(target_account, intent.amount_minor, memo=memo)
        jb.credit(source_account, intent.amount_minor)
        return jb.build()

    split = split_tax(intent.amount_minor, intent.tax)
    if kind in EXPENSE_LIKE:
        if kind == "claim" and intent.category_account is None:
            category = system("reimbursement_expense")
        else:
            category = need(intent.category_account, "category_account", "Which expense account is this?")
        jb.debit(category, split.base_minor, memo=memo, **dims)
        for part, amount in split.components.items():
            jb.debit(system(GST_INPUT[part]), amount)
        if kind == "expense":
            jb.credit(need(intent.payment_account, "payment_account", "Which account was this paid from?"), split.gross_minor)
        elif kind == "bill":
            jb.credit(system("accounts_payable"), split.gross_minor)
        else:
            jb.credit(system("reimbursements_payable"), split.gross_minor)
    else:  # income, invoice
        if kind == "income":
            jb.debit(need(intent.payment_account, "payment_account", "Which account received the money?"), split.gross_minor)
        else:
            jb.debit(system("accounts_receivable"), split.gross_minor)
        jb.credit(need(intent.category_account, "category_account", "Which income account is this?"), split.base_minor,
                  memo=memo, **dims)
        for part, amount in split.components.items():
            jb.credit(system(GST_OUTPUT[part]), amount)
    return jb.build()


def preview(journal: JournalIn, ctx: WorkspaceContext) -> dict[str, Any]:
    """What the reviewer sees: the entry with account codes and names resolved."""
    lines = []
    for line in journal.lines:
        account = ctx.account(line.account)
        lines.append({
            "account_id": line.account, "account_code": account.code if account else None,
            "account_name": account.name if account else None, "debit_minor": line.debit_minor,
            "credit_minor": line.credit_minor, "memo": line.memo,
            "cost_center_id": str(line.cost_center_id) if line.cost_center_id else None,
            "project_id": str(line.project_id) if line.project_id else None,
        })
    return {"entry_date": journal.entry_date.isoformat(), "narration": journal.narration, "lines": lines,
            "total_minor": journal.total_minor}
