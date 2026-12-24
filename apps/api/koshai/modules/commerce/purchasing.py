"""Purchase orders, goods / service receipt notes and the 3-way match (PO ↔ receipt ↔ bill).

A PO is a commitment, so issuing one goes through the approval engine (subject
``purchase_order``); nothing here touches the ledger. Receipts are append-only facts.
:func:`match_bill` compares a bill with what was ordered and what was received, within the
workspace's configured quantity / price tolerances.
"""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from typing import Any, Literal

from pydantic import Field

from koshai.core.db import Tx
from koshai.core.deps import Principal
from koshai.core.errors import Conflict, Invalid, NotFound
from koshai.core.money import round_half_up
from koshai.modules.approvals import engine as approvals
from koshai.modules.approvals.engine import Submission
from koshai.modules.commerce import common, parties, tax
from koshai.modules.commerce.common import HsnSac, Note, Paise, QuantityMilli, RateBps, ShortText, StrictModel

RECEIVABLE_STATES = ("open", "partially_received")
BILLABLE_STATES = ("open", "partially_received", "received", "closed")


class PoLineIn(StrictModel):
    description: ShortText
    hsn_sac: HsnSac | None = None
    quantity_milli: QuantityMilli = 1000
    rate_minor: Paise
    gst_rate_bps: RateBps = 0
    account: str | None = Field(default=None, max_length=64)
    cost_center_id: uuid.UUID | None = None
    project_id: uuid.UUID | None = None


class PurchaseOrderIn(StrictModel):
    vendor_id: uuid.UUID
    entity_id: uuid.UUID | None = None
    po_number: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9/_.-]{0,39}$")
    po_date: date
    expected_on: date | None = None
    currency: common.Currency | None = None
    notes: Note | None = None
    lines: list[PoLineIn] = Field(min_length=1, max_length=200)


class GrnLineIn(StrictModel):
    po_line_id: uuid.UUID
    accepted_milli: int = Field(ge=0, le=10**12)
    rejected_milli: int = Field(default=0, ge=0, le=10**12)


class GoodsReceiptIn(StrictModel):
    grn_number: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9/_.-]{0,39}$")
    kind: Literal["goods", "service"] = "goods"
    received_on: date
    notes: Note | None = None
    lines: list[GrnLineIn] = Field(min_length=1, max_length=200)


# ---------------------------------------------------------------------------------------
# Purchase orders
# ---------------------------------------------------------------------------------------
async def _next_number(tx: Tx, table: str, column: str, prefix: str) -> str:
    """Sequential human-friendly number, serialised per tenant with an advisory lock."""
    await tx.lock(f"commerce.{table}.number")
    last = await tx.fetch_val(
        f"SELECT max(substring({column} FROM %(re)s)::bigint) FROM {table} "  # noqa: S608 - constant identifiers
        "WHERE org_id = app.current_org()", {"re": f"^{prefix}-([0-9]{{1,12}})$"})
    return f"{prefix}-{int(last or 0) + 1:05d}"


async def _prepare_lines(tx: Tx, vendor: dict[str, Any], lines: list[PoLineIn]) -> list[dict[str, Any]]:
    await common.check_dimensions(tx, {ln.cost_center_id for ln in lines if ln.cost_center_id},
                                  {ln.project_id for ln in lines if ln.project_id})
    out = []
    for number, line in enumerate(lines, start=1):
        ref = line.account or vendor["default_account_id"]
        if ref is None:
            raise Invalid(f"Line {number} needs an account (the vendor has no default).", code="account_required")
        account = await common.require_account(tx, ref, types=("expense", "asset"), what="purchase account")
        out.append({"line_no": number, "description": line.description, "hsn_sac": line.hsn_sac,
                    "quantity_milli": line.quantity_milli, "rate_minor": line.rate_minor,
                    "amount_minor": tax.line_amount(line.quantity_milli, line.rate_minor),
                    "gst_rate_bps": line.gst_rate_bps, "account_id": account["id"],
                    "cost_center_id": line.cost_center_id, "project_id": line.project_id})
    return out


async def _insert_lines(tx: Tx, po_id: uuid.UUID, lines: list[dict[str, Any]]) -> None:
    for line in lines:
        await tx.execute(
            "INSERT INTO purchase_order_lines (org_id, po_id, line_no, description, hsn_sac, quantity_milli, rate_minor, "
            " amount_minor, gst_rate_bps, account_id, cost_center_id, project_id) "
            "VALUES (app.current_org(), %(po)s, %(line_no)s, %(description)s, %(hsn_sac)s, %(quantity_milli)s, "
            " %(rate_minor)s, %(amount_minor)s, %(gst_rate_bps)s, %(account_id)s, %(cost_center_id)s, %(project_id)s)",
            {**line, "po": po_id})


async def create_po(tx: Tx, p: Principal, body: PurchaseOrderIn) -> dict[str, Any]:
    entity = await common.resolve_entity(tx, p, body.entity_id)
    vendor = await parties.load_party(tx, body.vendor_id, kind="vendor")
    if vendor["status"] != "active":
        raise Conflict(f"{vendor['name']} is archived.", code="vendor_archived")
    lines = await _prepare_lines(tx, vendor, body.lines)
    number = body.po_number or await _next_number(tx, "purchase_orders", "po_number", "PO")
    if await tx.fetch_val("SELECT 1 FROM purchase_orders WHERE org_id = app.current_org() AND po_number = %(n)s",
                          {"n": number}):
        raise Conflict(f"Purchase order {number} already exists.", code="duplicate_po_number")
    row = await tx.fetch_one(
        "INSERT INTO purchase_orders (org_id, entity_id, vendor_id, po_number, po_date, expected_on, currency, "
        " total_minor, notes, created_by) VALUES (app.current_org(), %(e)s, %(v)s, %(n)s, %(d)s, %(x)s, %(c)s, %(t)s, "
        " %(notes)s, %(u)s) RETURNING id",
        {"e": entity["id"], "v": vendor["id"], "n": number, "d": body.po_date, "x": body.expected_on,
         "c": body.currency or vendor["currency"], "t": sum(ln["amount_minor"] for ln in lines), "notes": body.notes,
         "u": p.user_id})
    assert row is not None
    await _insert_lines(tx, row["id"], lines)
    await tx.audit("commerce.po_created", "purchase_order", row["id"],
                   {"po_number": number, "vendor_id": str(vendor["id"]), "lines": len(lines),
                    "total_minor": sum(ln["amount_minor"] for ln in lines)})
    return await get_po(tx, row["id"])


async def update_po(tx: Tx, p: Principal, po_id: uuid.UUID, body: PurchaseOrderIn) -> dict[str, Any]:
    po = await _lock_po(tx, po_id)
    if po["status"] not in ("draft", "rejected"):
        raise Conflict("Only a draft purchase order can be edited.", code="po_not_editable")
    if body.vendor_id != po["vendor_id"]:
        raise Invalid("The vendor of a purchase order cannot change. Cancel it and raise a new one.")
    vendor = await parties.load_party(tx, po["vendor_id"], kind="vendor")
    lines = await _prepare_lines(tx, vendor, body.lines)
    await tx.execute("DELETE FROM purchase_order_lines WHERE org_id = app.current_org() AND po_id = %(i)s", {"i": po_id})
    await _insert_lines(tx, po_id, lines)
    await tx.execute(
        "UPDATE purchase_orders SET po_date = %(d)s, expected_on = %(x)s, currency = %(c)s, total_minor = %(t)s, "
        "notes = %(n)s, status = 'draft' WHERE org_id = app.current_org() AND id = %(i)s",
        {"d": body.po_date, "x": body.expected_on, "c": body.currency or po["currency"],
         "t": sum(ln["amount_minor"] for ln in lines), "n": body.notes, "i": po_id})
    await tx.audit("commerce.po_updated", "purchase_order", po_id,
                   {"lines": len(lines), "total_minor": sum(ln["amount_minor"] for ln in lines)})
    return await get_po(tx, po_id)


async def _lock_po(tx: Tx, po_id: uuid.UUID) -> dict[str, Any]:
    po = await tx.fetch_one(
        "SELECT * FROM purchase_orders WHERE org_id = app.current_org() AND id = %(i)s FOR UPDATE", {"i": po_id})
    if po is None:
        raise NotFound("Purchase order not found.")
    return po


async def _po_lines(tx: Tx, po_id: uuid.UUID) -> list[dict[str, Any]]:
    return await tx.fetch_all(
        "SELECT l.id, l.line_no, l.description, l.hsn_sac, l.quantity_milli, l.rate_minor, l.amount_minor, "
        "       l.gst_rate_bps, l.account_id, a.code AS account_code, a.name AS account_name, l.cost_center_id, "
        "       l.project_id, "
        "       coalesce((SELECT sum(g.accepted_milli) FROM goods_receipt_lines g WHERE g.org_id = l.org_id "
        "                  AND g.po_line_id = l.id), 0)::bigint AS received_milli, "
        "       coalesce((SELECT sum(bl.quantity_milli) FROM bill_lines bl JOIN bills b ON b.org_id = bl.org_id "
        "                  AND b.id = bl.bill_id WHERE bl.org_id = l.org_id AND bl.po_line_id = l.id "
        "                  AND b.status IN ('submitted', 'posted')), 0)::bigint AS billed_milli "
        "FROM purchase_order_lines l JOIN accounts a ON a.org_id = l.org_id AND a.id = l.account_id "
        "WHERE l.org_id = app.current_org() AND l.po_id = %(i)s ORDER BY l.line_no", {"i": po_id})


def _po_snapshot(po: dict[str, Any], lines: list[dict[str, Any]]) -> dict[str, Any]:
    return {"po_id": str(po["id"]), "po_number": po["po_number"], "vendor_id": str(po["vendor_id"]),
            "currency": po["currency"], "total_minor": po["total_minor"],
            "lines": [[ln["line_no"], ln["quantity_milli"], ln["rate_minor"], str(ln["account_id"]),
                       str(ln["cost_center_id"] or "")] for ln in lines]}


async def get_po(tx: Tx, po_id: uuid.UUID) -> dict[str, Any]:
    po = await tx.fetch_one(
        "SELECT po.*, v.name AS vendor_name, ar.status AS approval_status, ar.version AS approval_version "
        "FROM purchase_orders po JOIN parties v ON v.org_id = po.org_id AND v.id = po.vendor_id "
        "LEFT JOIN approval_requests ar ON ar.org_id = po.org_id AND ar.id = po.approval_request_id "
        "WHERE po.org_id = app.current_org() AND po.id = %(i)s", {"i": po_id})
    if po is None:
        raise NotFound("Purchase order not found.")
    po["lines"] = await _po_lines(tx, po_id)
    po["receipts"] = await tx.fetch_all(
        "SELECT g.id, g.grn_number, g.kind, g.received_on, g.notes, g.received_by, g.created_at, "
        "       (SELECT coalesce(jsonb_agg(jsonb_build_object('po_line_id', gl.po_line_id, 'accepted_milli', "
        "               gl.accepted_milli, 'rejected_milli', gl.rejected_milli)), '[]'::jsonb) "
        "          FROM goods_receipt_lines gl WHERE gl.org_id = g.org_id AND gl.grn_id = g.id) AS lines "
        "FROM goods_receipts g WHERE g.org_id = app.current_org() AND g.po_id = %(i)s ORDER BY g.received_on, g.created_at",
        {"i": po_id})
    return po


async def list_pos(tx: Tx, *, vendor_id: uuid.UUID | None, status: str | None, limit: int, offset: int) -> dict[str, Any]:
    rows = await tx.fetch_all(
        "SELECT po.id, po.po_number, po.po_date, po.expected_on, po.currency, po.status, po.total_minor, po.vendor_id, "
        "       v.name AS vendor_name, po.created_at, count(*) OVER () AS total "
        "FROM purchase_orders po JOIN parties v ON v.org_id = po.org_id AND v.id = po.vendor_id "
        "WHERE po.org_id = app.current_org() AND (%(v)s::uuid IS NULL OR po.vendor_id = %(v)s) "
        "AND (%(s)s::text IS NULL OR po.status = %(s)s) ORDER BY po.po_date DESC, po.created_at DESC "
        "LIMIT %(limit)s OFFSET %(offset)s", {"v": vendor_id, "s": status, **common.clamp_page(limit, offset)})
    return common.paged(rows)


async def submit_po(tx: Tx, p: Principal, po_id: uuid.UUID) -> dict[str, Any]:
    po = await _lock_po(tx, po_id)
    if po["status"] not in ("draft", "rejected"):
        raise Conflict(f"This purchase order is already {po['status'].replace('_', ' ')}.", code="po_not_draft")
    vendor = await parties.load_party(tx, po["vendor_id"], kind="vendor")
    lines = await _po_lines(tx, po_id)
    await tx.execute("UPDATE purchase_orders SET status = 'submitted' WHERE org_id = app.current_org() AND id = %(i)s",
                     {"i": po_id})
    centers = {ln["cost_center_id"] for ln in lines if ln["cost_center_id"]}
    request = await approvals.submit(tx, p, Submission(
        subject_type="purchase_order", subject_id=po_id, title=f"PO {po['po_number']} · {vendor['name']}"[:300],
        amount_minor=po["total_minor"], currency=po["currency"], entity_id=po["entity_id"],
        cost_center_id=next(iter(centers)) if len(centers) == 1 else None,
        summary={"vendor": vendor["name"], "po_number": po["po_number"], "lines": len(lines),
                 "po_date": po["po_date"].isoformat()},
        payload=_po_snapshot(po, lines)))
    await tx.execute("UPDATE purchase_orders SET approval_request_id = %(r)s WHERE org_id = app.current_org() AND id = %(i)s",
                     {"r": request["id"], "i": po_id})
    return await get_po(tx, po_id)


@approvals.on_approved("purchase_order")
async def _po_approved(tx: Tx, request: dict[str, Any], actor: Principal | None) -> None:
    po = await _lock_po(tx, request["subject_id"])
    if po["status"] != "submitted":
        raise Conflict("This purchase order is no longer waiting for approval.", code="po_not_submitted")
    approvals.assert_unchanged(request, _po_snapshot(po, await _po_lines(tx, po["id"])))
    await tx.execute("UPDATE purchase_orders SET status = 'open' WHERE org_id = app.current_org() AND id = %(i)s",
                     {"i": po["id"]})
    await tx.audit("commerce.po_issued", "purchase_order", po["id"],
                   {"po_number": po["po_number"], "total_minor": po["total_minor"]})
    await tx.emit("po.issued", {"po_id": str(po["id"])})


@approvals.on_rejected("purchase_order")
async def _po_rejected(tx: Tx, request: dict[str, Any], actor: Principal | None) -> None:
    await tx.execute(
        "UPDATE purchase_orders SET status = 'rejected' WHERE org_id = app.current_org() AND id = %(i)s "
        "AND status = 'submitted'", {"i": request["subject_id"]})


async def close_po(tx: Tx, p: Principal, po_id: uuid.UUID, *, cancel: bool) -> dict[str, Any]:
    po = await _lock_po(tx, po_id)
    if cancel:
        if po["status"] not in ("draft", "rejected", "open"):
            raise Conflict("Only a draft or un-received purchase order can be cancelled.", code="po_not_cancellable")
        used = await tx.fetch_val(
            "SELECT (SELECT count(*) FROM goods_receipts g WHERE g.org_id = app.current_org() AND g.po_id = %(i)s) + "
            "       (SELECT count(*) FROM bills b WHERE b.org_id = app.current_org() AND b.po_id = %(i)s "
            "         AND b.status NOT IN ('void', 'reversed'))", {"i": po_id})
        if used:
            raise Conflict("This purchase order already has receipts or bills; close it instead.", code="po_in_use")
        status = "cancelled"
    else:
        if po["status"] not in ("open", "partially_received", "received"):
            raise Conflict("Only an issued purchase order can be closed.", code="po_not_closable")
        status = "closed"
    await tx.execute("UPDATE purchase_orders SET status = %(s)s WHERE org_id = app.current_org() AND id = %(i)s",
                     {"s": status, "i": po_id})
    await tx.audit(f"commerce.po_{status}", "purchase_order", po_id, {"po_number": po["po_number"]})
    return await get_po(tx, po_id)


# ---------------------------------------------------------------------------------------
# Receipts
# ---------------------------------------------------------------------------------------
async def record_receipt_note(tx: Tx, p: Principal, po_id: uuid.UUID, body: GoodsReceiptIn) -> dict[str, Any]:
    po = await _lock_po(tx, po_id)
    if po["status"] not in RECEIVABLE_STATES:
        raise Conflict("Receipts can only be recorded against an issued purchase order that is not fully received.",
                       code="po_not_receivable")
    lines = {ln["id"]: ln for ln in await _po_lines(tx, po_id)}
    settings = await common.get_settings(tx)
    seen: set[uuid.UUID] = set()
    for line in body.lines:
        if line.po_line_id in seen:
            raise Invalid("A purchase-order line appears twice in this receipt.", code="duplicate_line")
        seen.add(line.po_line_id)
        if line.accepted_milli + line.rejected_milli == 0:
            raise Invalid("A receipt line needs an accepted or rejected quantity.", code="empty_receipt_line")
        po_line = lines.get(line.po_line_id)
        if po_line is None:
            raise Invalid("A receipt line does not belong to this purchase order.", code="unknown_po_line")
        ceiling = po_line["quantity_milli"] + _tolerance(po_line["quantity_milli"], settings["match_qty_tolerance_bps"])
        if po_line["received_milli"] + line.accepted_milli > ceiling:
            raise Invalid(
                f"Line {po_line['line_no']}: accepting this would exceed the ordered quantity "
                f"({_qty(po_line['quantity_milli'])} ordered, {_qty(po_line['received_milli'])} already received).",
                code="over_receipt", details={"po_line_id": str(line.po_line_id)})
    number = body.grn_number or await _next_number(tx, "goods_receipts", "grn_number", "GRN")
    if await tx.fetch_val("SELECT 1 FROM goods_receipts WHERE org_id = app.current_org() AND grn_number = %(n)s",
                          {"n": number}):
        raise Conflict(f"Receipt note {number} already exists.", code="duplicate_grn_number")
    grn = await tx.fetch_one(
        "INSERT INTO goods_receipts (org_id, po_id, grn_number, kind, received_on, notes, received_by) "
        "VALUES (app.current_org(), %(po)s, %(n)s, %(k)s, %(d)s, %(notes)s, %(u)s) RETURNING id",
        {"po": po_id, "n": number, "k": body.kind, "d": body.received_on, "notes": body.notes, "u": p.user_id})
    assert grn is not None
    for line in body.lines:
        await tx.execute(
            "INSERT INTO goods_receipt_lines (org_id, grn_id, po_line_id, accepted_milli, rejected_milli) "
            "VALUES (app.current_org(), %(g)s, %(l)s, %(a)s, %(r)s)",
            {"g": grn["id"], "l": line.po_line_id, "a": line.accepted_milli, "r": line.rejected_milli})
    fresh = await _po_lines(tx, po_id)
    complete = all(ln["received_milli"] >= ln["quantity_milli"] for ln in fresh)
    await tx.execute("UPDATE purchase_orders SET status = %(s)s WHERE org_id = app.current_org() AND id = %(i)s",
                     {"s": "received" if complete else "partially_received", "i": po_id})
    await tx.audit("commerce.grn_recorded", "goods_receipt", grn["id"],
                   {"po_id": str(po_id), "grn_number": number, "lines": len(body.lines), "complete": complete})
    await tx.emit("grn.recorded", {"grn_id": str(grn["id"]), "po_id": str(po_id)})
    return await get_po(tx, po_id)


# ---------------------------------------------------------------------------------------
# 3-way match
# ---------------------------------------------------------------------------------------
def _tolerance(value: int, bps: int) -> int:
    return round_half_up(Decimal(value) * bps / Decimal(10_000))


def _qty(milli: int) -> str:
    return format(Decimal(milli) / 1000, "f").rstrip("0").rstrip(".") or "0"


async def match_bill(tx: Tx, *, po_id: uuid.UUID | None, vendor_id: uuid.UUID, currency: str,
                     bill_id: uuid.UUID | None, lines: list[dict[str, Any]]) -> tuple[str, dict[str, Any]]:
    """Compare a bill's lines with the order and with what has actually been received.

    Returns ``(status, detail)`` where status is ``not_applicable`` | ``matched`` | ``within_tolerance`` |
    ``mismatch``. Quantity: everything billed so far (other submitted/posted bills + this one) may not
    exceed the accepted receipts. Price: the billed unit rate may not exceed the ordered rate. Both
    allow the workspace's tolerance.
    """
    if po_id is None:
        if any(line.get("po_line_id") for line in lines):
            raise Invalid("Bill lines reference a purchase order, but the bill does not.", code="po_required")
        return "not_applicable", {}
    po = await tx.fetch_one("SELECT * FROM purchase_orders WHERE org_id = app.current_org() AND id = %(i)s",
                            {"i": po_id})
    if po is None:
        raise Invalid("Unknown purchase order.", code="unknown_po")
    if po["vendor_id"] != vendor_id:
        raise Invalid("That purchase order belongs to a different vendor.", code="po_vendor_mismatch")
    if po["status"] not in BILLABLE_STATES:
        raise Invalid(f"Purchase order {po['po_number']} is {po['status'].replace('_', ' ')}; it cannot be billed.",
                      code="po_not_billable")
    if po["currency"] != currency:
        raise Invalid(f"Purchase order {po['po_number']} is in {po['currency']}, the bill is in {currency}.",
                      code="po_currency_mismatch")
    settings = await common.get_settings(tx)
    qty_bps, price_bps = settings["match_qty_tolerance_bps"], settings["match_price_tolerance_bps"]
    po_lines = {ln["id"]: ln for ln in await tx.fetch_all(
        "SELECT l.id, l.line_no, l.quantity_milli, l.rate_minor, "
        "       coalesce((SELECT sum(g.accepted_milli) FROM goods_receipt_lines g WHERE g.org_id = l.org_id "
        "                  AND g.po_line_id = l.id), 0)::bigint AS received_milli, "
        "       coalesce((SELECT sum(bl.quantity_milli) FROM bill_lines bl JOIN bills b ON b.org_id = bl.org_id "
        "                  AND b.id = bl.bill_id WHERE bl.org_id = l.org_id AND bl.po_line_id = l.id "
        "                  AND b.status IN ('submitted', 'posted') AND b.id IS DISTINCT FROM %(x)s), 0)::bigint AS billed_milli "
        "FROM purchase_order_lines l WHERE l.org_id = app.current_org() AND l.po_id = %(i)s",
        {"i": po_id, "x": bill_id})}

    billed_now: dict[uuid.UUID, int] = {}
    results: list[dict[str, Any]] = []
    worst = "matched"

    def grade(level: str) -> None:
        nonlocal worst
        order = ("matched", "within_tolerance", "mismatch")
        if order.index(level) > order.index(worst):
            worst = level

    for line in lines:
        ref = line.get("po_line_id")
        if ref is None:
            results.append({"line_no": line["line_no"], "issues": ["not_on_purchase_order"], "result": "mismatch"})
            grade("mismatch")
            continue
        po_line = po_lines.get(ref)
        if po_line is None:
            raise Invalid(f"Bill line {line['line_no']} references a line that is not on purchase order "
                          f"{po['po_number']}.", code="unknown_po_line")
        billed_now[ref] = billed_now.get(ref, 0) + line["quantity_milli"]
        issues: list[str] = []
        level = "matched"
        over_price = line["rate_minor"] - po_line["rate_minor"]
        if over_price > 0:
            within = over_price <= _tolerance(po_line["rate_minor"], price_bps)
            issues.append("price_within_tolerance" if within else "price_above_order")
            level = "within_tolerance" if within else "mismatch"
        results.append({"line_no": line["line_no"], "po_line_id": str(ref), "po_line_no": po_line["line_no"],
                        "billed_rate_minor": line["rate_minor"], "ordered_rate_minor": po_line["rate_minor"],
                        "billed_milli": line["quantity_milli"], "issues": issues, "result": level})
        grade(level)

    for ref, quantity in billed_now.items():
        po_line = po_lines[ref]
        excess = po_line["billed_milli"] + quantity - po_line["received_milli"]
        entry = next(r for r in results if r.get("po_line_id") == str(ref))
        entry.update(ordered_milli=po_line["quantity_milli"], received_milli=po_line["received_milli"],
                     previously_billed_milli=po_line["billed_milli"])
        if excess > 0:
            within = excess <= _tolerance(po_line["received_milli"], qty_bps)
            entry["issues"].append("quantity_within_tolerance" if within else "quantity_exceeds_received")
            level = "within_tolerance" if within else "mismatch"
            if ("matched", "within_tolerance", "mismatch").index(level) > \
                    ("matched", "within_tolerance", "mismatch").index(entry["result"]):
                entry["result"] = level
            grade(level)
    return worst, {"po_id": str(po_id), "po_number": po["po_number"], "qty_tolerance_bps": qty_bps,
                   "price_tolerance_bps": price_bps, "lines": results}
