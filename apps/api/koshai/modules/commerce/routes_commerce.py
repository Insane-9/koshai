"""Commerce API: vendors, customers, purchase orders, bills, invoices, payments and LUTs."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, File, Query, UploadFile
from pydantic import BaseModel, Field

from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.deps import Principal, container, require, tenant_tx
from koshai.core.errors import Invalid
from koshai.modules.commerce import aging, bills, common, invoices, parties, payments, purchasing

router = APIRouter(prefix="/commerce", tags=["commerce"])


class ReasonIn(BaseModel):
    reason: str = Field(min_length=10, max_length=1000)


class BankRequestIn(BaseModel):
    account_number: str | None = Field(default=None, max_length=34)
    ifsc: str | None = Field(default=None, max_length=11)
    upi_id: str | None = Field(default=None, max_length=320)
    holder_name: str | None = Field(default=None, max_length=140)
    reason: str | None = Field(default=None, max_length=1000)


class StatusIn(BaseModel):
    status: str = Field(pattern=r"^(active|archived)$")


# ---------------------------------------------------------------------------------------
# Vendors & Customers
# ---------------------------------------------------------------------------------------


@router.get("/vendors")
async def list_vendors(
    q: str | None = None,
    status: str | None = None,
    frozen: bool | None = None,
    unverified: bool | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    p: Principal = Depends(require("commerce.read")),
    tx: Tx = Depends(tenant_tx, scope="function"),
) -> dict[str, Any]:
    return await parties.list_parties(
        tx, kind="vendor", q=q, status=status, frozen=frozen, unverified=unverified, limit=limit, offset=offset
    )


@router.post("/vendors", status_code=201)
async def create_vendor(
    body: parties.PartyIn,
    p: Principal = Depends(require("commerce.vendors.manage")),
    tx: Tx = Depends(tenant_tx, scope="function"),
    c: Container = Depends(container),
) -> dict[str, Any]:
    return await parties.create_party(tx, c, p, "vendor", body)


@router.get("/vendors/{vendor_id}")
async def get_vendor(
    vendor_id: uuid.UUID,
    p: Principal = Depends(require("commerce.read")),
    tx: Tx = Depends(tenant_tx, scope="function"),
) -> dict[str, Any]:
    return await parties.get_party(tx, vendor_id, kind="vendor")


@router.patch("/vendors/{vendor_id}")
async def update_vendor(
    vendor_id: uuid.UUID,
    body: parties.PartyPatch,
    p: Principal = Depends(require("commerce.vendors.manage")),
    tx: Tx = Depends(tenant_tx, scope="function"),
    c: Container = Depends(container),
) -> dict[str, Any]:
    return await parties.update_party(tx, c, p, vendor_id, "vendor", body)


@router.post("/vendors/{vendor_id}/verify")
async def verify_vendor(
    vendor_id: uuid.UUID,
    p: Principal = Depends(require("commerce.vendors.manage")),
    tx: Tx = Depends(tenant_tx, scope="function"),
) -> dict[str, Any]:
    return await parties.verify_party(tx, p, vendor_id, "vendor")


@router.post("/vendors/{vendor_id}/status")
async def set_vendor_status(
    vendor_id: uuid.UUID,
    body: StatusIn,
    p: Principal = Depends(require("commerce.vendors.manage")),
    tx: Tx = Depends(tenant_tx, scope="function"),
) -> dict[str, Any]:
    return await parties.set_status(tx, p, vendor_id, "vendor", body.status)


@router.post("/vendors/{vendor_id}/bank-changes", status_code=201)
async def request_vendor_bank_change(
    vendor_id: uuid.UUID,
    body: BankRequestIn,
    p: Principal = Depends(require("commerce.vendors.bank", step_up=True)),
    tx: Tx = Depends(tenant_tx, scope="function"),
    c: Container = Depends(container),
) -> dict[str, Any]:
    return await parties.request_bank_change(
        tx, c, p, vendor_id,
        account_number=body.account_number, ifsc=body.ifsc, upi_id=body.upi_id,
        holder_name=body.holder_name, reason=body.reason,
    )


@router.post("/vendor-bank-changes/{change_id}/confirm")
async def confirm_vendor_bank_change(
    change_id: uuid.UUID,
    p: Principal = Depends(require("commerce.vendors.bank", step_up=True)),
    tx: Tx = Depends(tenant_tx, scope="function"),
    c: Container = Depends(container),
) -> dict[str, Any]:
    return await parties.confirm_bank_change(tx, c, p, change_id)


@router.post("/vendors/{vendor_id}/holds/{hold_id}/release")
async def release_vendor_hold(
    vendor_id: uuid.UUID,
    hold_id: uuid.UUID,
    body: ReasonIn,
    p: Principal = Depends(require("commerce.vendors.bank", "approvals.decide", step_up=True)),
    tx: Tx = Depends(tenant_tx, scope="function"),
) -> dict[str, Any]:
    return await parties.release_hold(tx, p, vendor_id, hold_id, body.reason)


@router.get("/customers")
async def list_customers(
    q: str | None = None,
    status: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    p: Principal = Depends(require("commerce.read")),
    tx: Tx = Depends(tenant_tx, scope="function"),
) -> dict[str, Any]:
    return await parties.list_parties(
        tx, kind="customer", q=q, status=status, frozen=None, unverified=None, limit=limit, offset=offset
    )


@router.post("/customers", status_code=201)
async def create_customer(
    body: parties.PartyIn,
    p: Principal = Depends(require("commerce.vendors.manage")),
    tx: Tx = Depends(tenant_tx, scope="function"),
    c: Container = Depends(container),
) -> dict[str, Any]:
    return await parties.create_party(tx, c, p, "customer", body)


@router.get("/customers/{customer_id}")
async def get_customer(
    customer_id: uuid.UUID,
    p: Principal = Depends(require("commerce.read")),
    tx: Tx = Depends(tenant_tx, scope="function"),
) -> dict[str, Any]:
    return await parties.get_party(tx, customer_id, kind="customer")


@router.patch("/customers/{customer_id}")
async def update_customer(
    customer_id: uuid.UUID,
    body: parties.PartyPatch,
    p: Principal = Depends(require("commerce.vendors.manage")),
    tx: Tx = Depends(tenant_tx, scope="function"),
    c: Container = Depends(container),
) -> dict[str, Any]:
    return await parties.update_party(tx, c, p, customer_id, "customer", body)


# ---------------------------------------------------------------------------------------
# Purchase Orders
# ---------------------------------------------------------------------------------------


@router.get("/purchase-orders")
async def list_pos(
    vendor_id: uuid.UUID | None = None,
    status: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    p: Principal = Depends(require("commerce.read")),
    tx: Tx = Depends(tenant_tx, scope="function"),
) -> dict[str, Any]:
    return await purchasing.list_pos(tx, vendor_id=vendor_id, status=status, limit=limit, offset=offset)


@router.post("/purchase-orders", status_code=201)
async def create_po(
    body: purchasing.PurchaseOrderIn,
    p: Principal = Depends(require("commerce.bills.manage")),
    tx: Tx = Depends(tenant_tx, scope="function"),
) -> dict[str, Any]:
    return await purchasing.create_po(tx, p, body)


@router.get("/purchase-orders/{po_id}")
async def get_po(
    po_id: uuid.UUID,
    p: Principal = Depends(require("commerce.read")),
    tx: Tx = Depends(tenant_tx, scope="function"),
) -> dict[str, Any]:
    return await purchasing.get_po(tx, po_id)


@router.post("/purchase-orders/{po_id}/submit")
async def submit_po(
    po_id: uuid.UUID,
    p: Principal = Depends(require("commerce.bills.manage")),
    tx: Tx = Depends(tenant_tx, scope="function"),
) -> dict[str, Any]:
    return await purchasing.submit_po(tx, p, po_id)


@router.post("/purchase-orders/{po_id}/receipts", status_code=201)
async def record_grn(
    po_id: uuid.UUID,
    body: purchasing.GoodsReceiptIn,
    p: Principal = Depends(require("commerce.bills.manage")),
    tx: Tx = Depends(tenant_tx, scope="function"),
) -> dict[str, Any]:
    return await purchasing.record_receipt_note(tx, p, po_id, body)


# ---------------------------------------------------------------------------------------
# Bills (Payables)
# ---------------------------------------------------------------------------------------


@router.get("/bills")
async def list_bills(
    vendor_id: uuid.UUID | None = None,
    status: str | None = None,
    unpaid: bool | None = None,
    overdue_on: date | None = None,
    q: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    p: Principal = Depends(require("commerce.read")),
    tx: Tx = Depends(tenant_tx, scope="function"),
) -> dict[str, Any]:
    return await bills.list_bills(
        tx,
        vendor_id=vendor_id,
        status=status,
        unpaid=unpaid,
        overdue_on=overdue_on,
        q=q,
        date_from=date_from,
        date_to=date_to,
        limit=limit,
        offset=offset,
    )


@router.post("/bills", status_code=201)
async def create_bill(
    body: bills.BillIn,
    p: Principal = Depends(require("commerce.bills.manage")),
    tx: Tx = Depends(tenant_tx, scope="function"),
) -> dict[str, Any]:
    return await bills.create_bill(tx, p, body)


@router.get("/bills/{bill_id}")
async def get_bill(
    bill_id: uuid.UUID,
    p: Principal = Depends(require("commerce.read")),
    tx: Tx = Depends(tenant_tx, scope="function"),
) -> dict[str, Any]:
    return await bills.get_bill(tx, bill_id)


@router.put("/bills/{bill_id}")
async def update_bill(
    bill_id: uuid.UUID,
    body: bills.BillIn,
    p: Principal = Depends(require("commerce.bills.manage")),
    tx: Tx = Depends(tenant_tx, scope="function"),
) -> dict[str, Any]:
    return await bills.update_bill(tx, p, bill_id, body)


@router.post("/bills/{bill_id}/attach")
async def attach_bill_file(
    bill_id: uuid.UUID,
    file: UploadFile = File(...),
    p: Principal = Depends(require("commerce.bills.manage")),
    tx: Tx = Depends(tenant_tx, scope="function"),
    c: Container = Depends(container),
) -> dict[str, Any]:
    limit = c.settings.max_upload_mb * 1024 * 1024
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise Invalid("Attachment exceeds upload limit.", code="file_too_large")
    return await bills.attach(tx, c, p, bill_id, data, file.filename)


@router.post("/bills/{bill_id}/clear-duplicates")
async def clear_bill_duplicates(
    bill_id: uuid.UUID,
    body: ReasonIn,
    p: Principal = Depends(require("commerce.bills.manage")),
    tx: Tx = Depends(tenant_tx, scope="function"),
) -> dict[str, Any]:
    return await bills.clear_duplicates(tx, p, bill_id, body.reason)


@router.post("/bills/{bill_id}/override-match")
async def override_bill_match(
    bill_id: uuid.UUID,
    body: ReasonIn,
    p: Principal = Depends(require("commerce.bills.manage", "approvals.decide")),
    tx: Tx = Depends(tenant_tx, scope="function"),
) -> dict[str, Any]:
    """Accept a 3-way match exception. Needs the authority to approve, not just to prepare bills; audited."""
    return await bills.override_match(tx, p, bill_id, body.reason)


@router.post("/bills/{bill_id}/submit")
async def submit_bill(
    bill_id: uuid.UUID,
    p: Principal = Depends(require("commerce.bills.manage")),
    tx: Tx = Depends(tenant_tx, scope="function"),
) -> dict[str, Any]:
    return await bills.submit_bill(tx, p, bill_id)


@router.post("/bills/{bill_id}/void")
async def void_bill(
    bill_id: uuid.UUID,
    body: ReasonIn,
    p: Principal = Depends(require("commerce.bills.manage")),
    tx: Tx = Depends(tenant_tx, scope="function"),
) -> dict[str, Any]:
    return await bills.void_bill(tx, p, bill_id, body.reason)


@router.post("/bills/{bill_id}/reverse")
async def reverse_bill(
    bill_id: uuid.UUID,
    body: bills.ReversalIn,
    p: Principal = Depends(require("ledger.journal.reverse")),
    tx: Tx = Depends(tenant_tx, scope="function"),
) -> dict[str, Any]:
    return await bills.request_reversal(tx, p, bill_id, body)


# ---------------------------------------------------------------------------------------
# Invoices (Receivables) & LUTs
# ---------------------------------------------------------------------------------------


@router.get("/invoices")
async def list_invoices(
    customer_id: uuid.UUID | None = None,
    status: str | None = None,
    unpaid: bool | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    p: Principal = Depends(require("commerce.read")),
    tx: Tx = Depends(tenant_tx, scope="function"),
) -> dict[str, Any]:
    return await invoices.list_invoices(
        tx, customer_id=customer_id, status=status, unpaid=unpaid, limit=limit, offset=offset
    )


@router.post("/invoices", status_code=201)
async def create_invoice(
    body: invoices.InvoiceIn,
    p: Principal = Depends(require("commerce.invoices.manage")),
    tx: Tx = Depends(tenant_tx, scope="function"),
) -> dict[str, Any]:
    return await invoices.create_invoice(tx, p, body)


@router.get("/invoices/aging")
async def get_ar_aging(
    as_of: date | None = None,
    p: Principal = Depends(require("commerce.read")),
    tx: Tx = Depends(tenant_tx, scope="function"),
) -> dict[str, Any]:
    return await aging.aging(tx, "ar", as_of=as_of)


@router.get("/invoices/{invoice_id}")
async def get_invoice(
    invoice_id: uuid.UUID,
    p: Principal = Depends(require("commerce.read")),
    tx: Tx = Depends(tenant_tx, scope="function"),
) -> dict[str, Any]:
    return await invoices.get_invoice(tx, invoice_id)


@router.post("/invoices/{invoice_id}/submit")
async def submit_invoice(
    invoice_id: uuid.UUID,
    p: Principal = Depends(require("commerce.invoices.manage")),
    tx: Tx = Depends(tenant_tx, scope="function"),
) -> dict[str, Any]:
    return await invoices.submit_invoice(tx, p, invoice_id)


@router.post("/luts", status_code=201)
async def add_lut(
    body: parties.LutIn,
    p: Principal = Depends(require("commerce.invoices.manage")),
    tx: Tx = Depends(tenant_tx, scope="function"),
) -> dict[str, Any]:
    return await parties.add_lut(tx, p, body)


# ---------------------------------------------------------------------------------------
# Payments & Receipts
# ---------------------------------------------------------------------------------------


@router.get("/payments")
async def list_payments(
    direction: str | None = None,
    party_id: uuid.UUID | None = None,
    status: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    p: Principal = Depends(require("commerce.read")),
    tx: Tx = Depends(tenant_tx, scope="function"),
) -> dict[str, Any]:
    return await payments.list_payments(tx, direction=direction, party_id=party_id, status=status, limit=limit, offset=offset)


@router.post("/payments", status_code=201)
async def create_payment(
    body: payments.PaymentIn,
    p: Principal = Depends(require("commerce.payments.manage", step_up=True)),
    tx: Tx = Depends(tenant_tx, scope="function"),
) -> dict[str, Any]:
    return await payments.create_payment(tx, p, body)


@router.get("/payments/{payment_id}")
async def get_payment(
    payment_id: uuid.UUID,
    p: Principal = Depends(require("commerce.read")),
    tx: Tx = Depends(tenant_tx, scope="function"),
) -> dict[str, Any]:
    return await payments.get_payment(tx, payment_id)


# ---------------------------------------------------------------------------------------
# Vendor controls: manual freeze, bank-change review, reveal
# ---------------------------------------------------------------------------------------


@router.post("/vendors/{vendor_id}/freeze", status_code=201)
async def freeze_vendor(vendor_id: uuid.UUID, body: ReasonIn,
                        p: Principal = Depends(require("commerce.vendors.bank")),
                        tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Stop payments to a vendor now (suspicion is enough); lifting the hold needs an approver and step-up."""
    await parties.freeze_vendor(tx, vendor_id, body.reason, {}, kind="manual", created_by=p.user_id, severity="medium")
    return await parties.get_party(tx, vendor_id, kind="vendor")


@router.get("/vendors/{vendor_id}/bank-details")
async def reveal_vendor_bank_details(vendor_id: uuid.UUID, c: Container = Depends(container),
                                     p: Principal = Depends(require("commerce.payments.manage", step_up=True)),
                                     tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Decrypted live details for someone about to pay. Step-up, audited, refused while the vendor is frozen."""
    return await parties.reveal_bank_details(tx, c, p, vendor_id)


@router.get("/vendor-bank-changes")
async def list_vendor_bank_changes(vendor_id: uuid.UUID | None = None, status: str | None = None,
                                   limit: int = Query(default=50, ge=1, le=200), offset: int = Query(default=0, ge=0),
                                   p: Principal = Depends(require("commerce.read")),
                                   tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await parties.list_bank_changes(tx, vendor_id=vendor_id, status=status, limit=limit, offset=offset)


@router.get("/vendor-bank-changes/{change_id}")
async def get_vendor_bank_change(change_id: uuid.UUID, p: Principal = Depends(require("commerce.read")),
                                 tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await parties.get_bank_change(tx, change_id)


@router.post("/vendor-bank-changes/{change_id}/cancel")
async def cancel_vendor_bank_change(change_id: uuid.UUID, body: ReasonIn,
                                    p: Principal = Depends(require("commerce.vendors.bank")),
                                    tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await parties.cancel_bank_change(tx, p, change_id, body.reason)


@router.post("/customers/{customer_id}/verify")
async def verify_customer(customer_id: uuid.UUID, p: Principal = Depends(require("commerce.vendors.manage")),
                          tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await parties.verify_party(tx, p, customer_id, "customer")


@router.post("/customers/{customer_id}/status")
async def set_customer_status(customer_id: uuid.UUID, body: StatusIn,
                              p: Principal = Depends(require("commerce.vendors.manage")),
                              tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await parties.set_status(tx, p, customer_id, "customer", body.status)


# ---------------------------------------------------------------------------------------
# Purchase orders: edit / close / cancel
# ---------------------------------------------------------------------------------------


@router.put("/purchase-orders/{po_id}")
async def update_po(po_id: uuid.UUID, body: purchasing.PurchaseOrderIn,
                    p: Principal = Depends(require("commerce.bills.manage")),
                    tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await purchasing.update_po(tx, p, po_id, body)


@router.post("/purchase-orders/{po_id}/close")
async def close_po(po_id: uuid.UUID, p: Principal = Depends(require("commerce.bills.manage")),
                   tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await purchasing.close_po(tx, p, po_id, cancel=False)


@router.post("/purchase-orders/{po_id}/cancel")
async def cancel_po(po_id: uuid.UUID, p: Principal = Depends(require("commerce.bills.manage")),
                    tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await purchasing.close_po(tx, p, po_id, cancel=True)


# ---------------------------------------------------------------------------------------
# Invoices: void drafts, apply credit notes, LUT register, reminders
# ---------------------------------------------------------------------------------------


@router.post("/invoices/{invoice_id}/void")
async def void_invoice(invoice_id: uuid.UUID, body: ReasonIn,
                       p: Principal = Depends(require("commerce.invoices.manage")),
                       tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await invoices.void_invoice(tx, p, invoice_id, body.reason)


@router.post("/invoices/{credit_note_id}/apply-credit")
async def apply_credit_note(credit_note_id: uuid.UUID, body: invoices.ApplyCreditIn,
                            p: Principal = Depends(require("commerce.invoices.manage")),
                            tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Apply the open balance of a posted credit note to another invoice or debit note of the same customer."""
    return await invoices.apply_credit(tx, p, credit_note_id, body)


@router.get("/luts")
async def list_luts(entity_id: uuid.UUID | None = None, p: Principal = Depends(require("commerce.read")),
                    tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await parties.list_luts(tx, entity_id)


@router.delete("/luts/{lut_id}")
async def revoke_lut(lut_id: uuid.UUID, p: Principal = Depends(require("commerce.invoices.manage")),
                     tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await parties.revoke_lut(tx, p, lut_id)


class DraftRemindersIn(BaseModel):
    as_of: date | None = None


@router.post("/ar-reminders/draft")
async def draft_ar_reminders(body: DraftRemindersIn | None = None,
                             p: Principal = Depends(require("commerce.invoices.manage")),
                             tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Draft reminders for overdue invoices. Drafts only: nothing is sent from here."""
    return await invoices.draft_reminders(tx, as_of=body.as_of if body else None)


@router.get("/ar-reminders")
async def list_ar_reminders(status: str | None = None, limit: int = Query(default=50, ge=1, le=200),
                            offset: int = Query(default=0, ge=0), p: Principal = Depends(require("commerce.read")),
                            tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await invoices.list_reminders(tx, status=status, limit=limit, offset=offset)


@router.post("/ar-reminders/{reminder_id}/approve")
async def approve_ar_reminder(reminder_id: uuid.UUID, p: Principal = Depends(require("commerce.invoices.manage")),
                              tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await invoices.decide_reminder(tx, p, reminder_id, approve=True)


@router.post("/ar-reminders/{reminder_id}/dismiss")
async def dismiss_ar_reminder(reminder_id: uuid.UUID, p: Principal = Depends(require("commerce.invoices.manage")),
                              tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await invoices.decide_reminder(tx, p, reminder_id, approve=False)


# ---------------------------------------------------------------------------------------
# Payments: submit parked receipts, apply advances
# ---------------------------------------------------------------------------------------


@router.post("/payments/{payment_id}/submit")
async def submit_payment(payment_id: uuid.UUID,
                         p: Principal = Depends(require("commerce.payments.manage", step_up=True)),
                         tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await payments.submit_payment(tx, p, payment_id)


@router.post("/payments/{payment_id}/apply")
async def apply_payment_advance(payment_id: uuid.UUID, body: payments.ApplyAdvanceIn,
                                p: Principal = Depends(require("commerce.payments.manage")),
                                tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Apply an on-account amount (customer or vendor advance) to a later invoice / bill, through approvals."""
    return await payments.apply_advance(tx, p, payment_id, body)


# ---------------------------------------------------------------------------------------
# Aging, statements, working-capital inputs, settings
# ---------------------------------------------------------------------------------------


@router.get("/aging/{side}")
async def get_aging(side: str, as_of: date | None = None, entity_id: uuid.UUID | None = None,
                    p: Principal = Depends(require("commerce.read")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """AR ('ar') or AP ('ap') aging as of any date, by bucket and party, with a tie-out to the ledger."""
    return await aging.aging(tx, side, as_of=as_of, entity_id=entity_id)


@router.get("/parties/{party_id}/statement")
async def party_statement(party_id: uuid.UUID, date_from: date, date_to: date,
                          p: Principal = Depends(require("commerce.read")),
                          tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await aging.statement(tx, party_id, date_from=date_from, date_to=date_to)


@router.get("/working-capital")
async def working_capital(as_of: date | None = None, days: int = Query(default=90, ge=1, le=366),
                          p: Principal = Depends(require("commerce.read")),
                          tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await aging.working_capital_days(tx, as_of=as_of, days=days)


class SettingsIn(BaseModel):
    model_config = {"extra": "forbid"}
    match_qty_tolerance_bps: int | None = Field(default=None, ge=0, le=5000)
    match_price_tolerance_bps: int | None = Field(default=None, ge=0, le=5000)
    bank_change_cooling_hours_solo: int | None = Field(default=None, ge=1, le=720)
    bank_change_cooling_hours_team: int | None = Field(default=None, ge=0, le=720)
    near_duplicate_days: int | None = Field(default=None, ge=0, le=90)
    card_match_window_days: int | None = Field(default=None, ge=0, le=45)
    card_limit_alert_bps: int | None = Field(default=None, ge=1000, le=10000)
    invoice_prefix: str | None = Field(default=None, pattern=r"^[A-Z0-9]{1,4}$")
    credit_note_prefix: str | None = Field(default=None, pattern=r"^[A-Z0-9]{1,4}$")
    debit_note_prefix: str | None = Field(default=None, pattern=r"^[A-Z0-9]{1,4}$")


@router.get("/settings")
async def get_commerce_settings(p: Principal = Depends(require("commerce.read")),
                                tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await common.get_settings(tx)


@router.put("/settings")
async def update_commerce_settings(
    body: SettingsIn,
    p: Principal = Depends(require("commerce.bills.manage", "approvals.decide", step_up=True)),
    tx: Tx = Depends(tenant_tx, scope="function"),
) -> dict[str, Any]:
    """Tolerances and control windows. They loosen or tighten controls, so: approver authority, step-up, audited."""
    before = await common.get_settings(tx)
    after = {**before, **body.model_dump(exclude_none=True)}
    await tx.execute(
        "INSERT INTO commerce_settings (org_id, match_qty_tolerance_bps, match_price_tolerance_bps, "
        " bank_change_cooling_hours_solo, bank_change_cooling_hours_team, near_duplicate_days, card_match_window_days, "
        " card_limit_alert_bps, invoice_prefix, credit_note_prefix, debit_note_prefix, updated_by) "
        "VALUES (app.current_org(), %(match_qty_tolerance_bps)s, %(match_price_tolerance_bps)s, "
        " %(bank_change_cooling_hours_solo)s, %(bank_change_cooling_hours_team)s, %(near_duplicate_days)s, "
        " %(card_match_window_days)s, %(card_limit_alert_bps)s, %(invoice_prefix)s, %(credit_note_prefix)s, "
        " %(debit_note_prefix)s, %(by)s) "
        "ON CONFLICT (org_id) DO UPDATE SET match_qty_tolerance_bps = EXCLUDED.match_qty_tolerance_bps, "
        " match_price_tolerance_bps = EXCLUDED.match_price_tolerance_bps, "
        " bank_change_cooling_hours_solo = EXCLUDED.bank_change_cooling_hours_solo, "
        " bank_change_cooling_hours_team = EXCLUDED.bank_change_cooling_hours_team, "
        " near_duplicate_days = EXCLUDED.near_duplicate_days, card_match_window_days = EXCLUDED.card_match_window_days, "
        " card_limit_alert_bps = EXCLUDED.card_limit_alert_bps, invoice_prefix = EXCLUDED.invoice_prefix, "
        " credit_note_prefix = EXCLUDED.credit_note_prefix, debit_note_prefix = EXCLUDED.debit_note_prefix, "
        " updated_by = EXCLUDED.updated_by, updated_at = now()",
        {**{k: after[k] for k in common.SETTINGS_DEFAULTS}, "by": p.user_id})
    changed = {k: [before.get(k), after[k]] for k in common.SETTINGS_DEFAULTS if before.get(k) != after[k]}
    await tx.audit("commerce.settings_updated", "commerce_settings", p.org_id, {"changed": changed})
    return await common.get_settings(tx)
