"""Vendor bills (payables): draft → submitted → posted, through the approval engine.

What happens to a bill before it can reach the ledger
  1. lines are priced (quantity × rate, discount spread to the paisa);
  2. GST is worked out from statutory rules for the bill date — intra-state CGST+SGST vs IGST,
     reverse charge where a rule says the recipient owes the tax, ITC eligibility per line;
  3. TDS is determined per the section rule with single-bill and period-aggregate thresholds;
  4. duplicates are looked for (same vendor + invoice number, identical file hash anywhere in
     the workspace, same vendor + amount within a date window);
  5. a PO-backed bill is 3-way matched; a mismatch blocks submission until overridden with a
     reason by someone allowed to approve.
The approved-handler rebuilds the journal from the frozen bill and posts it.
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from pydantic import Field

from koshai.ai.gateway import AIError, Question, wrap_untrusted
from koshai.core import filesafety, storage
from koshai.core.container import Container
from koshai.core.db import J, Tx
from koshai.core.deps import Principal
from koshai.core.errors import Conflict, Invalid, NotFound
from koshai.core.money import allocate, format_inr, round_half_up
from koshai.modules.approvals import engine as approvals
from koshai.modules.approvals.engine import Submission
from koshai.modules.commerce import common, parties, purchasing, tax
from koshai.modules.commerce.common import (
    FxRate,
    HsnSac,
    Note,
    Paise,
    QuantityMilli,
    RateBps,
    Reason,
    RuleKey,
    ShortText,
    StateCode,
    StrictModel,
)
from koshai.modules.ledger import service as ledger
from koshai.modules.ledger.service import JournalBuilder, JournalIn

EDITABLE = ("draft", "rejected")
ITC_ACCOUNTS = {"cgst": "gst_input_cgst", "sgst": "gst_input_sgst", "igst": "gst_input_igst"}
AI_RISK_FLAG_AT = 0.8


class BillLineIn(StrictModel):
    description: ShortText
    hsn_sac: HsnSac | None = None
    quantity_milli: QuantityMilli = 1000
    rate_minor: Paise
    gst_rate_bps: RateBps = 0
    itc_eligible: bool = True
    account: str | None = Field(default=None, max_length=64, description="Account id, system_key or code")
    cost_center_id: uuid.UUID | None = None
    project_id: uuid.UUID | None = None
    po_line_id: uuid.UUID | None = None


class BillIn(StrictModel):
    vendor_id: uuid.UUID
    entity_id: uuid.UUID | None = None
    po_id: uuid.UUID | None = None
    invoice_number: str = Field(min_length=1, max_length=64)
    bill_date: date
    due_date: date | None = None
    currency: common.Currency | None = None
    fx_rate_e8: FxRate | None = None
    place_of_supply: StateCode | None = None
    rcm_category: RuleKey | None = None
    tds_key: RuleKey | None = None
    apply_tds: bool = True
    discount_minor: Paise = 0
    round_off_minor: int = Field(default=0, ge=-99, le=99)
    notes: Note | None = None
    lines: list[BillLineIn] = Field(min_length=1, max_length=500)


# ---------------------------------------------------------------------------------------
# Computation
# ---------------------------------------------------------------------------------------
async def _compute(tx: Tx, p: Principal | None, body: BillIn, *, bill_id: uuid.UUID | None,
                   entity: dict[str, Any], vendor: dict[str, Any]) -> dict[str, Any]:
    """Price, tax and TDS a bill. Pure with respect to the bill itself: nothing is written."""
    if not body.invoice_number.strip():
        raise Invalid("The vendor's invoice number is required.", code="invoice_number_required")
    currency = body.currency or vendor["currency"]
    rate = await common.document_rate(tx, currency, body.bill_date, body.fx_rate_e8)
    await common.check_dimensions(tx, {ln.cost_center_id for ln in body.lines if ln.cost_center_id},
                                  {ln.project_id for ln in body.lines if ln.project_id})

    amounts = [tax.line_amount(ln.quantity_milli, ln.rate_minor) for ln in body.lines]
    discounts = tax.spread_discount(body.discount_minor, amounts)
    rates = {ln.gst_rate_bps for ln in body.lines}

    # --- who owes the GST: the vendor (forward charge) or us (reverse charge)? ----------------
    overseas = vendor["registration"] == "overseas"
    entity_state = common.normalize_state(entity["state_code"]) if entity["state_code"] else None
    category = body.rcm_category or vendor["default_rcm_category"]
    if category is None and vendor["registration"] in ("unregistered", "composition"):
        category = "unregistered_supplier"
    rcm: tax.ReverseCharge | None = None
    if category is not None:
        rcm = await tax.reverse_charge(tx, on=body.bill_date, category=category,
                                       vendor_registration=vendor["registration"], state=entity_state)
    reverse = bool(rcm and rcm.applies)
    forward = vendor["registration"] == "registered" and not reverse
    if not forward and not reverse and any(r > 0 for r in rates):
        why = ("an overseas supplier does not charge Indian GST; choose the reverse-charge category that applies "
               "(for example import_of_services) or set the GST rate to 0"
               if overseas else
               "this vendor is not GST-registered and no reverse-charge rule applies to the purchase, so no GST "
               "can be charged or claimed")
        raise Invalid(f"GST cannot be applied to this bill: {why}.", code="gst_not_chargeable",
                      details={"reverse_charge": rcm.citation if rcm else None})
    if reverse and entity["gstin"] is None and entity_state is None:
        raise Invalid("Set the legal entity's state before recording a reverse-charge purchase.",
                      code="entity_state_required")

    place = body.place_of_supply or entity_state
    supply_type = tax.supply_type_for(supplier_state=vendor["state_code"], place_of_supply=place,
                                      cross_border="import" if overseas else None)
    gst = await tax.gst_context(tx, on=body.bill_date, supply_type=supply_type, rates_bps=rates, state=entity_state,
                                charge_tax=forward or reverse)

    lines: list[dict[str, Any]] = []
    for number, (line, amount, discount) in enumerate(zip(body.lines, amounts, discounts, strict=True), start=1):
        ref = line.account or vendor["default_account_id"]
        if ref is None:
            raise Invalid(f"Line {number} needs an account (the vendor has no default).", code="account_required")
        account = await common.require_account(tx, ref, types=("expense", "asset"), what="expense account")
        taxable = amount - discount
        parts = gst.tax_line(taxable, line.gst_rate_bps)
        lines.append({
            "line_no": number, "description": line.description, "hsn_sac": line.hsn_sac,
            "quantity_milli": line.quantity_milli, "rate_minor": line.rate_minor, "amount_minor": amount,
            "discount_minor": discount, "taxable_minor": taxable, "gst_rate_bps": line.gst_rate_bps,
            "cgst_minor": parts["cgst"], "sgst_minor": parts["sgst"], "igst_minor": parts["igst"],
            "itc_eligible": line.itc_eligible, "account_id": account["id"], "cost_center_id": line.cost_center_id,
            "project_id": line.project_id, "po_line_id": line.po_line_id})

    taxable_total = sum(ln["taxable_minor"] for ln in lines)
    cgst, sgst, igst = (sum(ln[f"{t}_minor"] for ln in lines) for t in tax.GST_TAXES)
    tax_total = cgst + sgst + igst
    total = taxable_total + (0 if reverse else tax_total) + body.round_off_minor
    if taxable_total <= 0 or total <= 0:
        raise Invalid("A bill must have a positive value.", code="empty_bill")

    tds_key = (body.tds_key or vendor["default_tds_key"]) if body.apply_tds else None
    if tds_key and currency != common.BASE_CURRENCY:
        raise Invalid("TDS on a foreign-currency bill (withholding on payments to non-residents) is not computed "
                      "by KoshAI. Record the bill without TDS and ask your CA about the withholding.",
                      code="tds_foreign_currency_unsupported")
    tds = await tax.tds_for_bill(tx, key=tds_key, on=body.bill_date, vendor=vendor, taxable_minor=taxable_total,
                                 total_minor=total, exclude_bill_id=bill_id)

    match_status, match_detail = await purchasing.match_bill(
        tx, po_id=body.po_id, vendor_id=vendor["id"], currency=currency, bill_id=bill_id, lines=lines)

    return {
        "entity_id": entity["id"], "vendor_id": vendor["id"], "po_id": body.po_id,
        "invoice_number": body.invoice_number.strip(),
        "invoice_number_norm": common.norm_document_number(body.invoice_number),
        "bill_date": body.bill_date,
        "due_date": body.due_date or body.bill_date + timedelta(days=vendor["payment_terms_days"]),
        "currency": currency, "fx_rate_e8": rate, "place_of_supply": place if (forward or reverse) else None,
        "supply_type": gst.supply_type if gst.components else "none", "reverse_charge": reverse,
        "rcm_category": category if reverse else None, "subtotal_minor": sum(amounts),
        "discount_minor": body.discount_minor, "taxable_minor": taxable_total, "cgst_minor": cgst,
        "sgst_minor": sgst, "igst_minor": igst, "round_off_minor": body.round_off_minor, "total_minor": total,
        "base_total_minor": common.to_base(total, rate), "tds_key": tds.key if tds.key else None,
        "tds_base_minor": tds.base_minor, "tds_rate_bps": tds.rate_bps, "tds_minor": tds.tds_minor,
        "tax_detail": {
            "gst": {"supply_type": gst.supply_type, "charged_by": "recipient" if reverse else
                    ("supplier" if forward else "nobody"), "rules": gst.citations,
                    "reverse_charge": {"category": rcm.category, "applies": rcm.applies, "rule": rcm.citation,
                                       "description": rcm.description} if rcm else None},
            "tds": tds.detail or None,
            "tds_skipped": bool(not body.apply_tds and (body.tds_key or vendor["default_tds_key"])),
        },
        "match_status": match_status, "match_detail": match_detail, "notes": body.notes, "lines": lines,
    }


_HEAD_COLUMNS = (
    "entity_id", "vendor_id", "po_id", "invoice_number", "invoice_number_norm", "bill_date", "due_date", "currency",
    "fx_rate_e8", "place_of_supply", "supply_type", "reverse_charge", "rcm_category", "subtotal_minor",
    "discount_minor", "taxable_minor", "cgst_minor", "sgst_minor", "igst_minor", "round_off_minor", "total_minor",
    "base_total_minor", "tds_key", "tds_base_minor", "tds_rate_bps", "tds_minor", "tax_detail", "match_status",
    "match_detail", "notes",
)
_LINE_COLUMNS = (
    "line_no", "description", "hsn_sac", "quantity_milli", "rate_minor", "amount_minor", "discount_minor",
    "taxable_minor", "gst_rate_bps", "cgst_minor", "sgst_minor", "igst_minor", "itc_eligible", "account_id",
    "cost_center_id", "project_id", "po_line_id",
)


def _head_params(computed: dict[str, Any]) -> dict[str, Any]:
    params = {col: computed[col] for col in _HEAD_COLUMNS}
    params["tax_detail"] = J(computed["tax_detail"])
    params["match_detail"] = J(computed["match_detail"])
    return params


async def _write_lines(tx: Tx, bill_id: uuid.UUID, lines: list[dict[str, Any]]) -> None:
    await tx.execute("DELETE FROM bill_lines WHERE org_id = app.current_org() AND bill_id = %(i)s", {"i": bill_id})
    columns = ", ".join(_LINE_COLUMNS)
    values = ", ".join(f"%({col})s" for col in _LINE_COLUMNS)
    for line in lines:
        await tx.execute(
            f"INSERT INTO bill_lines (org_id, bill_id, {columns}) VALUES (app.current_org(), %(bill_id)s, {values})",  # noqa: S608
            {**{col: line[col] for col in _LINE_COLUMNS}, "bill_id": bill_id})


# ---------------------------------------------------------------------------------------
# Duplicate detection
# ---------------------------------------------------------------------------------------
async def _same_number(tx: Tx, vendor_id: uuid.UUID, number_norm: str, exclude: uuid.UUID | None) -> dict[str, Any] | None:
    return await tx.fetch_one(
        "SELECT id, invoice_number, bill_date, total_minor, status FROM bills WHERE org_id = app.current_org() "
        "AND vendor_id = %(v)s AND invoice_number_norm = %(n)s AND status NOT IN ('void', 'reversed') "
        "AND id IS DISTINCT FROM %(x)s", {"v": vendor_id, "n": number_norm, "x": exclude})


async def _near_duplicates(tx: Tx, computed: dict[str, Any], exclude: uuid.UUID | None) -> list[dict[str, Any]]:
    settings = await common.get_settings(tx)
    rows = await tx.fetch_all(
        "SELECT id, invoice_number, bill_date, total_minor FROM bills WHERE org_id = app.current_org() "
        "AND vendor_id = %(v)s AND currency = %(c)s AND total_minor = %(t)s AND status NOT IN ('void', 'reversed') "
        "AND bill_date BETWEEN %(d)s::date - %(w)s::int AND %(d)s::date + %(w)s::int AND id IS DISTINCT FROM %(x)s "
        "ORDER BY bill_date LIMIT 5",
        {"v": computed["vendor_id"], "c": computed["currency"], "t": computed["total_minor"],
         "d": computed["bill_date"], "w": settings["near_duplicate_days"], "x": exclude})
    return [{"kind": "near_duplicate", "bill_id": str(r["id"]), "invoice_number": r["invoice_number"],
             "bill_date": r["bill_date"].isoformat(), "total_minor": r["total_minor"]} for r in rows]


def _merge_flags(existing: list[dict[str, Any]], fresh: list[dict[str, Any]], *, replace_kind: str | None = None) -> list[dict[str, Any]]:
    kept = [f for f in existing if f.get("kind") != replace_kind] if replace_kind else list(existing)
    seen = {(f.get("kind"), f.get("bill_id"), f.get("object_id")) for f in kept}
    for flag in fresh:
        key = (flag.get("kind"), flag.get("bill_id"), flag.get("object_id"))
        if key not in seen:
            kept.append(flag)
            seen.add(key)
    return kept


# ---------------------------------------------------------------------------------------
# Create / update / read
# ---------------------------------------------------------------------------------------
async def create_bill(tx: Tx, p: Principal | None, body: BillIn, *, source: str = "manual",
                      capture_draft_id: uuid.UUID | None = None) -> dict[str, Any]:
    entity = await common.resolve_entity(tx, p, body.entity_id)
    vendor = await parties.load_party(tx, body.vendor_id, kind="vendor")
    if vendor["status"] != "active":
        raise Conflict(f"{vendor['name']} is archived.", code="vendor_archived")
    computed = await _compute(tx, p, body, bill_id=None, entity=entity, vendor=vendor)
    clash = await _same_number(tx, vendor["id"], computed["invoice_number_norm"], None)
    if clash:
        raise Conflict(
            f"{vendor['name']} invoice {clash['invoice_number']} is already recorded "
            f"({clash['status']}, dated {clash['bill_date'].isoformat()}).", code="duplicate_bill",
            details={"bill_id": str(clash["id"]), "invoice_number": clash["invoice_number"],
                     "total_minor": clash["total_minor"]})
    flags = await _near_duplicates(tx, computed, None)
    columns = ", ".join(_HEAD_COLUMNS)
    values = ", ".join(f"%({col})s" for col in _HEAD_COLUMNS)
    row = await tx.fetch_one(
        f"INSERT INTO bills (org_id, {columns}, duplicate_flags, source, capture_draft_id, created_by) "  # noqa: S608
        f"VALUES (app.current_org(), {values}, %(flags)s, %(source)s, %(capture)s, %(by)s) RETURNING id",
        {**_head_params(computed), "flags": J(flags), "source": source, "capture": capture_draft_id,
         "by": p.user_id if p else None})
    assert row is not None
    await _write_lines(tx, row["id"], computed["lines"])
    await tx.audit("commerce.bill_created", "bill", row["id"], {
        "vendor_id": str(vendor["id"]), "invoice_number": computed["invoice_number"],
        "total_minor": computed["total_minor"], "currency": computed["currency"], "tds_minor": computed["tds_minor"],
        "reverse_charge": computed["reverse_charge"], "source": source, "match_status": computed["match_status"],
        "duplicate_flags": [f["kind"] for f in flags]})
    return await get_bill(tx, row["id"])


async def _lock_bill(tx: Tx, bill_id: uuid.UUID) -> dict[str, Any]:
    bill = await tx.fetch_one("SELECT * FROM bills WHERE org_id = app.current_org() AND id = %(i)s FOR UPDATE",
                              {"i": bill_id})
    if bill is None:
        raise NotFound("Bill not found.")
    return bill


async def _apply_computed(tx: Tx, bill: dict[str, Any], computed: dict[str, Any], *, status: str | None = None) -> None:
    """Persist a recomputation onto an editable bill, keeping an override only while the mismatch is unchanged."""
    match_status = computed["match_status"]
    keep_override = (bill["match_status"] == "overridden" and match_status == "mismatch"
                     and (bill["match_detail"] or {}).get("lines") == computed["match_detail"].get("lines"))
    if keep_override:
        match_status = "overridden"
    assignments = ", ".join(f"{col} = %({col})s" for col in _HEAD_COLUMNS)
    await tx.execute(
        f"UPDATE bills SET {assignments}, status = coalesce(%(_status)s, status), "  # noqa: S608
        "match_override_by = CASE WHEN %(_keep)s THEN match_override_by END, "
        "match_override_at = CASE WHEN %(_keep)s THEN match_override_at END, "
        "match_override_reason = CASE WHEN %(_keep)s THEN match_override_reason END "
        "WHERE org_id = app.current_org() AND id = %(_id)s",
        {**_head_params(computed), "match_status": match_status, "_status": status, "_keep": keep_override,
         "_id": bill["id"]})
    await _write_lines(tx, bill["id"], computed["lines"])


async def _body_from_stored(tx: Tx, bill: dict[str, Any]) -> BillIn:
    """Rebuild the input of a stored bill so it can be recomputed (submission re-checks TDS thresholds and match)."""
    lines = await _lines(tx, bill["id"])
    detail = bill["tax_detail"] or {}
    return BillIn(
        vendor_id=bill["vendor_id"], entity_id=bill["entity_id"], po_id=bill["po_id"],
        invoice_number=bill["invoice_number"], bill_date=bill["bill_date"], due_date=bill["due_date"],
        currency=bill["currency"], fx_rate_e8=bill["fx_rate_e8"], place_of_supply=bill["place_of_supply"],
        rcm_category=((detail.get("gst") or {}).get("reverse_charge") or {}).get("category")
        if (detail.get("gst") or {}).get("reverse_charge") else None,
        tds_key=bill["tds_key"], apply_tds=not detail.get("tds_skipped", False),
        discount_minor=bill["discount_minor"], round_off_minor=bill["round_off_minor"], notes=bill["notes"],
        lines=[BillLineIn(description=ln["description"], hsn_sac=ln["hsn_sac"], quantity_milli=ln["quantity_milli"],
                          rate_minor=ln["rate_minor"], gst_rate_bps=ln["gst_rate_bps"], itc_eligible=ln["itc_eligible"],
                          account=str(ln["account_id"]), cost_center_id=ln["cost_center_id"],
                          project_id=ln["project_id"], po_line_id=ln["po_line_id"]) for ln in lines])


async def update_bill(tx: Tx, p: Principal, bill_id: uuid.UUID, body: BillIn) -> dict[str, Any]:
    bill = await _lock_bill(tx, bill_id)
    if bill["status"] not in EDITABLE:
        raise Conflict("Only a draft or rejected bill can be edited.", code="bill_not_editable")
    if body.vendor_id != bill["vendor_id"]:
        raise Invalid("The vendor of a bill cannot change. Void it and record a new one.", code="vendor_fixed")
    entity = await common.resolve_entity(tx, p, body.entity_id or bill["entity_id"])
    vendor = await parties.load_party(tx, bill["vendor_id"], kind="vendor")
    computed = await _compute(tx, p, body, bill_id=bill_id, entity=entity, vendor=vendor)
    clash = await _same_number(tx, vendor["id"], computed["invoice_number_norm"], bill_id)
    if clash:
        raise Conflict(f"{vendor['name']} invoice {clash['invoice_number']} is already recorded.", code="duplicate_bill",
                       details={"bill_id": str(clash["id"])})
    await _apply_computed(tx, bill, computed, status="draft")
    flags = _merge_flags(list(bill["duplicate_flags"] or []), await _near_duplicates(tx, computed, bill_id),
                         replace_kind="near_duplicate")
    await tx.execute(
        "UPDATE bills SET duplicate_flags = %(f)s, duplicates_cleared_by = NULL, duplicates_cleared_at = NULL, "
        "duplicates_cleared_reason = NULL WHERE org_id = app.current_org() AND id = %(i)s", {"f": J(flags), "i": bill_id})
    await tx.audit("commerce.bill_updated", "bill", bill_id, {
        "total_minor": computed["total_minor"], "tds_minor": computed["tds_minor"],
        "match_status": computed["match_status"], "previous_total_minor": bill["total_minor"]})
    return await get_bill(tx, bill_id)


async def _lines(tx: Tx, bill_id: uuid.UUID) -> list[dict[str, Any]]:
    return await tx.fetch_all(
        "SELECT l.id, l.line_no, l.description, l.hsn_sac, l.quantity_milli, l.rate_minor, l.amount_minor, "
        "       l.discount_minor, l.taxable_minor, l.gst_rate_bps, l.cgst_minor, l.sgst_minor, l.igst_minor, "
        "       l.itc_eligible, l.account_id, a.code AS account_code, a.name AS account_name, l.cost_center_id, "
        "       l.project_id, l.po_line_id "
        "FROM bill_lines l JOIN accounts a ON a.org_id = l.org_id AND a.id = l.account_id "
        "WHERE l.org_id = app.current_org() AND l.bill_id = %(i)s ORDER BY l.line_no", {"i": bill_id})


def decorate(bill: dict[str, Any]) -> dict[str, Any]:
    """Derived figures every client needs: what is still owed, and how much of that is cash vs TDS to withhold."""
    live = bill["status"] == "posted"
    outstanding = bill["total_minor"] - bill["settled_minor"] if live else 0
    tds_left = bill["tds_minor"] - bill["tds_withheld_minor"] if live else 0
    bill["outstanding_minor"] = outstanding
    bill["base_outstanding_minor"] = bill["base_total_minor"] - bill["base_settled_minor"] if live else 0
    bill["tds_remaining_minor"] = tds_left
    bill["cash_payable_minor"] = max(0, outstanding - tds_left)
    bill["payment_status"] = ("n/a" if not live else "paid" if outstanding == 0 else
                              "partial" if bill["settled_minor"] > 0 else "unpaid")
    bill["duplicates_blocking"] = bool(bill["duplicate_flags"]) and bill["duplicates_cleared_at"] is None
    return bill


async def get_bill(tx: Tx, bill_id: uuid.UUID) -> dict[str, Any]:
    bill = await tx.fetch_one(
        "SELECT b.*, v.name AS vendor_name, v.verification_status AS vendor_verification_status, "
        "       po.po_number, ar.status AS approval_status, ar.version AS approval_version, ar.resolution "
        "FROM bills b JOIN parties v ON v.org_id = b.org_id AND v.id = b.vendor_id "
        "LEFT JOIN purchase_orders po ON po.org_id = b.org_id AND po.id = b.po_id "
        "LEFT JOIN approval_requests ar ON ar.org_id = b.org_id AND ar.id = b.approval_request_id "
        "WHERE b.org_id = app.current_org() AND b.id = %(i)s", {"i": bill_id})
    if bill is None:
        raise NotFound("Bill not found.")
    bill["lines"] = await _lines(tx, bill_id)
    bill["attachments"] = await tx.fetch_all(
        "SELECT a.id, a.object_id, o.filename, o.mime, o.size_bytes, encode(o.sha256, 'hex') AS sha256, "
        "       a.uploaded_by, a.created_at "
        "FROM bill_attachments a JOIN stored_objects o ON o.org_id = a.org_id AND o.id = a.object_id "
        "WHERE a.org_id = app.current_org() AND a.bill_id = %(i)s ORDER BY a.created_at", {"i": bill_id})
    return decorate(bill)


async def list_bills(
    tx: Tx,
    *,
    vendor_id: uuid.UUID | None = None,
    status: str | None = None,
    unpaid: bool | None = None,
    overdue_on: date | None = None,
    q: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    rows = await tx.fetch_all(
        "SELECT b.id, b.vendor_id, v.name AS vendor_name, b.invoice_number, b.bill_date, b.due_date, b.currency, "
        "       b.total_minor, b.base_total_minor, b.settled_minor, b.base_settled_minor, b.tds_minor, "
        "       b.tds_withheld_minor, b.status, b.match_status, b.reverse_charge, b.duplicate_flags, "
        "       b.duplicates_cleared_at, b.po_id, b.source, b.created_at, count(*) OVER () AS total "
        "FROM bills b JOIN parties v ON v.org_id = b.org_id AND v.id = b.vendor_id "
        "WHERE b.org_id = app.current_org() "
        "AND (%(v)s::uuid IS NULL OR b.vendor_id = %(v)s) AND (%(s)s::text IS NULL OR b.status = %(s)s) "
        "AND (%(u)s::boolean IS NULL OR %(u)s = (b.status = 'posted' AND b.settled_minor < b.total_minor)) "
        "AND (%(od)s::date IS NULL OR (b.status = 'posted' AND b.settled_minor < b.total_minor AND b.due_date < %(od)s)) "
        "AND (%(q)s::text IS NULL OR b.invoice_number_norm LIKE '%%' || %(q)s || '%%') "
        "AND (%(df)s::date IS NULL OR b.bill_date >= %(df)s) AND (%(dt)s::date IS NULL OR b.bill_date <= %(dt)s) "
        "ORDER BY b.bill_date DESC, b.created_at DESC LIMIT %(limit)s OFFSET %(offset)s",
        {"v": vendor_id, "s": status, "u": unpaid, "od": overdue_on,
         "q": common.norm_document_number(q) if q else None, "df": date_from, "dt": date_to,
         **common.clamp_page(limit, offset)})
    out = common.paged(rows)
    out["items"] = [decorate(r) for r in out["items"]]
    return out


# ---------------------------------------------------------------------------------------
# Attachments and duplicate flags
# ---------------------------------------------------------------------------------------
async def attach(tx: Tx, c: Container, p: Principal, bill_id: uuid.UUID, data: bytes, filename: str | None) -> dict[str, Any]:
    """Store the vendor's invoice file and look for the same bytes anywhere else in the workspace."""
    bill = await _lock_bill(tx, bill_id)
    if bill["status"] == "void":
        raise Conflict("A void bill cannot take attachments.", code="bill_void")
    obj = await storage.put(c, tx, data, filename=filename, purpose="bill", uploaded_by=p.user_id,
                            allowed=filesafety.DOCUMENT_TYPES)
    risk = await _ai_risk(tx, c, bill, data, obj["mime"])
    flags = await link_object(tx, p.user_id, bill, obj, ai_risk=risk)
    return {"attachment": {"object_id": obj["id"], "sha256": obj["sha256"], "filename": obj["filename"],
                           "mime": obj["mime"], "size_bytes": obj["size_bytes"]},
            "duplicates": flags, "bill": await get_bill(tx, bill_id)}


async def link_object(tx: Tx, user_id: uuid.UUID | None, bill: dict[str, Any], obj: dict[str, Any], *,
                      ai_risk: float | None = None) -> list[dict[str, Any]]:
    """Attach an already-stored object to a bill and flag byte-identical files uploaded earlier by anyone."""
    bill_id = bill["id"]
    twins = await storage.duplicates(tx, obj["sha256"], exclude_id=obj["id"])
    flags: list[dict[str, Any]] = []
    for twin in twins:
        if await tx.fetch_val(
                "SELECT 1 FROM bill_attachments WHERE org_id = app.current_org() AND object_id = %(o)s AND bill_id = %(b)s",
                {"o": twin["id"], "b": bill_id}):
            continue  # the same file attached twice to this very bill is clutter, not a duplicate claim
        linked = await tx.fetch_all(
            "SELECT b.id, b.invoice_number FROM bill_attachments a JOIN bills b ON b.org_id = a.org_id "
            "AND b.id = a.bill_id WHERE a.org_id = app.current_org() AND a.object_id = %(o)s AND b.id <> %(b)s "
            "AND b.status NOT IN ('void', 'reversed')", {"o": twin["id"], "b": bill_id})
        base = {"kind": "file_hash", "object_id": str(twin["id"]), "filename": twin["filename"],
                "purpose": twin["purpose"], "uploaded_by": str(twin["uploaded_by"]) if twin["uploaded_by"] else None,
                "uploaded_by_name": twin["uploaded_by_name"], "uploaded_at": twin["created_at"].isoformat(),
                "same_uploader": twin["uploaded_by"] == user_id}
        if linked:
            flags += [{**base, "bill_id": str(b["id"]), "invoice_number": b["invoice_number"]} for b in linked]
        else:
            flags.append(base)
    if ai_risk is not None and ai_risk >= AI_RISK_FLAG_AT:
        flags.append({"kind": "ai_risk", "object_id": str(obj["id"]), "probability": round(ai_risk, 4)})
    await tx.execute(
        "INSERT INTO bill_attachments (org_id, bill_id, object_id, uploaded_by) "
        "VALUES (app.current_org(), %(b)s, %(o)s, %(u)s) ON CONFLICT DO NOTHING",
        {"b": bill_id, "o": obj["id"], "u": user_id})
    if flags:
        merged = _merge_flags(list(bill["duplicate_flags"] or []), flags)
        await tx.execute(
            "UPDATE bills SET duplicate_flags = %(f)s, duplicates_cleared_by = NULL, duplicates_cleared_at = NULL, "
            "duplicates_cleared_reason = NULL WHERE org_id = app.current_org() AND id = %(i)s",
            {"f": J(merged), "i": bill_id})
        await common.notify(
            tx, permission="commerce.bills.manage", kind="commerce.bill_duplicate_suspected", severity="warning",
            title=f"Possible duplicate: invoice {bill['invoice_number']}",
            body="The attached file matches one already uploaded in this workspace.",
            link=f"/commerce/bills/{bill_id}")
    await tx.audit("commerce.bill_attachment_added", "bill", bill_id,
                   {"object_id": str(obj["id"]), "sha256": obj["sha256"], "size_bytes": obj["size_bytes"],
                    "duplicate_of": [f.get("object_id") for f in flags if f["kind"] == "file_hash"],
                    "ai_risk": round(ai_risk, 4) if ai_risk is not None else None})
    return flags


async def _ai_risk(tx: Tx, c: Container, bill: dict[str, Any], data: bytes, mime: str) -> float | None:
    """Optional vision check (Clef) for a re-used or altered invoice. Advisory: it can add a flag, never clear one,
    and its absence changes nothing."""
    if not c.ai.available or mime not in ("image/png", "image/jpeg", "image/webp"):
        return None
    recent = await tx.fetch_all(
        "SELECT invoice_number, bill_date, total_minor FROM bills WHERE org_id = app.current_org() "
        "AND vendor_id = %(v)s AND id <> %(i)s AND status NOT IN ('void', 'reversed') ORDER BY bill_date DESC LIMIT 10",
        {"v": bill["vendor_id"], "i": bill["id"]})
    facts = "\n".join(f"{r['invoice_number']} | {r['bill_date'].isoformat()} | {format_inr(r['total_minor'])}" for r in recent)
    state = ("An invoice image was uploaded for a bill numbered "
             f"{bill['invoice_number']} dated {bill['bill_date'].isoformat()} for {format_inr(bill['total_minor'])}.\n"
             + wrap_untrusted("EARLIER BILLS FROM THE SAME VENDOR", facts or "(none)"))
    try:
        answer = await c.ai.decide(state, {"dup": Question(
            "noul", "The uploaded invoice image is a re-submission, copy or altered version of one of the earlier bills.")},
            images=[(data, mime)])
    except AIError:
        return None
    decision = answer.get("dup")
    return float(decision.yes) if decision is not None else None


async def clear_duplicates(tx: Tx, p: Principal, bill_id: uuid.UUID, reason: str) -> dict[str, Any]:
    bill = await _lock_bill(tx, bill_id)
    if not bill["duplicate_flags"]:
        raise Conflict("This bill has no duplicate flags.", code="no_duplicate_flags")
    if bill["status"] not in EDITABLE:
        raise Conflict("Duplicate flags are reviewed before a bill is submitted.", code="bill_not_editable")
    await tx.execute(
        "UPDATE bills SET duplicates_cleared_by = %(u)s, duplicates_cleared_at = now(), duplicates_cleared_reason = %(r)s "
        "WHERE org_id = app.current_org() AND id = %(i)s", {"u": p.user_id, "r": reason, "i": bill_id})
    await tx.audit("commerce.bill_duplicates_cleared", "bill", bill_id,
                   {"reason": reason[:300], "flags": [f.get("kind") for f in bill["duplicate_flags"]]})
    return await get_bill(tx, bill_id)


async def override_match(tx: Tx, p: Principal, bill_id: uuid.UUID, reason: str) -> dict[str, Any]:
    bill = await _lock_bill(tx, bill_id)
    if bill["status"] not in EDITABLE:
        raise Conflict("A match can only be overridden before the bill is submitted.", code="bill_not_editable")
    if bill["match_status"] != "mismatch":
        raise Conflict("This bill has no 3-way match exception to override.", code="no_match_exception")
    await tx.execute(
        "UPDATE bills SET match_status = 'overridden', match_override_by = %(u)s, match_override_at = now(), "
        "match_override_reason = %(r)s WHERE org_id = app.current_org() AND id = %(i)s",
        {"u": p.user_id, "r": reason, "i": bill_id})
    await tx.audit("commerce.bill_match_overridden", "bill", bill_id,
                   {"reason": reason[:500], "po_id": str(bill["po_id"]),
                    "exceptions": [{"line_no": ln.get("line_no"), "issues": ln.get("issues")}
                                   for ln in (bill["match_detail"] or {}).get("lines", []) if ln.get("result") == "mismatch"]})
    return await get_bill(tx, bill_id)


# ---------------------------------------------------------------------------------------
# Submit -> approve -> post
# ---------------------------------------------------------------------------------------
def snapshot(bill: dict[str, Any], lines: list[dict[str, Any]]) -> dict[str, Any]:
    """The financial content an approver signs. Re-derived and compared inside the approved-handler."""
    return {
        "bill_id": str(bill["id"]), "vendor_id": str(bill["vendor_id"]), "entity_id": str(bill["entity_id"]),
        "invoice_number": bill["invoice_number_norm"], "bill_date": bill["bill_date"].isoformat(),
        "currency": bill["currency"], "fx_rate_e8": bill["fx_rate_e8"], "total_minor": bill["total_minor"],
        "base_total_minor": bill["base_total_minor"], "round_off_minor": bill["round_off_minor"],
        "reverse_charge": bill["reverse_charge"], "tds_key": bill["tds_key"], "tds_minor": bill["tds_minor"],
        "lines": [[ln["line_no"], ln["taxable_minor"], ln["cgst_minor"], ln["sgst_minor"], ln["igst_minor"],
                   ln["itc_eligible"], str(ln["account_id"]), str(ln["cost_center_id"] or ""),
                   str(ln["project_id"] or "")] for ln in lines],
    }


async def submit_bill(tx: Tx, p: Principal, bill_id: uuid.UUID) -> dict[str, Any]:
    probe = await tx.fetch_one("SELECT vendor_id FROM bills WHERE org_id = app.current_org() AND id = %(i)s", {"i": bill_id})
    if probe is None:
        raise NotFound("Bill not found.")
    # Lock order: vendor, then bill. Serialising on the vendor makes the TDS threshold arithmetic exact
    # when two bills from the same vendor are submitted at the same moment.
    vendor = await parties.load_party(tx, probe["vendor_id"], kind="vendor", lock=True)
    bill = await _lock_bill(tx, bill_id)
    if bill["status"] not in EDITABLE:
        raise Conflict(f"This bill is already {bill['status']}.", code="bill_not_draft")
    entity = await common.resolve_entity(tx, p, bill["entity_id"])
    if bill["po_id"]:
        await tx.fetch_one("SELECT id FROM purchase_orders WHERE org_id = app.current_org() AND id = %(i)s FOR UPDATE",
                           {"i": bill["po_id"]})
    computed = await _compute(tx, p, await _body_from_stored(tx, bill), bill_id=bill_id, entity=entity, vendor=vendor)
    await _apply_computed(tx, bill, computed)
    bill = await _lock_bill(tx, bill_id)
    if bill["match_status"] == "mismatch":
        raise Conflict("This bill does not match its purchase order and receipts. Fix it, or have an approver "
                       "override the exception with a reason.", code="three_way_mismatch", details=bill["match_detail"])
    if bill["duplicate_flags"] and bill["duplicates_cleared_at"] is None:
        raise Conflict("This bill looks like a duplicate. Review the flags and clear them with a reason, or void it.",
                       code="duplicate_suspected", details={"flags": bill["duplicate_flags"]})
    lines = await _lines(tx, bill_id)
    await tx.execute("UPDATE bills SET status = 'submitted' WHERE org_id = app.current_org() AND id = %(i)s",
                     {"i": bill_id})
    centers = {ln["cost_center_id"] for ln in lines if ln["cost_center_id"]}
    request = await approvals.submit(tx, p, Submission(
        subject_type="bill", subject_id=bill_id, title=f"Bill {vendor['name']} · {bill['invoice_number']}"[:300],
        amount_minor=bill["base_total_minor"], entity_id=bill["entity_id"],
        cost_center_id=next(iter(centers)) if len(centers) == 1 else None,
        summary={"vendor": vendor["name"], "invoice_number": bill["invoice_number"],
                 "bill_date": bill["bill_date"].isoformat(), "currency": bill["currency"],
                 "total_minor": bill["total_minor"], "tds_minor": bill["tds_minor"],
                 "reverse_charge": bill["reverse_charge"], "match_status": bill["match_status"],
                 "match_override_reason": bill["match_override_reason"],
                 "duplicate_flags": [f.get("kind") for f in bill["duplicate_flags"] or []],
                 "duplicates_cleared_reason": bill["duplicates_cleared_reason"],
                 "vendor_verified": vendor["verification_status"] == "verified"},
        payload=snapshot(bill, lines)))
    await tx.execute("UPDATE bills SET approval_request_id = %(r)s WHERE org_id = app.current_org() AND id = %(i)s",
                     {"r": request["id"], "i": bill_id})
    return await get_bill(tx, bill_id)


def build_journal(bill: dict[str, Any], lines: list[dict[str, Any]], vendor_name: str) -> JournalIn:
    """Expense / asset and input-credit debits against the payable (and the reverse-charge liability).

    Amounts are converted to INR at the bill-date rate; the debit side is split from the credit side with
    ``money.allocate`` so a foreign-currency bill balances exactly, with no rounding line.
    """
    rate = bill["fx_rate_e8"]
    currency = bill["currency"]
    reverse = bill["reverse_charge"]
    debits: list[tuple[str, int, dict[str, Any]]] = []
    itc = dict.fromkeys(tax.GST_TAXES, 0)
    for ln in lines:
        line_tax = ln["cgst_minor"] + ln["sgst_minor"] + ln["igst_minor"]
        cost = ln["taxable_minor"]
        if ln["itc_eligible"]:
            for name in tax.GST_TAXES:
                itc[name] += ln[f"{name}_minor"]
        else:
            cost += line_tax  # blocked credit is part of the cost
        if cost:
            debits.append((str(ln["account_id"]), cost, {
                "cost_center_id": ln["cost_center_id"], "project_id": ln["project_id"],
                "memo": ln["description"][:500], "quantity_milli": ln["quantity_milli"]}))
    for name, amount in itc.items():
        if amount:
            debits.append((ITC_ACCOUNTS[name], amount, {"memo": f"Input {name.upper()}"
                                                        + (" (reverse charge)" if reverse else "")}))
    tax_total = bill["cgst_minor"] + bill["sgst_minor"] + bill["igst_minor"]

    payable_base = bill["base_total_minor"]
    rcm_base = common.to_base(tax_total, rate) if reverse else 0
    round_base = common.to_base(abs(bill["round_off_minor"]), rate) * (1 if bill["round_off_minor"] >= 0 else -1)
    debit_bases = allocate(payable_base + rcm_base - round_base, [amount for _, amount, _ in debits])

    jb = JournalBuilder(
        entry_date=bill["bill_date"], narration=f"Bill {vendor_name} · {bill['invoice_number']}"[:1000],
        entity_id=bill["entity_id"], source_type="bill", source_id=bill["id"], idempotency_key=f"bill:{bill['id']}",
        metadata={"vendor_id": str(bill["vendor_id"]), "invoice_number": bill["invoice_number"],
                  "reverse_charge": reverse, "currency": currency})

    def fx(amount: int) -> dict[str, Any]:
        return {} if rate is None else {"txn_currency": currency, "txn_amount_minor": amount, "fx_rate_e8": rate}

    for (account, amount, dims), base in zip(debits, debit_bases, strict=True):
        jb.debit(account, base, **{k: v for k, v in dims.items() if v is not None}, **fx(amount))
    if round_base:
        jb.debit("rounding_off", round_base, memo="Round-off on vendor invoice")
    if rcm_base:
        jb.credit("gst_rcm_payable", rcm_base, memo="GST payable under reverse charge", **fx(tax_total))
    jb.credit("accounts_payable", payable_base, party_type="vendor", party_id=bill["vendor_id"],
              memo=bill["invoice_number"][:500], **fx(bill["total_minor"]))
    return jb.build()


@approvals.on_approved("bill")
async def _post_bill(tx: Tx, request: dict[str, Any], actor: Principal | None) -> None:
    bill = await _lock_bill(tx, request["subject_id"])
    if bill["status"] != "submitted":
        raise Conflict("This bill is no longer waiting for approval.", code="bill_not_submitted")
    lines = await _lines(tx, bill["id"])
    approvals.assert_unchanged(request, snapshot(bill, lines))
    vendor = await parties.load_party(tx, bill["vendor_id"], kind="vendor")
    entry_id = await ledger.post(tx, build_journal(bill, lines, vendor["name"]), approval_request_id=request["id"],
                                 allow_soft_closed=bool(actor and actor.can("ledger.periods.manage")))
    await tx.execute(
        "UPDATE bills SET status = 'posted', posted_entry_id = %(e)s, posted_at = now(), approval_request_id = %(r)s "
        "WHERE org_id = app.current_org() AND id = %(i)s", {"e": entry_id, "r": request["id"], "i": bill["id"]})
    await tx.audit("commerce.bill_posted", "bill", bill["id"],
                   {"entry_id": str(entry_id), "total_minor": bill["total_minor"], "currency": bill["currency"],
                    "base_total_minor": bill["base_total_minor"], "tds_minor": bill["tds_minor"],
                    "reverse_charge": bill["reverse_charge"]})
    await tx.emit("bill.posted", {"bill_id": str(bill["id"]), "vendor_id": str(bill["vendor_id"]),
                                  "entry_id": str(entry_id)})


@approvals.on_rejected("bill")
async def _bill_rejected(tx: Tx, request: dict[str, Any], actor: Principal | None) -> None:
    await tx.execute(
        "UPDATE bills SET status = 'rejected' WHERE org_id = app.current_org() AND id = %(i)s AND status = 'submitted'",
        {"i": request["subject_id"]})


async def void_bill(tx: Tx, p: Principal, bill_id: uuid.UUID, reason: str) -> dict[str, Any]:
    bill = await _lock_bill(tx, bill_id)
    if bill["status"] not in EDITABLE:
        raise Conflict("Only a draft or rejected bill can be voided. A posted bill is reversed instead.",
                       code="bill_not_editable")
    await tx.execute("UPDATE bills SET status = 'void' WHERE org_id = app.current_org() AND id = %(i)s", {"i": bill_id})
    await tx.audit("commerce.bill_voided", "bill", bill_id, {"reason": reason[:300],
                                                             "invoice_number": bill["invoice_number"]})
    return await get_bill(tx, bill_id)


class ReversalIn(StrictModel):
    on: date
    reason: Reason


async def request_reversal(tx: Tx, p: Principal, bill_id: uuid.UUID, body: ReversalIn) -> dict[str, Any]:
    """Undo a posted bill that should never have been booked. Only possible while nothing is settled against it."""
    bill = await _lock_bill(tx, bill_id)
    await _assert_reversible(tx, bill)
    if body.on < bill["bill_date"]:
        raise Invalid("A reversal cannot be dated before the bill.", code="reversal_before_bill")
    payload = {"bill_id": str(bill_id), "on": body.on.isoformat(), "reason": body.reason}
    request = await approvals.submit(tx, p, Submission(
        subject_type="bill_reversal", subject_id=bill_id, title=f"Reverse bill {bill['invoice_number']}"[:300],
        amount_minor=bill["base_total_minor"], entity_id=bill["entity_id"], summary=payload, payload=payload))
    out = await get_bill(tx, bill_id)
    out["reversal_request_id"] = request["id"]
    out["reversal_status"] = request["status"]
    return out


async def _assert_reversible(tx: Tx, bill: dict[str, Any]) -> None:
    if bill["status"] != "posted":
        raise Conflict("Only a posted bill can be reversed.", code="bill_not_posted")
    busy = await tx.fetch_val(
        "SELECT 1 FROM payment_allocations WHERE org_id = app.current_org() AND bill_id = %(i)s "
        "AND status IN ('pending', 'posted') LIMIT 1", {"i": bill["id"]})
    if bill["settled_minor"] > 0 or busy:
        raise Conflict("Payments are recorded against this bill. Reverse those first.", code="bill_has_payments")


@approvals.on_approved("bill_reversal")
async def _reverse_bill(tx: Tx, request: dict[str, Any], actor: Principal | None) -> None:
    bill = await _lock_bill(tx, request["subject_id"])
    await _assert_reversible(tx, bill)
    summary = request["summary"] or {}
    approvals.assert_unchanged(request, {"bill_id": str(bill["id"]), "on": summary.get("on"),
                                         "reason": summary.get("reason")})
    on = date.fromisoformat(str(summary["on"]))
    entry_id = await ledger.reverse(tx, bill["posted_entry_id"], on=on, reason=str(summary["reason"]),
                                    approval_request_id=request["id"], idempotency_key=f"bill-reversal:{bill['id']}",
                                    allow_soft_closed=bool(actor and actor.can("ledger.periods.manage")))
    await tx.execute(
        "UPDATE bills SET status = 'reversed', reversal_entry_id = %(e)s, reversed_on = %(d)s "
        "WHERE org_id = app.current_org() AND id = %(i)s", {"e": entry_id, "d": on, "i": bill["id"]})
    await tx.audit("commerce.bill_reversed", "bill", bill["id"],
                   {"entry_id": str(entry_id), "on": on.isoformat(), "reason": str(summary["reason"])[:300]})
    await tx.emit("bill.reversed", {"bill_id": str(bill["id"]), "entry_id": str(entry_id)})


# ---------------------------------------------------------------------------------------
# Capture: a confirmed document / voice draft of kind "bill" becomes a DRAFT bill
# ---------------------------------------------------------------------------------------
def _capture_lines(extracted: dict[str, Any], intent: dict[str, Any], slabs: frozenset[int]) -> list[dict[str, Any]]:
    """Bill lines from what capture read. Figures are only ever taken from validated integers; a rate is
    accepted only if it is a slab on file."""
    lines: list[dict[str, Any]] = []
    for item in extracted.get("line_items") or []:
        if not isinstance(item, dict) or not isinstance(item.get("amount_minor"), int) or item["amount_minor"] <= 0:
            continue
        amount = item["amount_minor"]
        quantity_milli, rate_minor = 1000, amount
        try:
            quantity = Decimal(str(item.get("quantity")))
            milli = quantity * 1000
            unit = item.get("unit_rate_minor")
            if (quantity > 0 and milli == milli.to_integral_value() and isinstance(unit, int)
                    and tax.line_amount(int(milli), unit) == amount):
                quantity_milli, rate_minor = int(milli), unit
        except (InvalidOperation, ValueError):
            pass
        rate_bps = item.get("tax_rate_bps")
        lines.append({"description": (item.get("description") or "As per invoice")[:500], "hsn_sac": item.get("hsn_sac"),
                      "quantity_milli": quantity_milli, "rate_minor": rate_minor,
                      "gst_rate_bps": rate_bps if isinstance(rate_bps, int) and rate_bps in slabs else None})
    if lines:
        return lines
    intent_tax = intent.get("tax") or {}
    components = intent_tax.get("components") or {}
    doc_tax = sum(v for v in (extracted.get(f"{t}_minor") for t in tax.GST_TAXES) if isinstance(v, int)) \
        or sum(v for v in components.values() if isinstance(v, int)) or (intent_tax.get("tax_minor") or 0)
    gross = extracted.get("total_minor") or intent.get("amount_minor")
    taxable = extracted.get("subtotal_minor")
    if not isinstance(taxable, int) or taxable <= 0:
        if not isinstance(gross, int) or gross <= 0:
            return []
        treatment = intent_tax.get("treatment", "none")
        taxable = gross - doc_tax if (extracted or treatment == "inclusive") else gross
    rate_bps = intent_tax.get("rate_bps") if intent_tax.get("rate_bps") in slabs else None
    if rate_bps is None and doc_tax and taxable > 0:
        fits = [r for r in sorted(slabs) if r and abs(round_half_up(Decimal(taxable) * r / 10_000) - doc_tax) <= 100]
        rate_bps = fits[0] if len(fits) == 1 else None
    elif rate_bps is None and not doc_tax:
        rate_bps = 0
    return [{"description": (intent.get("memo") or "As per invoice")[:500], "hsn_sac": None, "quantity_milli": 1000,
             "rate_minor": taxable, "gst_rate_bps": rate_bps}]


async def bill_from_capture(c: Container, tx: Tx, p: Principal, draft: dict[str, Any]) -> dict[str, Any]:
    """Capture consumer for kind ``bill``: build a draft bill from a confirmed capture draft.

    The vendor is matched by GSTIN, then by name; if there is none it is created **unverified** — it cannot be
    paid until someone reviews it. The bill stays a draft: a person still submits it, and anything that could
    not be read with confidence stops here with a clear message instead of being guessed.
    """
    extracted = draft.get("extracted") if isinstance(draft.get("extracted"), dict) else {}
    intent = draft.get("intent") if isinstance(draft.get("intent"), dict) else {}
    name = (extracted.get("supplier_name") or intent.get("counterparty") or draft.get("counterparty") or "").strip()
    gstin: str | None = None
    if extracted.get("supplier_gstin"):
        try:
            gstin = common.validate_gstin(str(extracted["supplier_gstin"]))
        except Invalid:
            gstin = None  # capture already warned the reviewer; a bad GSTIN is never stored
    vendor = await parties.find_vendor(tx, gstin=gstin, name=name or None)
    created_vendor = False
    if vendor is None:
        if not name:
            raise Invalid("The supplier's name could not be read. Add it to the draft and confirm again.",
                          code="capture_vendor_missing")
        vendor = await parties.create_party(tx, c, p, "vendor", parties.PartyIn(name=name[:200], gstin=gstin),
                                            source="capture", verified=False)
        created_vendor = True
        await common.notify(tx, permission="commerce.vendors.manage", kind="commerce.vendor_needs_review",
                            severity="warning", title=f"New vendor from a captured bill: {vendor['name']}",
                            body="Review and verify this vendor. It cannot be paid until then.",
                            link=f"/commerce/vendors/{vendor['id']}")
    raw_date = extracted.get("invoice_date") or intent.get("entry_date") or draft.get("entry_date")
    if not raw_date:
        raise Invalid("The bill date is missing. Add it to the draft and confirm again.", code="capture_date_missing")
    bill_date = raw_date if isinstance(raw_date, date) else date.fromisoformat(str(raw_date)[:10])
    if (extracted.get("currency") or intent.get("currency") or "INR") != "INR":
        raise Invalid("Captured bills are recorded in INR. Enter a foreign-currency bill by hand with its rate.",
                      code="capture_foreign_currency")
    slabs, _ = await tax.allowed_rates(tx, bill_date)
    raw_lines = _capture_lines(extracted, intent, slabs)
    if not raw_lines:
        raise Invalid("No amount could be read for this bill.", code="capture_amount_missing")
    if any(ln["gst_rate_bps"] is None for ln in raw_lines):
        raise Invalid("The tax on this document does not correspond to a single GST rate on file. Enter the bill "
                      "lines by hand.", code="capture_tax_unclear")
    category = (intent.get("category_account") or {}).get("id")
    if category is None and vendor["default_account_id"] is None:
        raise Invalid("Choose an expense category for this bill.", code="account_required")
    number = extracted.get("invoice_number") or intent.get("reference")
    placeholder = not number
    draft_id = uuid.UUID(str(draft["id"])) if draft.get("id") else None
    if placeholder:
        number = f"CAPTURE-{(draft_id or uuid.uuid4()).hex[:10].upper()}"

    def body_with(round_off: int) -> BillIn:
        return BillIn(
            vendor_id=vendor["id"], invoice_number=str(number)[:64], bill_date=bill_date, round_off_minor=round_off,
            notes=("Invoice number was not captured — replace the placeholder before submitting."
                   if placeholder else None),
            lines=[BillLineIn(description=ln["description"], hsn_sac=ln["hsn_sac"], quantity_milli=ln["quantity_milli"],
                              rate_minor=ln["rate_minor"], gst_rate_bps=ln["gst_rate_bps"],
                              account=str(category) if category else None,
                              cost_center_id=intent.get("cost_center_id"), project_id=intent.get("project_id"))
                   for ln in raw_lines])

    entity = await common.resolve_entity(tx, p, None)
    stated = extracted.get("total_minor") or intent.get("amount_minor") or draft.get("amount_minor")
    round_off = 0
    if isinstance(stated, int):
        computed = await _compute(tx, p, body_with(0), bill_id=None, entity=entity, vendor=vendor)
        gap = stated - computed["total_minor"]
        if abs(gap) > 99:
            raise Invalid(
                f"The document total ({format_inr(stated)}) does not agree with its lines and tax "
                f"({format_inr(computed['total_minor'])}). Review the draft and enter the bill by hand.",
                code="capture_total_mismatch",
                details={"stated_minor": stated, "computed_minor": computed["total_minor"]})
        round_off = gap
    bill = await create_bill(tx, p, body_with(round_off), source="capture", capture_draft_id=draft_id)
    if draft.get("document_object_id"):
        obj = await storage.meta(tx, uuid.UUID(str(draft["document_object_id"])))
        await link_object(tx, p.user_id, await _lock_bill(tx, bill["id"]), obj)
        bill = await get_bill(tx, bill["id"])
    return {"type": "bill", "id": str(bill["id"]), "status": bill["status"],
            "title": f"Draft bill {bill['invoice_number']} · {vendor['name']}",
            "vendor_id": str(vendor["id"]), "vendor_created": created_vendor,
            "vendor_verified": vendor["verification_status"] == "verified"}
