"""Payments & receipts: vendor settlements, customer collections, TDS-netted settlement,
on-account advances and realised FX.

    receipt, client deducted TDS      Bank DR 90,000 · TDS Receivable DR 10,000 · AR CR 1,00,000
    vendor payment, TDS withheld      AP DR 1,00,000 · Bank CR 90,000 · TDS Payable CR 10,000
    money with no document yet        … · Customer Advances CR  /  Vendor Advances DR
    foreign-currency settlement       document relieved at its own rate, cash booked at the
                                      settlement rate, difference to fx_gain_realized / fx_loss_realized

Rules
* An allocation can never settle more than a document has outstanding. Availability is checked
  under a row lock when the payment is created (counting other payments still awaiting approval)
  and again inside the approval handler immediately before posting; the database CHECK
  ``settled_minor <= total_minor`` is the last line of defence.
* TDS on a vendor payment is not typed in: it is the share of the bill's determined TDS that this
  payment settles.
* Payments to a frozen or unverified vendor are refused, at creation and again at posting.
* ``record_receipt`` is the idempotent entry point for payment-gateway webhooks.
"""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from typing import Any

from pydantic import Field, model_validator

from koshai.core.container import Container
from koshai.core.db import J, Tx
from koshai.core.deps import Principal
from koshai.core.errors import Conflict, Invalid, NotFound
from koshai.core.money import allocate, round_half_up
from koshai.modules.approvals import engine as approvals
from koshai.modules.approvals.engine import Submission
from koshai.modules.commerce import bills, common, parties
from koshai.modules.commerce.common import FxRate, Note, Paise, PositivePaise, StrictModel
from koshai.modules.ledger import service as ledger
from koshai.modules.ledger.service import JournalBuilder

CONTROL = {"outbound": "accounts_payable", "inbound": "accounts_receivable"}
ADVANCE = {"outbound": "vendor_advances", "inbound": "customer_advances"}
PARTY_KIND = {"outbound": "vendor", "inbound": "customer"}


class AllocationIn(StrictModel):
    bill_id: uuid.UUID | None = None
    invoice_id: uuid.UUID | None = None
    amount_minor: Paise = Field(description="Cash applied to the document, in the document currency")
    tds_minor: Paise = Field(default=0, description="Receipts: TDS the customer deducted. Vendor payments: leave 0, "
                                                    "it is derived from the bill.")


class PaymentIn(StrictModel):
    direction: str = Field(pattern=r"^(outbound|inbound)$")
    party_id: uuid.UUID
    entity_id: uuid.UUID | None = None
    payment_date: date
    account_id: uuid.UUID | None = None
    account: str | None = Field(default=None, max_length=64, description="Account id, system_key or code")
    amount_minor: PositivePaise
    base_amount_minor: PositivePaise | None = Field(default=None, description="INR that actually moved (FX only)")
    currency: common.Currency | None = None
    fx_rate_e8: FxRate | None = None
    fee_minor: Paise = 0
    method: str = Field(default="bank_transfer", pattern=r"^(bank_transfer|upi|cheque|cash|card|gateway|other)$")
    reference: str | None = Field(default=None, max_length=140)
    idempotency_key: str | None = Field(default=None, min_length=8, max_length=200)
    notes: Note | None = None
    allocations: list[AllocationIn] = Field(default_factory=list, max_length=200)

    @model_validator(mode="after")
    def _shape(self) -> PaymentIn:
        seen: set[uuid.UUID] = set()
        for alloc in self.allocations:
            if (alloc.bill_id is None) == (alloc.invoice_id is None):
                raise ValueError("each allocation references either a bill or an invoice")
            ref = alloc.bill_id or alloc.invoice_id
            assert ref is not None
            if ref in seen:
                raise ValueError("a document appears twice in the allocations")
            seen.add(ref)
        return self


class ApplyAdvanceIn(StrictModel):
    bill_id: uuid.UUID | None = None
    invoice_id: uuid.UUID | None = None
    amount_minor: PositivePaise
    applied_on: date | None = None

    @model_validator(mode="after")
    def _one(self) -> ApplyAdvanceIn:
        if (self.bill_id is None) == (self.invoice_id is None):
            raise ValueError("apply the advance to either a bill or an invoice")
        return self


# ---------------------------------------------------------------------------------------
# Documents under lock
# ---------------------------------------------------------------------------------------
async def _lock_doc(tx: Tx, *, bill_id: uuid.UUID | None, invoice_id: uuid.UUID | None) -> dict[str, Any] | None:
    if bill_id is not None:
        row = await tx.fetch_one(
            "SELECT id, vendor_id AS party_id, invoice_number AS number, bill_date AS doc_date, currency, fx_rate_e8, "
            "       total_minor, settled_minor, base_total_minor, base_settled_minor, tds_minor, tds_withheld_minor, "
            "       status, 'bill' AS doc_type FROM bills WHERE org_id = app.current_org() AND id = %(i)s FOR UPDATE",
            {"i": bill_id})
    else:
        row = await tx.fetch_one(
            "SELECT id, customer_id AS party_id, number, invoice_date AS doc_date, currency, fx_rate_e8, total_minor, "
            "       settled_minor, base_total_minor, base_settled_minor, 0::bigint AS tds_minor, "
            "       0::bigint AS tds_withheld_minor, status, doc_type FROM invoices "
            "WHERE org_id = app.current_org() AND id = %(i)s FOR UPDATE", {"i": invoice_id})
    return row


async def _reserved(tx: Tx, doc: dict[str, Any], exclude_payment: uuid.UUID | None = None) -> tuple[int, int]:
    """(settled, tds) held by allocations that are still waiting for approval."""
    column = "bill_id" if doc["doc_type"] == "bill" else "invoice_id"
    row = await tx.fetch_one(
        f"SELECT coalesce(sum(settled_minor), 0) AS s, coalesce(sum(tds_minor), 0) AS t FROM payment_allocations "  # noqa: S608
        f"WHERE org_id = app.current_org() AND {column} = %(d)s AND status = 'pending' "
        "AND payment_id IS DISTINCT FROM %(x)s", {"d": doc["id"], "x": exclude_payment})
    assert row is not None
    return int(row["s"]), int(row["t"])


def _doc_label(doc: dict[str, Any]) -> str:
    return f"{doc['doc_type'].replace('_', ' ')} {doc['number'] or ''}".strip()


async def _prepare_allocations(tx: Tx, *, direction: str, party_id: uuid.UUID, currency: str, amount_minor: int,
                               payment_date: date, allocations: list[AllocationIn]) -> list[dict[str, Any]]:
    prepared: list[dict[str, Any]] = []
    # Always lock documents in id order: two payments touching the same documents cannot deadlock.
    for alloc in sorted(allocations, key=lambda a: str(a.bill_id or a.invoice_id)):
        if direction == "outbound" and alloc.bill_id is None:
            raise Invalid("A vendor payment is allocated to bills.", code="wrong_document_type")
        if direction == "inbound" and alloc.invoice_id is None:
            raise Invalid("A customer receipt is allocated to invoices.", code="wrong_document_type")
        doc = await _lock_doc(tx, bill_id=alloc.bill_id, invoice_id=alloc.invoice_id)
        if doc is None or doc["party_id"] != party_id:
            raise Invalid("An allocated document does not exist for this party.", code="unknown_document")
        if doc["status"] != "posted" or doc["doc_type"] == "credit_note":
            raise Invalid(f"The {_doc_label(doc)} is not an open posted document.", code="document_not_open")
        if doc["currency"] != currency:
            raise Invalid(f"The {_doc_label(doc)} is in {doc['currency']}; the payment is in {currency}.",
                          code="currency_mismatch")
        if payment_date < doc["doc_date"]:
            raise Invalid(f"The payment is dated before the {_doc_label(doc)}. Record it on account instead.",
                          code="payment_before_document")
        held, held_tds = await _reserved(tx, doc)
        available = doc["total_minor"] - doc["settled_minor"] - held
        tds = alloc.tds_minor
        if direction == "outbound":
            tds_left = max(0, doc["tds_minor"] - doc["tds_withheld_minor"] - held_tds)
            cash_payable = available - tds_left
            if tds > tds_left:
                raise Invalid(f"TDS on the {_doc_label(doc)} is more than the bill carries.", code="tds_exceeds_bill")
            if tds == 0 and tds_left > 0:
                if alloc.amount_minor >= cash_payable:
                    tds = tds_left
                elif cash_payable > 0:
                    tds = round_half_up(Decimal(tds_left) * alloc.amount_minor / cash_payable)
        if tds and currency != common.BASE_CURRENCY:
            raise Invalid("TDS-netted settlement is supported for INR documents only.",
                          code="tds_foreign_currency_unsupported")
        settled = alloc.amount_minor + tds
        if settled <= 0:
            raise Invalid("An allocation must settle a positive amount.", code="empty_allocation")
        if settled > available:
            raise Conflict(
                f"That would over-settle the {_doc_label(doc)}: {available} is open (after payments awaiting "
                f"approval), {settled} was allocated.", code="over_settled",
                details={"document_id": str(doc["id"]), "available_minor": available, "allocated_minor": settled})
        prepared.append({"bill_id": alloc.bill_id, "invoice_id": alloc.invoice_id, "amount_minor": alloc.amount_minor,
                         "tds_minor": tds, "settled_minor": settled})
    if sum(a["amount_minor"] for a in prepared) > amount_minor:
        raise Invalid("More cash is allocated than the payment carries.", code="over_allocated")
    return prepared


# ---------------------------------------------------------------------------------------
# Create
# ---------------------------------------------------------------------------------------
async def create_payment(tx: Tx, p: Principal | None, body: PaymentIn, *, source: str = "manual") -> dict[str, Any]:
    if body.idempotency_key:
        # Serialise deliveries of the same key, then answer a replay with the original result.
        await tx.lock(f"commerce.payment:{body.idempotency_key}")
        existing = await tx.fetch_one(
            "SELECT id FROM payments WHERE org_id = app.current_org() AND idempotency_key = %(k)s",
            {"k": body.idempotency_key})
        if existing is not None:
            return await get_payment(tx, existing["id"])

    entity = await common.resolve_entity(tx, p, body.entity_id)
    party = await parties.load_party(tx, body.party_id, kind=PARTY_KIND[body.direction])
    if body.direction == "outbound":
        await parties.assert_vendor_payable(tx, party["id"])
        if body.fee_minor:
            raise Invalid("Gateway fees apply to receipts. Record bank charges on a vendor payment as a journal.",
                          code="fee_not_applicable")
    account = await common.require_account(tx, body.account_id or body.account or "bank_primary",
                                           types=("asset", "liability"), what="payment account")
    currency = body.currency or party["currency"]
    rate = await common.document_rate(tx, currency, body.payment_date, body.fx_rate_e8)
    if currency == common.BASE_CURRENCY and body.base_amount_minor not in (None, body.amount_minor):
        raise Invalid("For an INR payment the base amount is the amount.", code="base_amount_not_applicable")
    base_amount = body.base_amount_minor or common.to_base(body.amount_minor, rate)
    if body.fee_minor >= base_amount:
        raise Invalid("The fee must be smaller than the amount received.", code="fee_too_large")

    prepared = await _prepare_allocations(
        tx, direction=body.direction, party_id=party["id"], currency=currency, amount_minor=body.amount_minor,
        payment_date=body.payment_date, allocations=body.allocations)
    unallocated = body.amount_minor - sum(a["amount_minor"] for a in prepared)
    total_tds = sum(a["tds_minor"] for a in prepared)
    snap = {
        "direction": body.direction, "party_id": str(party["id"]), "payment_date": body.payment_date.isoformat(),
        "currency": currency, "amount_minor": body.amount_minor, "base_amount_minor": base_amount,
        "fee_minor": body.fee_minor, "account_id": str(account["id"]),
        "allocations": sorted([str(a["bill_id"] or a["invoice_id"]), a["amount_minor"], a["tds_minor"]] for a in prepared),
    }
    user_id = p.user_id if p else None
    row = await tx.fetch_one(
        "INSERT INTO payments (org_id, entity_id, direction, party_id, payment_date, currency, fx_rate_e8, "
        " amount_minor, base_amount_minor, fee_minor, tds_minor, unallocated_minor, base_unallocated_minor, "
        " account_id, method, reference, idempotency_key, source, status, notes, payload_snapshot, created_by) "
        "VALUES (app.current_org(), %(e)s, %(dir)s, %(pt)s, %(pd)s, %(cur)s, %(fx)s, %(amt)s, %(bamt)s, %(fee)s, "
        " %(tds)s, 0, 0, %(acc)s, %(meth)s, %(ref)s, %(ik)s, %(src)s, 'submitted', %(notes)s, %(snap)s, %(u)s) "
        "RETURNING id",
        {"e": entity["id"], "dir": body.direction, "pt": party["id"], "pd": body.payment_date, "cur": currency,
         "fx": rate, "amt": body.amount_minor, "bamt": base_amount, "fee": body.fee_minor, "tds": total_tds,
         "acc": account["id"], "meth": body.method, "ref": body.reference, "ik": body.idempotency_key,
         "src": source, "notes": body.notes, "snap": J(snap), "u": user_id})
    assert row is not None
    for item in prepared:
        await tx.execute(
            "INSERT INTO payment_allocations (org_id, payment_id, bill_id, invoice_id, amount_minor, tds_minor, "
            " settled_minor, applied_on, created_by) "
            "VALUES (app.current_org(), %(pid)s, %(bid)s, %(iid)s, %(amt)s, %(tds)s, %(set)s, %(on)s, %(u)s)",
            {"pid": row["id"], "bid": item["bill_id"], "iid": item["invoice_id"], "amt": item["amount_minor"],
             "tds": item["tds_minor"], "set": item["settled_minor"], "on": body.payment_date, "u": user_id})
    await tx.audit("commerce.payment_recorded", "payment", row["id"],
                   {"direction": body.direction, "party_id": str(party["id"]), "amount_minor": body.amount_minor,
                    "currency": currency, "tds_minor": total_tds, "unallocated_minor": unallocated,
                    "allocations": len(prepared), "source": source})
    await _route(tx, p, row["id"], party["name"], unallocated)
    return await get_payment(tx, row["id"])


async def _route(tx: Tx, p: Principal | None, payment_id: uuid.UUID, party_name: str, unallocated: int) -> None:
    """Send a recorded payment towards the ledger: approval engine for people; for a machine (gateway webhook)
    straight to posting in a solo workspace, otherwise parked until a person submits it."""
    pm = await tx.fetch_one("SELECT * FROM payments WHERE org_id = app.current_org() AND id = %(i)s", {"i": payment_id})
    assert pm is not None
    if p is None:
        if await common.is_solo(tx):
            await _post(tx, payment_id, approval_request_id=None, actor=None)
            return
        await tx.execute("UPDATE payments SET status = 'pending_submission' WHERE org_id = app.current_org() AND id = %(i)s",
                         {"i": payment_id})
        await common.notify(
            tx, permission="commerce.payments.manage", kind="commerce.receipt_needs_submission", severity="info",
            title=f"Receipt from {party_name} needs submitting",
            body="A payment gateway reported money received. Review and submit it for approval.",
            link=f"/commerce/payments/{payment_id}")
        await tx.emit("payment.pending_submission", {"payment_id": str(payment_id)})
        return
    request = await approvals.submit(tx, p, Submission(
        subject_type="payment", subject_id=payment_id,
        title=f"{'Payment to' if pm['direction'] == 'outbound' else 'Receipt from'} {party_name}"[:300],
        amount_minor=pm["base_amount_minor"], entity_id=pm["entity_id"], payload=pm["payload_snapshot"],
        summary={"party": party_name, "direction": pm["direction"], "currency": pm["currency"],
                 "amount_minor": pm["amount_minor"], "tds_minor": pm["tds_minor"], "on_account_minor": unallocated,
                 "payment_date": pm["payment_date"].isoformat(), "method": pm["method"]}))
    await tx.execute(
        "UPDATE payments SET approval_request_id = %(r)s WHERE org_id = app.current_org() AND id = %(i)s",
        {"r": request["id"], "i": payment_id})


async def submit_payment(tx: Tx, p: Principal, payment_id: uuid.UUID) -> dict[str, Any]:
    """A person adopts a gateway-reported receipt that was parked because the workspace needs dual control."""
    pm = await tx.fetch_one(
        "SELECT pm.*, pt.name AS party_name FROM payments pm JOIN parties pt ON pt.org_id = pm.org_id "
        "AND pt.id = pm.party_id WHERE pm.org_id = app.current_org() AND pm.id = %(i)s FOR UPDATE OF pm",
        {"i": payment_id})
    if pm is None:
        raise NotFound("Payment not found.")
    if pm["status"] != "pending_submission":
        raise Conflict(f"This payment is already {pm['status'].replace('_', ' ')}.", code="payment_not_pending")
    await tx.execute("UPDATE payments SET status = 'submitted' WHERE org_id = app.current_org() AND id = %(i)s",
                     {"i": payment_id})
    await tx.audit("commerce.payment_submitted", "payment", payment_id, {"source": pm["source"]})
    await _route(tx, p, payment_id, pm["party_name"], 0)
    return await get_payment(tx, payment_id)


async def pay_bill_from_account(tx: Tx, c: Container, p: Principal, *, bill_id: uuid.UUID, cash_minor: int,
                                paid_on: date, account_id: uuid.UUID, reference: str | None = None,
                                method: str = "card", tds_minor: int = 0) -> dict[str, Any]:
    """Pay a posted bill from a given bank / cash / card-liability account (used by card reconciliation)."""
    bill = await bills.get_bill(tx, bill_id)
    return await create_payment(tx, p, PaymentIn(
        direction="outbound", party_id=bill["vendor_id"], entity_id=bill["entity_id"], payment_date=paid_on,
        account_id=account_id, amount_minor=cash_minor, currency=bill["currency"], method=method,
        fx_rate_e8=bill["fx_rate_e8"], reference=reference,
        allocations=[AllocationIn(bill_id=bill_id, amount_minor=cash_minor, tds_minor=tds_minor)]),
        source="card" if method == "card" else "manual")


async def record_receipt(tx: Tx, *, idempotency_key: str, amount_minor: int, received_on: date,
                         customer_id: uuid.UUID | None = None, invoice_id: uuid.UUID | None = None,
                         currency: str = "INR", fx_rate_e8: int | None = None, fee_minor: int = 0,
                         tds_minor: int = 0, reference: str | None = None, method: str = "gateway",
                         account: str = "gateway_clearing", principal: Principal | None = None) -> dict[str, Any]:
    """Idempotent customer receipt for payment-gateway webhooks.

    * The same ``idempotency_key`` posts once, however many times and in whatever order it is delivered;
      replays return the original payment.
    * Money is applied to ``invoice_id`` as far as that invoice is open. If the invoice is unknown to the
      ledger yet (still a draft), already settled, or the amount is larger than what is open, the rest is
      held on account as a customer advance — nothing is lost and nothing is over-applied.
    * Without ``principal`` (a machine): posted at once in a solo workspace; in a team workspace it is
      parked as ``pending_submission`` for a person to submit, because the ledger requires dual control.
    """
    await tx.lock(f"commerce.payment:{idempotency_key}")
    existing = await tx.fetch_one(
        "SELECT id FROM payments WHERE org_id = app.current_org() AND idempotency_key = %(k)s", {"k": idempotency_key})
    if existing is not None:
        return await get_payment(tx, existing["id"])
    allocations: list[AllocationIn] = []
    held_back = False
    if invoice_id is not None:
        doc = await _lock_doc(tx, bill_id=None, invoice_id=invoice_id)
        if doc is None:
            raise NotFound("Invoice not found.")
        if customer_id is not None and customer_id != doc["party_id"]:
            raise Invalid("That invoice belongs to a different customer.", code="customer_mismatch")
        customer_id = doc["party_id"]
        held, _ = await _reserved(tx, doc)
        available = doc["total_minor"] - doc["settled_minor"] - held
        usable = (doc["status"] == "posted" and doc["doc_type"] != "credit_note" and doc["currency"] == currency
                  and received_on >= doc["doc_date"] and available > 0)
        if usable:
            tds = min(tds_minor, available)
            cash = min(amount_minor, available - tds)
            if cash + tds > 0:
                allocations.append(AllocationIn(invoice_id=invoice_id, amount_minor=cash, tds_minor=tds))
            held_back = cash < amount_minor
        else:
            held_back = True
    if customer_id is None:
        raise Invalid("A receipt needs a customer or an invoice.", code="customer_required")
    payment = await create_payment(tx, principal, PaymentIn(
        direction="inbound", party_id=customer_id, payment_date=received_on, account=account,
        amount_minor=amount_minor, currency=currency, fx_rate_e8=fx_rate_e8, fee_minor=fee_minor, method=method,
        reference=reference, idempotency_key=idempotency_key, allocations=allocations), source="gateway")
    if held_back or invoice_id is None:
        await common.notify(
            tx, permission="commerce.payments.manage", kind="commerce.receipt_on_account", severity="info",
            title="A receipt is waiting to be applied",
            body="Money arrived that could not be matched fully to an open invoice. It is held as a customer advance.",
            link=f"/commerce/payments/{payment['id']}")
    return payment


# ---------------------------------------------------------------------------------------
# Posting
# ---------------------------------------------------------------------------------------
def _fx(currency: str, rate: int | None, amount: int) -> dict[str, Any]:
    if rate is None:
        return {}
    return {"txn_currency": currency, "txn_amount_minor": amount, "fx_rate_e8": rate}


def _balance_fx(jb: JournalBuilder) -> int:
    """Post whatever keeps the entry in balance to realised FX. Returns the gain (+) or loss (−)."""
    gap = jb.imbalance_minor  # debits − credits
    if gap > 0:
        jb.credit("fx_gain_realized", gap, memo="Realised exchange gain on settlement")
    elif gap < 0:
        jb.debit("fx_loss_realized", -gap, memo="Realised exchange loss on settlement")
    return gap


async def _settle_doc(tx: Tx, doc: dict[str, Any], settled: int, tds: int) -> int:
    """Move a document's settled figures; returns the INR carrying amount relieved from the control account."""
    outstanding = doc["total_minor"] - doc["settled_minor"]
    if settled > outstanding:
        raise Conflict(f"The {_doc_label(doc)} no longer has {settled} open — another payment got there first.",
                       code="over_settled", details={"document_id": str(doc["id"]), "available_minor": outstanding})
    relieved = common.relieve_base(settled, outstanding, doc["base_total_minor"] - doc["base_settled_minor"],
                                   doc["fx_rate_e8"])
    if doc["doc_type"] == "bill":
        await tx.execute(
            "UPDATE bills SET settled_minor = settled_minor + %(s)s, base_settled_minor = base_settled_minor + %(b)s, "
            "tds_withheld_minor = tds_withheld_minor + %(t)s WHERE org_id = app.current_org() AND id = %(i)s",
            {"s": settled, "b": relieved, "t": tds, "i": doc["id"]})
    else:
        await tx.execute(
            "UPDATE invoices SET settled_minor = settled_minor + %(s)s, base_settled_minor = base_settled_minor + %(b)s "
            "WHERE org_id = app.current_org() AND id = %(i)s", {"s": settled, "b": relieved, "i": doc["id"]})
    return relieved


async def _post(tx: Tx, payment_id: uuid.UUID, *, approval_request_id: uuid.UUID | None,
                actor: Principal | None) -> None:
    pm = await tx.fetch_one(
        "SELECT pm.*, pt.name AS party_name FROM payments pm JOIN parties pt ON pt.org_id = pm.org_id "
        "AND pt.id = pm.party_id WHERE pm.org_id = app.current_org() AND pm.id = %(i)s FOR UPDATE OF pm",
        {"i": payment_id})
    if pm is None or pm["status"] != "submitted":
        raise Conflict("This payment is not waiting to be posted.", code="payment_not_submitted")
    direction = pm["direction"]
    if direction == "outbound":
        await parties.assert_vendor_payable(tx, pm["party_id"])
    allocs = await tx.fetch_all(
        "SELECT * FROM payment_allocations WHERE org_id = app.current_org() AND payment_id = %(i)s "
        "AND status = 'pending' ORDER BY coalesce(bill_id, invoice_id)", {"i": payment_id})
    currency, rate = pm["currency"], pm["fx_rate_e8"]
    unallocated = pm["amount_minor"] - sum(a["amount_minor"] for a in allocs)
    parts = [a["amount_minor"] for a in allocs] + [unallocated]
    cash_bases = allocate(pm["base_amount_minor"], parts) if rate is not None else parts
    base_unallocated = cash_bases[-1]
    party = {"party_type": PARTY_KIND[direction], "party_id": pm["party_id"]}

    jb = JournalBuilder(
        entry_date=pm["payment_date"],
        narration=f"{'Payment to' if direction == 'outbound' else 'Receipt from'} {pm['party_name']}"
                  + (f" · {pm['reference']}" if pm["reference"] else ""),
        entity_id=pm["entity_id"], source_type="payment", source_id=payment_id,
        idempotency_key=f"payment:{payment_id}",
        metadata={"direction": direction, "method": pm["method"], "currency": currency})
    cash_side = jb.credit if direction == "outbound" else jb.debit
    doc_side = jb.debit if direction == "outbound" else jb.credit
    tds_side = jb.credit if direction == "outbound" else jb.debit

    cash_side(str(pm["account_id"]), pm["base_amount_minor"] - pm["fee_minor"],
              **_fx(currency, rate, pm["amount_minor"]))
    if pm["fee_minor"]:
        jb.debit("gateway_fees" if pm["method"] == "gateway" else "bank_charges", pm["fee_minor"],
                 memo="Collection fee deducted at source")
    total_tds = 0
    results: list[tuple[dict[str, Any], int, int]] = []
    for alloc, cash_base in zip(allocs, cash_bases[:-1], strict=True):
        doc = await _lock_doc(tx, bill_id=alloc["bill_id"], invoice_id=alloc["invoice_id"])
        if doc is None or doc["status"] != "posted":
            raise Conflict("A document this payment settles is no longer open.", code="document_not_open")
        relieved = await _settle_doc(tx, doc, alloc["settled_minor"], alloc["tds_minor"])
        doc_side(CONTROL[direction], relieved, memo=_doc_label(doc)[:500],
                 **party, **_fx(currency, doc["fx_rate_e8"], alloc["settled_minor"]))
        total_tds += alloc["tds_minor"]
        gain = (relieved - cash_base - alloc["tds_minor"]) if direction == "outbound" else \
               (cash_base + alloc["tds_minor"] - relieved)
        results.append((alloc, relieved, gain))
    if total_tds:
        tds_side("tds_payable" if direction == "outbound" else "tds_receivable", total_tds,
                 memo="TDS withheld on settlement" if direction == "outbound" else "TDS deducted by customer", **party)
    if unallocated:
        doc_side(ADVANCE[direction], base_unallocated, memo="On account", **party,
                 **_fx(currency, rate, unallocated))
    if rate is None and jb.imbalance_minor != 0:  # pragma: no cover - an INR settlement balances by construction
        raise Conflict("Internal error: an INR settlement did not balance.", code="settlement_unbalanced")
    _balance_fx(jb)

    entry_id = await ledger.post(tx, jb.build(), approval_request_id=approval_request_id,
                                 allow_soft_closed=bool(actor and actor.can("ledger.periods.manage")))
    for alloc, relieved, gain in results:
        await tx.execute(
            "UPDATE payment_allocations SET status = 'posted', entry_id = %(e)s, base_relieved_minor = %(b)s, "
            "fx_diff_minor = %(g)s WHERE org_id = app.current_org() AND id = %(i)s",
            {"e": entry_id, "b": relieved, "g": gain, "i": alloc["id"]})
    await tx.execute(
        "UPDATE payments SET status = 'posted', posted_entry_id = %(e)s, posted_at = now(), tds_minor = %(t)s, "
        "unallocated_minor = %(u)s, base_unallocated_minor = %(bu)s, approval_request_id = coalesce(%(r)s, approval_request_id) "
        "WHERE org_id = app.current_org() AND id = %(i)s",
        {"e": entry_id, "t": total_tds, "u": unallocated, "bu": base_unallocated, "r": approval_request_id,
         "i": payment_id})
    await tx.audit("commerce.payment_posted", "payment", payment_id,
                   {"direction": direction, "entry_id": str(entry_id), "amount_minor": pm["amount_minor"],
                    "currency": currency, "tds_minor": total_tds, "on_account_minor": unallocated,
                    "fx_gain_minor": sum(g for _, _, g in results)})
    await tx.emit("payment.posted", {"payment_id": str(payment_id), "direction": direction,
                                     "party_id": str(pm["party_id"]), "entry_id": str(entry_id)})


@approvals.on_approved("payment")
async def _post_payment(tx: Tx, request: dict[str, Any], actor: Principal | None) -> None:
    pm = await tx.fetch_one("SELECT payload_snapshot FROM payments WHERE org_id = app.current_org() AND id = %(i)s",
                            {"i": request["subject_id"]})
    if pm is None:
        raise Conflict("This payment no longer exists.", code="payment_not_submitted")
    approvals.assert_unchanged(request, pm["payload_snapshot"])
    await _post(tx, request["subject_id"], approval_request_id=request["id"], actor=actor)


@approvals.on_rejected("payment")
async def _reject_payment(tx: Tx, request: dict[str, Any], actor: Principal | None) -> None:
    await tx.execute(
        "UPDATE payments SET status = 'rejected' WHERE org_id = app.current_org() AND id = %(i)s AND status = 'submitted'",
        {"i": request["subject_id"]})
    await tx.execute(
        "UPDATE payment_allocations SET status = 'cancelled' WHERE org_id = app.current_org() AND payment_id = %(i)s "
        "AND status = 'pending'", {"i": request["subject_id"]})


# ---------------------------------------------------------------------------------------
# Applying an on-account amount (advance) to a later document
# ---------------------------------------------------------------------------------------
async def apply_advance(tx: Tx, p: Principal, payment_id: uuid.UUID, body: ApplyAdvanceIn) -> dict[str, Any]:
    pm = await tx.fetch_one("SELECT * FROM payments WHERE org_id = app.current_org() AND id = %(i)s FOR UPDATE",
                            {"i": payment_id})
    if pm is None:
        raise NotFound("Payment not found.")
    if pm["status"] != "posted":
        raise Conflict("Only a posted payment has an on-account balance to apply.", code="payment_not_posted")
    waiting = int(await tx.fetch_val(
        "SELECT coalesce(sum(amount_minor), 0) FROM payment_allocations WHERE org_id = app.current_org() "
        "AND payment_id = %(i)s AND kind = 'advance_application' AND status = 'pending'", {"i": payment_id}) or 0)
    if body.amount_minor > pm["unallocated_minor"] - waiting:
        raise Conflict("That is more than the on-account balance of this payment.", code="over_allocated",
                       details={"available_minor": pm["unallocated_minor"] - waiting})
    applied_on = body.applied_on or common.today()
    prepared = await _prepare_allocations(
        tx, direction=pm["direction"], party_id=pm["party_id"], currency=pm["currency"],
        amount_minor=body.amount_minor, payment_date=applied_on,
        allocations=[AllocationIn(bill_id=body.bill_id, invoice_id=body.invoice_id, amount_minor=body.amount_minor)])
    item = prepared[0]
    if item["tds_minor"]:
        # An advance is cash already paid; TDS is settled by the payment that clears the rest of the bill.
        item.update(tds_minor=0, settled_minor=item["amount_minor"])
    if applied_on < pm["payment_date"]:
        raise Invalid("An advance cannot be applied before it was received.", code="applied_before_payment")
    row = await tx.fetch_one(
        "INSERT INTO payment_allocations (org_id, payment_id, kind, bill_id, invoice_id, amount_minor, tds_minor, "
        " settled_minor, applied_on, created_by) VALUES (app.current_org(), %(p)s, 'advance_application', %(b)s, %(i)s, "
        " %(a)s, 0, %(a)s, %(on)s, %(u)s) RETURNING id",
        {"p": payment_id, "b": item["bill_id"], "i": item["invoice_id"], "a": item["amount_minor"], "on": applied_on,
         "u": p.user_id})
    assert row is not None
    payload = {"allocation_id": str(row["id"]), "payment_id": str(payment_id), "amount_minor": item["amount_minor"],
               "document_id": str(item["bill_id"] or item["invoice_id"]), "applied_on": applied_on.isoformat()}
    await tx.audit("commerce.advance_application_requested", "payment", payment_id, payload)
    request = await approvals.submit(tx, p, Submission(
        subject_type="payment_application", subject_id=row["id"], title="Apply on-account amount to a document",
        amount_minor=common.to_base(item["amount_minor"], pm["fx_rate_e8"]), entity_id=pm["entity_id"],
        summary=payload, payload=payload))
    await tx.execute(
        "UPDATE payment_allocations SET approval_request_id = %(r)s WHERE org_id = app.current_org() AND id = %(i)s",
        {"r": request["id"], "i": row["id"]})
    return await get_payment(tx, payment_id)


@approvals.on_approved("payment_application")
async def _post_application(tx: Tx, request: dict[str, Any], actor: Principal | None) -> None:
    probe = await tx.fetch_one("SELECT payment_id FROM payment_allocations WHERE org_id = app.current_org() AND id = %(i)s",
                               {"i": request["subject_id"]})
    if probe is None:
        raise Conflict("This application no longer exists.", code="application_not_pending")
    pm = await tx.fetch_one("SELECT * FROM payments WHERE org_id = app.current_org() AND id = %(i)s FOR UPDATE",
                            {"i": probe["payment_id"]})
    alloc = await tx.fetch_one("SELECT * FROM payment_allocations WHERE org_id = app.current_org() AND id = %(i)s FOR UPDATE",
                               {"i": request["subject_id"]})
    assert pm is not None and alloc is not None
    if alloc["status"] != "pending" or pm["status"] != "posted":
        raise Conflict("This application is no longer pending.", code="application_not_pending")
    approvals.assert_unchanged(request, {
        "allocation_id": str(alloc["id"]), "payment_id": str(pm["id"]), "amount_minor": alloc["amount_minor"],
        "document_id": str(alloc["bill_id"] or alloc["invoice_id"]), "applied_on": alloc["applied_on"].isoformat()})
    amount = alloc["amount_minor"]
    if amount > pm["unallocated_minor"]:
        raise Conflict("The on-account balance has already been used.", code="over_allocated")
    direction = pm["direction"]
    doc = await _lock_doc(tx, bill_id=alloc["bill_id"], invoice_id=alloc["invoice_id"])
    if doc is None or doc["status"] != "posted":
        raise Conflict("The document is no longer open.", code="document_not_open")
    relieved = await _settle_doc(tx, doc, amount, 0)
    advance_base = common.relieve_base(amount, pm["unallocated_minor"], pm["base_unallocated_minor"], pm["fx_rate_e8"])
    party = {"party_type": PARTY_KIND[direction], "party_id": pm["party_id"]}
    jb = JournalBuilder(
        entry_date=alloc["applied_on"], narration=f"Advance applied to {_doc_label(doc)}"[:1000],
        entity_id=pm["entity_id"], source_type="payment", source_id=pm["id"],
        idempotency_key=f"payment-application:{alloc['id']}")
    if direction == "inbound":
        jb.debit(ADVANCE[direction], advance_base, **party, **_fx(pm["currency"], pm["fx_rate_e8"], amount))
        jb.credit(CONTROL[direction], relieved, **party, **_fx(pm["currency"], doc["fx_rate_e8"], amount))
    else:
        jb.debit(CONTROL[direction], relieved, **party, **_fx(pm["currency"], doc["fx_rate_e8"], amount))
        jb.credit(ADVANCE[direction], advance_base, **party, **_fx(pm["currency"], pm["fx_rate_e8"], amount))
    gap = _balance_fx(jb)
    entry_id = await ledger.post(tx, jb.build(), approval_request_id=request["id"],
                                 allow_soft_closed=bool(actor and actor.can("ledger.periods.manage")))
    await tx.execute(
        "UPDATE payment_allocations SET status = 'posted', entry_id = %(e)s, base_relieved_minor = %(b)s, "
        "fx_diff_minor = %(g)s WHERE org_id = app.current_org() AND id = %(i)s",
        {"e": entry_id, "b": relieved, "g": gap, "i": alloc["id"]})
    await tx.execute(
        "UPDATE payments SET unallocated_minor = unallocated_minor - %(a)s, "
        "base_unallocated_minor = base_unallocated_minor - %(b)s WHERE org_id = app.current_org() AND id = %(i)s",
        {"a": amount, "b": advance_base, "i": pm["id"]})
    await tx.audit("commerce.advance_applied", "payment", pm["id"],
                   {"allocation_id": str(alloc["id"]), "document_id": str(doc["id"]), "amount_minor": amount,
                    "entry_id": str(entry_id)})
    await tx.emit("payment.advance_applied", {"payment_id": str(pm["id"]), "allocation_id": str(alloc["id"])})


@approvals.on_rejected("payment_application")
async def _reject_application(tx: Tx, request: dict[str, Any], actor: Principal | None) -> None:
    await tx.execute(
        "UPDATE payment_allocations SET status = 'cancelled' WHERE org_id = app.current_org() AND id = %(i)s "
        "AND status = 'pending'", {"i": request["subject_id"]})


# ---------------------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------------------
async def get_payment(tx: Tx, payment_id: uuid.UUID) -> dict[str, Any]:
    row = await tx.fetch_one(
        "SELECT pm.*, pt.name AS party_name, a.name AS account_name, ar.status AS approval_status, "
        "       ar.version AS approval_version FROM payments pm "
        "JOIN parties pt ON pt.org_id = pm.org_id AND pt.id = pm.party_id "
        "JOIN accounts a ON a.org_id = pm.org_id AND a.id = pm.account_id "
        "LEFT JOIN approval_requests ar ON ar.org_id = pm.org_id AND ar.id = pm.approval_request_id "
        "WHERE pm.org_id = app.current_org() AND pm.id = %(i)s", {"i": payment_id})
    if row is None:
        raise NotFound("Payment not found.")
    row["allocations"] = await tx.fetch_all(
        "SELECT * FROM payment_allocations WHERE org_id = app.current_org() AND payment_id = %(i)s ORDER BY created_at",
        {"i": payment_id})
    return row


async def list_payments(tx: Tx, *, direction: str | None = None, party_id: uuid.UUID | None = None,
                        status: str | None = None, limit: int = 50, offset: int = 0) -> dict[str, Any]:
    rows = await tx.fetch_all(
        "SELECT pm.*, pt.name AS party_name, count(*) OVER () AS total FROM payments pm "
        "JOIN parties pt ON pt.org_id = pm.org_id AND pt.id = pm.party_id "
        "WHERE pm.org_id = app.current_org() AND (%(d)s::text IS NULL OR pm.direction = %(d)s) "
        "AND (%(pt)s::uuid IS NULL OR pm.party_id = %(pt)s) AND (%(st)s::text IS NULL OR pm.status = %(st)s) "
        "ORDER BY pm.payment_date DESC, pm.created_at DESC LIMIT %(limit)s OFFSET %(offset)s",
        {"d": direction, "pt": party_id, "st": status, **common.clamp_page(limit, offset)})
    return common.paged(rows)
