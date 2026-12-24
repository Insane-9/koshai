"""Cards API: registry, statement import, reconciliation, subscriptions and alerts.

Every request body derives from ``CardSafeModel``: unknown fields (``cvv``, ``expiry`` …) are refused
and a full card number in any field is rejected before a handler runs. Form uploads get the same
screening by hand. Static paths are declared before ``/cards/{card_id}`` so they are never shadowed.
"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, File, Form, Response, UploadFile
from pydantic import Field, StringConstraints, ValidationError, model_validator

from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.deps import Principal, container, require, tenant_tx
from koshai.core.errors import Invalid
from koshai.modules.commerce import cards
from koshai.modules.commerce import statements as st
from koshai.modules.commerce.common import CARD_NUMBER_MESSAGE, CardSafeModel, Note, PositivePaise

router = APIRouter(tags=["cards"])

READ = "commerce.read"
MANAGE = "commerce.cards.manage"

Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
Last4 = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[0-9]{4}$")]
AccountRef = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
Reference = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=140)]
Memo = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
Network = Literal["visa", "mastercard", "rupay", "amex", "diners", "other"]
TxnStatus = Literal["unmatched", "suggested", "matched", "pending_approval", "expensed", "ignored"]
TxnKind = Literal["charge", "refund", "payment", "fee", "interest"]


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [text for key, item in value.items() for text in (str(key), *_strings(item))]
    if isinstance(value, list | tuple):
        return [text for item in value for text in _strings(item)]
    return []


class CardBody(CardSafeModel):
    """``CardSafeModel`` plus the group-aware screen: '4111 1111 1111 1111 250' is caught as well."""

    @model_validator(mode="before")
    @classmethod
    def _no_card_number_in_free_text(cls, data: Any) -> Any:
        if any(st.has_card_number(text) for text in _strings(data)):
            raise ValueError(CARD_NUMBER_MESSAGE)  # carries no part of the input
        return data


class CardIn(CardBody):
    nickname: Label
    last4: Last4 = Field(description="The last four digits only. A full card number is rejected.")
    issuer: Label
    network: Network = "other"
    entity_id: uuid.UUID | None = None
    holder_user_id: uuid.UUID | None = None
    holder_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)] | None = None
    statement_day: int | None = Field(default=None, ge=1, le=31)
    credit_limit_minor: PositivePaise | None = None
    liability_account: AccountRef | None = Field(default=None, description="Account id, system_key or code")


class CardPatch(CardBody):
    nickname: Label | None = None
    issuer: Label | None = None
    network: Network | None = None
    holder_user_id: uuid.UUID | None = None
    holder_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)] | None = None
    statement_day: int | None = Field(default=None, ge=1, le=31)
    credit_limit_minor: PositivePaise | None = None
    liability_account: AccountRef | None = None
    status: Literal["active", "closed"] | None = None


class TransactionPatch(CardBody):
    kind: TxnKind | None = None
    ignored: bool | None = None
    memo: Memo | None = None


class ExpenseIn(CardBody):
    account: AccountRef = Field(description="Expense (or asset) account: id, system_key or code")
    cost_center_id: uuid.UUID | None = None
    memo: Memo | None = None


class RefundIn(CardBody):
    original_transaction_id: uuid.UUID | None = None
    account: AccountRef | None = None
    memo: Memo | None = None


class UnmatchIn(CardBody):
    reason: Memo | None = None


class CardPaymentIn(CardBody):
    amount_minor: PositivePaise
    paid_on: date
    bank_account: AccountRef | None = Field(default=None, description="Defaults to the primary bank account")
    statement_id: uuid.UUID | None = None
    reference: Reference | None = None


class ResolveIn(CardBody):
    note: Note | None = None


def _parse_mapping(raw: str | None) -> st.CsvMapping | None:
    if raw is None or not raw.strip():
        return None
    try:
        return st.CsvMapping.model_validate_json(raw)
    except ValidationError as exc:
        # Messages only — never the submitted values.
        problems = [{"field": ".".join(str(p) for p in e["loc"]), "message": e["msg"]} for e in exc.errors()]
        raise Invalid("The column mapping is not valid.", code="invalid_mapping", details={"fields": problems}) from None


# --- transactions (static paths first) ---------------------------------------------------------


@router.get("/cards/transactions")
async def list_transactions(
    card_id: uuid.UUID | None = None, statement_id: uuid.UUID | None = None, status: TxnStatus | None = None,
    kind: TxnKind | None = None, unreceipted: bool = False, date_from: date | None = None, date_to: date | None = None,
    q: Annotated[str, StringConstraints(max_length=100)] | None = None, limit: int = 50, offset: int = 0,
    p: Principal = Depends(require(READ)), tx: Tx = Depends(tenant_tx, scope="function"),
) -> dict[str, Any]:
    """Card transactions. ``unreceipted=true`` lists purchases with no receipt and no attached bill."""
    return await cards.list_transactions(tx, card_id=card_id, statement_id=statement_id, status=status, kind=kind,
                                         unreceipted=unreceipted, date_from=date_from, date_to=date_to, q=q,
                                         limit=limit, offset=offset)


@router.get("/cards/transactions/{transaction_id}")
async def get_transaction(transaction_id: uuid.UUID, p: Principal = Depends(require(READ)),
                          tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await cards.get_transaction(tx, transaction_id)


@router.patch("/cards/transactions/{transaction_id}")
async def update_transaction(transaction_id: uuid.UUID, body: TransactionPatch,
                             p: Principal = Depends(require(MANAGE)), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Re-classify (charge / fee / interest, refund / payment), ignore or annotate a transaction."""
    return await cards.update_transaction(tx, p, transaction_id, kind=body.kind, ignored=body.ignored, memo=body.memo)


@router.post("/cards/transactions/{transaction_id}/confirm-match")
async def confirm_match(transaction_id: uuid.UUID, p: Principal = Depends(require(MANAGE)),
                        tx: Tx = Depends(tenant_tx, scope="function"), c: Container = Depends(container)) -> dict[str, Any]:
    """Accept the suggested match. A bill match pays the bill from the card and needs a fresh TOTP check."""
    return await cards.confirm_match(tx, c, p, transaction_id)


@router.post("/cards/transactions/{transaction_id}/unmatch")
async def unmatch(transaction_id: uuid.UUID, body: UnmatchIn | None = None, p: Principal = Depends(require(MANAGE)),
                  tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await cards.unmatch(tx, p, transaction_id, body.reason if body else None)


@router.post("/cards/transactions/{transaction_id}/expense", status_code=201)
async def create_expense(transaction_id: uuid.UUID, body: ExpenseIn, p: Principal = Depends(require(MANAGE)),
                         tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """One-click expense from a card transaction (Expense DR / Card payable CR), through approvals."""
    return await cards.submit_expense(tx, p, transaction_id, account=body.account, cost_center_id=body.cost_center_id,
                                      memo=body.memo)


@router.post("/cards/transactions/{transaction_id}/apply-refund", status_code=201)
async def apply_refund(transaction_id: uuid.UUID, body: RefundIn | None = None,
                       p: Principal = Depends(require(MANAGE)), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Credit the refund back to the account the original purchase was booked to, through approvals."""
    body = body or RefundIn()
    return await cards.submit_refund(tx, p, transaction_id, original_transaction_id=body.original_transaction_id,
                                     account=body.account, memo=body.memo)


@router.post("/cards/transactions/{transaction_id}/receipt", status_code=201)
async def attach_receipt(transaction_id: uuid.UUID, file: UploadFile = File(...),
                         p: Principal = Depends(require(MANAGE)), tx: Tx = Depends(tenant_tx, scope="function"),
                         c: Container = Depends(container)) -> dict[str, Any]:
    """Attach a receipt (PDF / image). Reports byte-identical receipts already uploaded by anyone."""
    return await cards.attach_receipt(c, tx, p, transaction_id, data=await file.read(), filename=file.filename)


# --- statements, subscriptions, alerts (static paths) -------------------------------------------


@router.get("/cards/statements/{statement_id}")
async def get_statement(statement_id: uuid.UUID, p: Principal = Depends(require(READ)),
                        tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await cards.get_statement(tx, statement_id)


@router.get("/cards/subscriptions")
async def list_subscriptions(card_id: uuid.UUID | None = None, status: Literal["active", "dismissed"] | None = None,
                             limit: int = 50, offset: int = 0, p: Principal = Depends(require(READ)),
                             tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await cards.list_subscriptions(tx, card_id=card_id, status=status, limit=limit, offset=offset)


@router.post("/cards/subscriptions/{subscription_id}/dismiss")
async def dismiss_subscription(subscription_id: uuid.UUID, p: Principal = Depends(require(MANAGE)),
                               tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Stop anomaly alerts for a merchant that is not really a subscription."""
    return await cards.set_subscription_status(tx, p, subscription_id, "dismissed")


@router.post("/cards/subscriptions/{subscription_id}/restore")
async def restore_subscription(subscription_id: uuid.UUID, p: Principal = Depends(require(MANAGE)),
                               tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await cards.set_subscription_status(tx, p, subscription_id, "active")


@router.get("/cards/alerts")
async def list_alerts(card_id: uuid.UUID | None = None, status: Literal["open", "resolved"] | None = None,
                      kind: Literal["price_change", "duplicate_charge", "limit_utilisation"] | None = None,
                      limit: int = 50, offset: int = 0, p: Principal = Depends(require(READ)),
                      tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await cards.list_alerts(tx, card_id=card_id, status=status, kind=kind, limit=limit, offset=offset)


@router.post("/cards/alerts/{alert_id}/resolve")
async def resolve_alert(alert_id: uuid.UUID, body: ResolveIn | None = None, p: Principal = Depends(require(MANAGE)),
                        tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await cards.resolve_alert(tx, p, alert_id, body.note if body else None)


# --- registry ----------------------------------------------------------------------------------


@router.get("/cards")
async def list_cards(status: Literal["active", "closed"] | None = None, limit: int = 50, offset: int = 0,
                     p: Principal = Depends(require(READ)), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await cards.list_cards(tx, status=status, limit=limit, offset=offset)


@router.post("/cards", status_code=201)
async def create_card(body: CardIn, p: Principal = Depends(require(MANAGE)), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Register a card by its last four digits. No card number, expiry or CVV is accepted — ever."""
    return await cards.create_card(tx, p, **body.model_dump())


@router.get("/cards/{card_id}")
async def get_card(card_id: uuid.UUID, p: Principal = Depends(require(READ)), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await cards.card_view(tx, card_id)


@router.patch("/cards/{card_id}")
async def update_card(card_id: uuid.UUID, body: CardPatch, p: Principal = Depends(require(MANAGE)),
                      tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    changes = body.model_dump(exclude_unset=True)
    for field in ("nickname", "issuer", "network", "status"):
        if field in changes and changes[field] is None:
            raise Invalid(f"'{field}' cannot be cleared.")
    return await cards.update_card(tx, p, card_id, changes)


@router.put("/cards/{card_id}/csv-mapping")
async def save_csv_mapping(card_id: uuid.UUID, body: st.CsvMapping, p: Principal = Depends(require(MANAGE)),
                           tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Save which CSV columns hold the date, description and amount for this card's bank."""
    return await cards.save_mapping(tx, p, card_id, body)


@router.get("/cards/{card_id}/statements")
async def list_statements(card_id: uuid.UUID, limit: int = 50, offset: int = 0, p: Principal = Depends(require(READ)),
                          tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await cards.list_statements(tx, card_id, limit=limit, offset=offset)


@router.post("/cards/{card_id}/statements", status_code=201)
async def import_statement(
    card_id: uuid.UUID, response: Response, file: UploadFile = File(...),
    mapping: Annotated[str | None, Form(description="CsvMapping as JSON; omitted = the card's saved mapping")] = None,
    period_start: Annotated[date | None, Form()] = None, period_end: Annotated[date | None, Form()] = None,
    due_date: Annotated[date | None, Form()] = None,
    closing_balance_minor: Annotated[int | None, Form(ge=-(10**15), le=10**15)] = None,
    remember_mapping: Annotated[bool, Form()] = True,
    p: Principal = Depends(require(MANAGE)), tx: Tx = Depends(tenant_tx, scope="function"), c: Container = Depends(container),
) -> dict[str, Any]:
    """Import a CSV or PDF statement. Re-importing the same or an overlapping statement adds nothing twice."""
    cards.refuse_card_number(mapping, file.filename)
    result = await cards.import_statement(
        c, tx, p, card_id, data=await file.read(), filename=file.filename, mapping=_parse_mapping(mapping),
        period_start=period_start, period_end=period_end, due_date=due_date,
        closing_balance_minor=closing_balance_minor, remember_mapping=remember_mapping)
    if result["idempotent_replay"]:
        response.status_code = 200
    return result


@router.post("/cards/{card_id}/reconcile")
async def reconcile(card_id: uuid.UUID, p: Principal = Depends(require(MANAGE)), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Match open card transactions to ledger entries, payments, bills and earlier purchases (refunds)."""
    return await cards.reconcile(tx, p, card_id)


@router.get("/cards/{card_id}/payments")
async def list_payments(card_id: uuid.UUID, limit: int = 50, offset: int = 0, p: Principal = Depends(require(READ)),
                        tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await cards.list_payments(tx, card_id, limit=limit, offset=offset)


@router.post("/cards/{card_id}/payments", status_code=201)
async def pay_statement(card_id: uuid.UUID, body: CardPaymentIn, p: Principal = Depends(require(MANAGE, step_up=True)),
                        tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Pay the card issuer (Card payable DR / Bank CR). Moves money: fresh TOTP, then approvals."""
    return await cards.submit_payment(tx, p, card_id, amount_minor=body.amount_minor, paid_on=body.paid_on,
                                      bank_account=body.bank_account, statement_id=body.statement_id,
                                      reference=body.reference)
