"""What still needs a human: clarifications, field confidence and the overall score.

Pure functions of the intent — the same rules run after the first analysis, after an edit
and after an answered clarification, so a draft's status never depends on how it got there.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from koshai.core.money import format_inr
from koshai.modules.capture.nlu.intent import (
    AUTO_CONFIRM_THRESHOLD,
    INCOME_LIKE,
    Account,
    CaptureIntent,
    Clarification,
    WorkspaceContext,
    shortlist,
)

REQUIRED: dict[str, tuple[str, ...]] = {
    "expense": ("kind", "amount_minor", "payment_account", "category_account", "entry_date"),
    "income": ("kind", "amount_minor", "payment_account", "category_account", "entry_date"),
    "transfer": ("kind", "amount_minor", "payment_account", "transfer_to_account", "entry_date"),
    "bill": ("kind", "amount_minor", "counterparty", "category_account", "entry_date"),
    "invoice": ("kind", "amount_minor", "counterparty", "category_account", "entry_date"),
    "claim": ("kind", "amount_minor", "entry_date"),
    "note": ("kind",),
    "unknown": ("kind",),
}
PERSONAL_OPTION = "reimbursement"  # payment option: "I paid personally" turns an expense into a claim


@dataclass(slots=True)
class Hints:
    """Options gathered during analysis; lets a question offer the likely answers first."""

    payment_options: list[Account] = field(default_factory=list)
    category_shortlist: list[Account] = field(default_factory=list)
    amount_options: tuple[int, ...] = ()
    amount_reason: str | None = None
    tax_rate_options: list[int] = field(default_factory=list)
    tax_rate_missing: bool = False


@dataclass(slots=True)
class Evaluation:
    clarifications: list[Clarification]
    confidence: float
    low_confidence: bool


def _account_option(account: Account) -> dict[str, Any]:
    kinds = {"cash": "Cash", "bank": "Bank", "card": "Credit card"}
    return {"value": str(account.id), "label": account.name, "hint": f"{kinds.get(account.subtype, account.type.title())} · {account.code}"}


def _present(intent: CaptureIntent, name: str) -> bool:
    if name == "kind":
        return intent.kind != "unknown"
    return getattr(intent, name) is not None


def _carry(previous: list[dict[str, Any]], name: str) -> list[dict[str, Any]]:
    for item in previous:
        if item.get("field") == name and isinstance(item.get("options"), list):
            return [o for o in item["options"] if isinstance(o, dict)]
    return []


def evaluate(intent: CaptureIntent, confidences: dict[str, float], ctx: WorkspaceContext, *,
             hints: Hints | None = None, previous: list[dict[str, Any]] | None = None) -> Evaluation:
    """Open questions (most important first) and the overall confidence (the weakest required field)."""
    hints = hints or Hints()
    previous = previous or []
    kind = intent.kind
    questions: list[Clarification] = []

    if kind == "unknown":
        questions.append(Clarification("kind", "What kind of entry is this?", [
            {"value": "expense", "label": "Money spent", "hint": "An expense you paid"},
            {"value": "income", "label": "Money received", "hint": "A sale or other income"},
            {"value": "transfer", "label": "Transfer", "hint": "Between your own cash and bank accounts"},
            {"value": "note", "label": "Just a note", "hint": "No money moved"}]))
        return Evaluation(questions, 0.0, True)
    if kind == "note":
        score = confidences.get("kind", 0.0)
        return Evaluation([], score, score < AUTO_CONFIRM_THRESHOLD)

    if intent.amount_minor is None:
        options = [{"value": str(v), "label": format_inr(v), "hint": None} for v in hints.amount_options]
        options = options or _carry(previous, "amount_minor")
        question = "Which amount is it?" if options else "What was the amount?"
        if hints.amount_reason == "fraction_without_unit":
            question = "That amount needs a unit (hundred, thousand, lakh?). What was the amount?"
            options = []
        questions.append(Clarification("amount_minor", question, options))
    if kind in ("bill", "invoice") and not intent.counterparty:
        questions.append(Clarification("counterparty", "Who is the vendor?" if kind == "bill" else "Who is the customer?"))
    if kind == "transfer":
        pool = [_account_option(a) for a in ctx.payment_accounts if a.is_cash]
        if intent.payment_account is None:
            questions.append(Clarification("payment_account", "Which account did the money leave?", pool))
        if intent.transfer_to_account is None:
            questions.append(Clarification("transfer_to_account", "Which account did the money go to?", pool))
    if kind in ("expense", "income") and intent.payment_account is None:
        accounts = hints.payment_options or ctx.payment_accounts
        if kind == "income":
            accounts = [a for a in accounts if a.is_cash] or [a for a in ctx.payment_accounts if a.is_cash]
        options = [_account_option(a) for a in accounts] or _carry(previous, "payment_account")
        if kind == "expense":
            options = [o for o in options if o["value"] != PERSONAL_OPTION]
            options.append({"value": PERSONAL_OPTION, "label": "I paid personally",
                            "hint": "Record as an expense claim to be reimbursed"})
        questions.append(Clarification(
            "payment_account", "Which account was this paid from?" if kind == "expense" else "Which account received it?",
            options))
    if kind in ("expense", "income", "bill", "invoice") and intent.category_account is None:
        accounts = hints.category_shortlist
        options = [_account_option(a) for a in accounts] or _carry(previous, "category_account")
        if not options:
            options = [_account_option(a) for a in shortlist(kind, ctx, [])]
        questions.append(Clarification(
            "category_account", "Which income account is this?" if kind in INCOME_LIKE else "What was this for?", options))
    if hints.tax_rate_missing and intent.tax is not None and intent.tax.treatment != "none":
        options = [{"value": str(bps), "label": f"{bps / 100:g}%", "hint": None} for bps in hints.tax_rate_options]
        questions.append(Clarification("tax_rate_bps", "What GST rate applies?", options or _carry(previous, "tax_rate_bps")))

    required = REQUIRED[kind]
    scores = [confidences.get(name, 0.0) if _present(intent, name) else 0.0 for name in required]
    if intent.tax is not None and intent.tax.treatment != "none":
        scores.append(0.0 if hints.tax_rate_missing else confidences.get("tax", 0.9))
    overall = max(0.0, min(1.0, *scores)) if scores else 0.0
    return Evaluation(questions, overall, overall < AUTO_CONFIRM_THRESHOLD)
