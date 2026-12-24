"""Customer receivables: invoices, credit notes, debit notes, gapless numbering, exports and
collection-reminder drafts.

* Numbers are issued only when a document posts, inside the posting transaction, by
  ``app.next_document_number`` (row-locked sequence per entity / fiscal year / type): gapless and
  safe under concurrency.
* GST split (CGST+SGST vs IGST) follows entity state vs place of supply, from statutory rules.
* Exports are zero-rated only when a Letter of Undertaking valid on the invoice date is on file
  for the entity. Without one the invoice is flagged ``lut_missing`` and IGST is charged at the
  line rates — never silently zero-rated.
* A credit note is applied to its original invoice when it posts; anything left over stays an
  open credit that can be applied to later invoices. Applications need no journal: both sides
  live in the receivables control account.
* Reminders are drafts. A person approves each one; this module sends nothing.
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from typing import Any

from pydantic import Field

from koshai.core.db import J, Tx
from koshai.core.deps import Principal
from koshai.core.errors import Conflict, Invalid, NotFound
from koshai.core.money import allocate, format_inr, from_minor
from koshai.modules.approvals import engine as approvals
from koshai.modules.approvals.engine import Submission
from koshai.modules.commerce import common, parties, tax
from koshai.modules.commerce.common import (
    FxRate,
    HsnSac,
    Note,
    Paise,
    QuantityMilli,
    RateBps,
    ShortText,
    StateCode,
    StrictModel,
)
from koshai.modules.ledger import service as ledger
from koshai.modules.ledger.service import JournalBuilder, JournalIn

PREFIX_SETTING = {"invoice": "invoice_prefix", "credit_note": "credit_note_prefix", "debit_note": "debit_note_prefix"}

EDITABLE = ("draft", "rejected")
OUTPUT_GST_ACCOUNTS = {"cgst": "gst_output_cgst", "sgst": "gst_output_sgst", "igst": "gst_output_igst"}


class InvoiceLineIn(StrictModel):
    description: ShortText
    hsn_sac: HsnSac | None = None
    quantity_milli: QuantityMilli = 1000
    rate_minor: Paise
    gst_rate_bps: RateBps = 0
    account: str | None = Field(default=None, max_length=64)
    cost_center_id: uuid.UUID | None = None
    project_id: uuid.UUID | None = None


class InvoiceIn(StrictModel):
    customer_id: uuid.UUID
    entity_id: uuid.UUID | None = None
    doc_type: str = Field(default="invoice", pattern=r"^(invoice|credit_note|debit_note)$")
    original_invoice_id: uuid.UUID | None = None
    invoice_date: date
    due_date: date | None = None
    currency: common.Currency | None = None
    fx_rate_e8: FxRate | None = None
    place_of_supply: StateCode | None = None
    export_kind: str | None = Field(default=None, pattern=r"^(goods|services)$")
    lut_id: uuid.UUID | None = None
    discount_minor: Paise = 0
    round_off_minor: int = Field(default=0, ge=-99, le=99)
    reason: str | None = Field(default=None, max_length=1000, description="Why a credit / debit note is issued")
    notes: Note | None = None
    lines: list[InvoiceLineIn] = Field(min_length=1, max_length=500)


async def _compute(tx: Tx, body: InvoiceIn, *, entity: dict[str, Any], customer: dict[str, Any]) -> dict[str, Any]:
    due = body.due_date or (body.invoice_date + timedelta(days=int(customer["payment_terms_days"])))
    if due < body.invoice_date:
        raise Invalid("Due date must be on or after invoice date.")
    currency = body.currency or customer["currency"]
    supplied_rate = body.fx_rate_e8

    if body.doc_type != "invoice":
        if body.original_invoice_id is None:
            raise Invalid("Credit and debit notes must reference an original invoice.", code="original_required")
        orig = await tx.fetch_one(
            "SELECT id, customer_id, status, doc_type, currency, fx_rate_e8, total_minor, invoice_date, number "
            "FROM invoices WHERE org_id = app.current_org() AND id = %(i)s", {"i": body.original_invoice_id})
        if orig is None or orig["customer_id"] != customer["id"] or orig["status"] != "posted" \
                or orig["doc_type"] != "invoice":
            raise Invalid("Original invoice must be a posted invoice for the same customer.", code="original_invalid")
        if body.invoice_date < orig["invoice_date"]:
            raise Invalid("A credit or debit note cannot be dated before its invoice.", code="note_before_invoice")
        if currency != orig["currency"]:
            raise Invalid("A credit or debit note is issued in the currency of its invoice.", code="currency_mismatch")
        if body.doc_type == "credit_note":
            supplied_rate = orig["fx_rate_e8"]  # a credit note unwinds the invoice at the invoice's own rate
    elif body.original_invoice_id is not None:
        raise Invalid("Only credit and debit notes reference an original invoice.", code="original_not_applicable")
    fx_rate = await common.document_rate(tx, currency, body.invoice_date, supplied_rate)

    entity_state = common.normalize_state(entity["state_code"]) if entity["state_code"] else None
    export = customer["registration"] == "overseas" or customer["country"] != "IN" or body.export_kind is not None
    flags: list[str] = []
    citations: list[dict[str, Any]] = []
    lut: dict[str, Any] | None = None
    zero_rated = False
    if export:
        requires_lut, without_lut, rule = await tax.export_treatment(tx, on=body.invoice_date)
        citations.append(rule.citation())
        if body.lut_id is not None:
            lut = await tx.fetch_one(
                "SELECT id, lut_number, valid_from, valid_to FROM export_luts WHERE org_id = app.current_org() "
                "AND id = %(i)s AND entity_id = %(e)s AND revoked_at IS NULL", {"i": body.lut_id, "e": entity["id"]})
            if lut is None:
                raise NotFound("Export LUT not found.")
            if not (lut["valid_from"] <= body.invoice_date <= lut["valid_to"]):
                raise Invalid("Export LUT is not valid on the invoice date.", code="lut_not_valid")
        else:
            lut = await parties.lut_on(tx, entity["id"], body.invoice_date)
        zero_rated = lut is not None or not requires_lut
        if not zero_rated:
            flags.append("lut_missing")
            assert without_lut == "igst_payable"
    pos = None if export else (body.place_of_supply or customer["state_code"] or entity_state)
    supply_type = tax.supply_type_for(supplier_state=entity_state, place_of_supply=pos,
                                      cross_border="export" if export else None)
    rates = {line.gst_rate_bps for line in body.lines}
    gst = await tax.gst_context(tx, on=body.invoice_date, supply_type=supply_type, rates_bps=rates,
                                state=entity_state, charge_tax=not zero_rated)
    citations += gst.citations

    amounts = [tax.line_amount(line.quantity_milli, line.rate_minor) for line in body.lines]
    discounts = tax.spread_discount(body.discount_minor, amounts)
    await common.check_dimensions(tx, {line.cost_center_id for line in body.lines if line.cost_center_id},
                                  {line.project_id for line in body.lines if line.project_id})
    lines_out: list[dict[str, Any]] = []
    for idx, (line, amt, disc) in enumerate(zip(body.lines, amounts, discounts, strict=True), start=1):
        taxable = amt - disc
        acc = await common.require_account(tx, line.account or customer["default_account_id"] or "revenue_sales",
                                           types=("income", "liability"), what="revenue account")
        rate = 0 if zero_rated else line.gst_rate_bps
        split = gst.tax_line(taxable, rate)
        lines_out.append({
            "line_no": idx, "description": line.description, "hsn_sac": line.hsn_sac,
            "quantity_milli": line.quantity_milli, "rate_minor": line.rate_minor, "amount_minor": amt,
            "discount_minor": disc, "taxable_minor": taxable, "gst_rate_bps": rate, "cgst_minor": split["cgst"],
            "sgst_minor": split["sgst"], "igst_minor": split["igst"], "account_id": acc["id"],
            "cost_center_id": line.cost_center_id, "project_id": line.project_id})

    taxable_total = sum(x["taxable_minor"] for x in lines_out)
    cgst, sgst, igst = (sum(x[f"{t}_minor"] for x in lines_out) for t in tax.GST_TAXES)
    total = taxable_total + cgst + sgst + igst + body.round_off_minor
    if taxable_total <= 0 or total <= 0:
        raise Invalid("Invoice total must be greater than zero.", code="empty_invoice")
    if body.doc_type == "credit_note":
        credited = int(await tx.fetch_val(
            "SELECT coalesce(sum(total_minor), 0) FROM invoices WHERE org_id = app.current_org() "
            "AND original_invoice_id = %(o)s AND doc_type = 'credit_note' AND status IN ('submitted', 'posted')",
            {"o": body.original_invoice_id}) or 0)
        if total + credited > orig["total_minor"]:
            raise Invalid("Credit notes cannot exceed the value of the original invoice.", code="credit_exceeds_invoice",
                          details={"invoice_total_minor": orig["total_minor"], "already_credited_minor": credited})
    return {
        "entity": entity, "customer": customer, "due_date": due, "currency": currency, "fx_rate_e8": fx_rate,
        "place_of_supply": pos, "supply_type": gst.supply_type if (gst.components or export) else "none",
        "export_kind": (body.export_kind or "services") if export else None,
        "lut_id": lut["id"] if (lut and export) else None, "lut_number": lut["lut_number"] if (lut and export) else None,
        "flags": flags, "subtotal_minor": sum(amounts), "discount_minor": body.discount_minor,
        "taxable_minor": taxable_total, "cgst_minor": cgst, "sgst_minor": sgst, "igst_minor": igst,
        "round_off_minor": body.round_off_minor, "total_minor": total,
        "base_total_minor": common.to_base(total, fx_rate),
        "tax_detail": {"gst_citations": citations, "rules": citations, "zero_rated": zero_rated, "export": export,
                       "unverified_rules": any(c.get("verification_status") != "verified" for c in citations)},
        "lines": lines_out,
    }


async def _write_lines(tx: Tx, invoice_id: uuid.UUID, lines: list[dict[str, Any]]) -> None:
    await tx.execute("DELETE FROM invoice_lines WHERE org_id = app.current_org() AND invoice_id = %(i)s", {"i": invoice_id})
    for ln in lines:
        await tx.execute(
            "INSERT INTO invoice_lines (org_id, invoice_id, line_no, description, hsn_sac, quantity_milli, rate_minor, "
            " amount_minor, discount_minor, taxable_minor, gst_rate_bps, cgst_minor, sgst_minor, igst_minor, "
            " account_id, cost_center_id, project_id) "
            "VALUES (app.current_org(), %(inv)s, %(no)s, %(desc)s, %(hsn)s, %(qty)s, %(rate)s, %(amt)s, %(disc)s, "
            " %(taxable)s, %(gr)s, %(cg)s, %(sg)s, %(ig)s, %(acc)s, %(cc)s, %(pr)s)",
            {
                "inv": invoice_id, "no": ln["line_no"], "desc": ln["description"], "hsn": ln["hsn_sac"],
                "qty": ln["quantity_milli"], "rate": ln["rate_minor"], "amt": ln["amount_minor"],
                "disc": ln["discount_minor"], "taxable": ln["taxable_minor"], "gr": ln["gst_rate_bps"],
                "cg": ln["cgst_minor"], "sg": ln["sgst_minor"], "ig": ln["igst_minor"],
                "acc": ln["account_id"], "cc": ln["cost_center_id"], "pr": ln["project_id"],
            },
        )


async def create_invoice(tx: Tx, p: Principal | None, body: InvoiceIn) -> dict[str, Any]:
    entity = await common.resolve_entity(tx, p, body.entity_id)
    customer = await parties.load_party(tx, body.customer_id, kind="customer")
    if customer["status"] != "active":
        raise Conflict("Cannot issue an invoice to an archived customer.", code="customer_inactive")
    comp = await _compute(tx, body, entity=entity, customer=customer)
    row = await tx.fetch_one(
        "INSERT INTO invoices (org_id, entity_id, customer_id, doc_type, original_invoice_id, invoice_date, due_date, "
        " currency, fx_rate_e8, place_of_supply, supply_type, export_kind, lut_id, lut_number, flags, subtotal_minor, "
        " discount_minor, taxable_minor, cgst_minor, sgst_minor, igst_minor, round_off_minor, total_minor, "
        " base_total_minor, tax_detail, reason, notes, created_by) "
        "VALUES (app.current_org(), %(e)s, %(c)s, %(dt)s, %(orig)s, %(id)s, %(dd)s, %(cur)s, %(fx)s, %(pos)s, %(st)s, "
        " %(ek)s, %(lid)s, %(lnum)s, %(flags)s, %(sub)s, %(disc)s, %(taxable)s, %(cg)s, %(sg)s, %(ig)s, %(ro)s, %(tot)s, "
        " %(btot)s, %(td)s, %(reason)s, %(notes)s, %(u)s) RETURNING id",
        {"e": entity["id"], "c": customer["id"], "dt": body.doc_type, "orig": body.original_invoice_id,
         "id": body.invoice_date, "dd": comp["due_date"], "cur": comp["currency"], "fx": comp["fx_rate_e8"],
         "pos": comp["place_of_supply"], "st": comp["supply_type"], "ek": comp["export_kind"],
         "lid": comp["lut_id"], "lnum": comp["lut_number"], "flags": comp["flags"], "sub": comp["subtotal_minor"],
         "disc": comp["discount_minor"], "taxable": comp["taxable_minor"], "cg": comp["cgst_minor"],
         "sg": comp["sgst_minor"], "ig": comp["igst_minor"], "ro": comp["round_off_minor"],
         "tot": comp["total_minor"], "btot": comp["base_total_minor"], "td": J(comp["tax_detail"]),
         "reason": body.reason, "notes": body.notes, "u": p.user_id if p else None})
    assert row is not None
    await _write_lines(tx, row["id"], comp["lines"])
    await tx.audit("commerce.invoice_created", "invoice", row["id"],
                   {"doc_type": body.doc_type, "total_minor": comp["total_minor"], "currency": comp["currency"],
                    "customer_id": str(customer["id"]), "flags": comp["flags"]})
    return await get_invoice(tx, row["id"])


async def void_invoice(tx: Tx, p: Principal, invoice_id: uuid.UUID, reason: str) -> dict[str, Any]:
    inv = await _lock_invoice(tx, invoice_id)
    if inv["status"] not in EDITABLE:
        raise Conflict("Only a draft can be voided. Issue a credit note against a posted invoice.",
                       code="invoice_not_editable")
    await tx.execute("UPDATE invoices SET status = 'void', reason = %(r)s WHERE org_id = app.current_org() AND id = %(i)s",
                     {"r": reason, "i": invoice_id})
    await tx.audit("commerce.invoice_voided", "invoice", invoice_id, {"reason": reason[:300]})
    return await get_invoice(tx, invoice_id)


async def _lock_invoice(tx: Tx, invoice_id: uuid.UUID) -> dict[str, Any]:
    row = await tx.fetch_one("SELECT * FROM invoices WHERE org_id = app.current_org() AND id = %(i)s FOR UPDATE",
                             {"i": invoice_id})
    if row is None:
        raise NotFound("Invoice not found.")
    return row


async def get_invoice(tx: Tx, invoice_id: uuid.UUID) -> dict[str, Any]:
    row = await tx.fetch_one(
        "SELECT i.*, pt.name AS customer_name FROM invoices i "
        "JOIN parties pt ON pt.org_id = i.org_id AND pt.id = i.customer_id "
        "WHERE i.org_id = app.current_org() AND i.id = %(i)s",
        {"i": invoice_id},
    )
    if row is None:
        raise NotFound("Invoice not found.")
    lines = await tx.fetch_all(
        "SELECT il.*, a.code AS account_code, a.name AS account_name FROM invoice_lines il "
        "JOIN accounts a ON a.org_id = il.org_id AND a.id = il.account_id "
        "WHERE il.org_id = app.current_org() AND il.invoice_id = %(i)s ORDER BY il.line_no",
        {"i": invoice_id},
    )
    row["lines"] = lines
    row["outstanding_minor"] = int(row["total_minor"]) - int(row["settled_minor"])
    row["base_outstanding_minor"] = int(row["base_total_minor"]) - int(row["base_settled_minor"])
    row["credit_applications"] = await tx.fetch_all(
        "SELECT id, credit_note_id, invoice_id, amount_minor, base_minor, applied_on FROM credit_applications "
        "WHERE org_id = app.current_org() AND (credit_note_id = %(i)s OR invoice_id = %(i)s) ORDER BY created_at",
        {"i": invoice_id})
    return row


async def list_invoices(
    tx: Tx,
    *,
    customer_id: uuid.UUID | None = None,
    status: str | None = None,
    unpaid: bool | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    p = common.clamp_page(limit, offset)
    clauses = ["i.org_id = app.current_org()"]
    params: dict[str, Any] = {**p}
    if customer_id:
        clauses.append("i.customer_id = %(c)s")
        params["c"] = customer_id
    if status:
        clauses.append("i.status = %(st)s")
        params["st"] = status
    if unpaid:
        clauses.append("i.status = 'posted' AND i.settled_minor < i.total_minor")
    rows = await tx.fetch_all(
        f"SELECT i.*, pt.name AS customer_name, (i.total_minor - i.settled_minor) AS outstanding_minor, "  # noqa: S608
        f"count(*) OVER () AS total FROM invoices i JOIN parties pt ON pt.org_id = i.org_id AND pt.id = i.customer_id "
        f"WHERE {' AND '.join(clauses)} ORDER BY i.invoice_date DESC, i.created_at DESC LIMIT %(limit)s OFFSET %(offset)s",
        params,
    )
    return common.paged(rows)


def _snapshot(inv: dict[str, Any], lines: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "id": str(inv["id"]), "customer_id": str(inv["customer_id"]), "entity_id": str(inv["entity_id"]),
        "doc_type": inv["doc_type"], "invoice_date": inv["invoice_date"].isoformat(), "currency": inv["currency"],
        "fx_rate_e8": inv["fx_rate_e8"], "total_minor": int(inv["total_minor"]),
        "base_total_minor": int(inv["base_total_minor"]), "round_off_minor": int(inv["round_off_minor"]),
        "lines": [[ln["line_no"], ln["taxable_minor"], ln["cgst_minor"], ln["sgst_minor"], ln["igst_minor"],
                   str(ln["account_id"]), str(ln["cost_center_id"] or ""), str(ln["project_id"] or "")] for ln in lines],
    }


async def submit_invoice(tx: Tx, p: Principal, invoice_id: uuid.UUID) -> dict[str, Any]:
    await _lock_invoice(tx, invoice_id)
    inv = await get_invoice(tx, invoice_id)
    if inv["status"] not in EDITABLE:
        raise Conflict("Only draft or rejected invoices can be submitted.", code="invalid_status")
    await tx.execute("UPDATE invoices SET status = 'submitted' WHERE org_id = app.current_org() AND id = %(i)s",
                     {"i": invoice_id})
    centers = {ln["cost_center_id"] for ln in inv["lines"] if ln["cost_center_id"]}
    req = await approvals.submit(tx, p, Submission(
        subject_type="invoice", subject_id=invoice_id,
        title=f"{inv['doc_type'].replace('_', ' ').title()} for {inv['customer_name']}"[:300],
        amount_minor=int(inv["base_total_minor"]), entity_id=inv["entity_id"],
        cost_center_id=next(iter(centers)) if len(centers) == 1 else None,
        payload=_snapshot(inv, inv["lines"]),
        summary={"customer": inv["customer_name"], "currency": inv["currency"], "total_minor": int(inv["total_minor"]),
                 "doc_type": inv["doc_type"], "invoice_date": inv["invoice_date"].isoformat(),
                 "flags": list(inv["flags"] or [])}))
    await tx.execute(
        "UPDATE invoices SET approval_request_id = %(r)s WHERE org_id = app.current_org() AND id = %(i)s",
        {"r": req["id"], "i": invoice_id})
    return await get_invoice(tx, invoice_id)


def _build_invoice_journal(inv: dict[str, Any], number: str) -> JournalIn:
    """AR against revenue and output GST (mirrored for a credit note). The revenue / tax side is split from the
    receivable with ``money.allocate`` so a foreign-currency document balances with no rounding line."""
    is_credit = inv["doc_type"] == "credit_note"
    rate, currency = inv["fx_rate_e8"], inv["currency"]
    jb = JournalBuilder(
        entry_date=inv["invoice_date"],
        narration=f"{inv['doc_type'].replace('_', ' ').title()} {number} — {inv['customer_name']}"[:1000],
        source_type="invoice", source_id=inv["id"], idempotency_key=f"invoice:{inv['id']}", entity_id=inv["entity_id"],
        metadata={"number": number, "doc_type": inv["doc_type"], "customer_id": str(inv["customer_id"])})
    receivable = jb.credit if is_credit else jb.debit
    income = jb.debit if is_credit else jb.credit

    def fx(amount: int) -> dict[str, Any]:
        return {} if rate is None else {"txn_currency": currency, "txn_amount_minor": amount, "fx_rate_e8": rate}

    legs: list[tuple[str, int, dict[str, Any]]] = []
    for ln in inv["lines"]:
        if int(ln["taxable_minor"]) > 0:
            legs.append((str(ln["account_id"]), int(ln["taxable_minor"]),
                         {k: v for k, v in (("cost_center_id", ln["cost_center_id"]), ("project_id", ln["project_id"]),
                                            ("memo", ln["description"][:500])) if v is not None}))
    for comp, account in OUTPUT_GST_ACCOUNTS.items():
        if int(inv[f"{comp}_minor"]) > 0:
            legs.append((account, int(inv[f"{comp}_minor"]), {"memo": f"Output {comp.upper()}"}))
    ro = int(inv["round_off_minor"])
    round_base = common.to_base(abs(ro), rate) * (1 if ro >= 0 else -1)
    base_total = int(inv["base_total_minor"])
    receivable("accounts_receivable", base_total, party_type="customer", party_id=inv["customer_id"],
               memo=number, **fx(int(inv["total_minor"])))
    for (account, amount, dims), base in zip(legs, allocate(base_total - round_base, [a for _, a, _ in legs]), strict=True):
        income(account, base, **dims, **fx(amount))
    if round_base:
        income("rounding_off", round_base, memo="Round-off")
    return jb.build()


async def _posting_flags(tx: Tx, inv: dict[str, Any]) -> tuple[list[str], list[dict[str, Any]]]:
    """Threshold-driven review flags decided when a document is issued. Both thresholds come from statutory rules."""
    flags = list(inv["flags"] or [])
    citations: list[dict[str, Any]] = []
    entity = await tx.fetch_one(
        "SELECT e.state_code, e.gstin, pr.aggregate_turnover_minor, pr.supplies FROM entities e "
        "LEFT JOIN commerce_entity_profiles pr ON pr.org_id = e.org_id AND pr.entity_id = e.id "
        "WHERE e.org_id = app.current_org() AND e.id = %(e)s", {"e": inv["entity_id"]})
    assert entity is not None
    if entity["aggregate_turnover_minor"] is not None:
        limit, rule = await tax.threshold(tx, "gst.einvoice_threshold", on=inv["invoice_date"])
        if entity["aggregate_turnover_minor"] > limit and "einvoice_required" not in flags:
            flags.append("einvoice_required")
            citations.append(rule.citation())
    if entity["gstin"] is None and inv["doc_type"] == "invoice":
        key = "goods" if entity["supplies"] == "goods" else "services"
        limit, rule = await tax.threshold(tx, "gst.registration_threshold", on=inv["invoice_date"], key=key,
                                          state=entity["state_code"])
        fy_start = await common.fiscal_year_start(tx, inv["invoice_date"])
        billed = int(await tx.fetch_val(
            "SELECT coalesce(sum(base_total_minor), 0) FROM invoices WHERE org_id = app.current_org() "
            "AND entity_id = %(e)s AND status = 'posted' AND doc_type = 'invoice' AND invoice_date >= %(s)s",
            {"e": inv["entity_id"], "s": fy_start}) or 0)
        if billed + int(inv["base_total_minor"]) > limit and "gst_registration_review" not in flags:
            flags.append("gst_registration_review")
            citations.append(rule.citation())
    return flags, citations


@approvals.on_approved("invoice")
async def _post_invoice(tx: Tx, request: dict[str, Any], actor: Principal | None) -> None:
    await _lock_invoice(tx, request["subject_id"])
    inv = await get_invoice(tx, request["subject_id"])
    if inv["status"] != "submitted":
        raise Conflict("Invoice is not awaiting approval.", code="invalid_status")
    approvals.assert_unchanged(request, _snapshot(inv, inv["lines"]))
    flags, flag_rules = await _posting_flags(tx, inv)

    settings = await common.get_settings(tx)
    fy_start = await common.fiscal_year_start(tx, inv["invoice_date"])
    seq_no = int(await tx.fetch_val(
        "SELECT app.next_document_number(%(e)s, %(fy)s, %(dt)s)",
        {"e": inv["entity_id"], "fy": fy_start, "dt": inv["doc_type"]}))
    # GST invoice numbers are limited to 16 characters (CGST Rules, rule 46): prefix ≤ 4 + '/26-27/' + digits.
    number = f"{settings[PREFIX_SETTING[inv['doc_type']]]}/{common.fiscal_label(fy_start)}/{seq_no:04d}"

    entry_id = await ledger.post(tx, _build_invoice_journal(inv, number), approval_request_id=request["id"],
                                 allow_soft_closed=bool(actor and actor.can("ledger.periods.manage")))
    detail = dict(inv["tax_detail"] or {})
    if flag_rules:
        detail["flag_rules"] = flag_rules
    await tx.execute(
        "UPDATE invoices SET status = 'posted', number = %(num)s, fiscal_year_start = %(fy)s, seq_no = %(seq)s, "
        " posted_entry_id = %(eid)s, posted_at = now(), flags = %(flags)s, tax_detail = %(td)s "
        "WHERE org_id = app.current_org() AND id = %(id)s",
        {"num": number, "fy": fy_start, "seq": seq_no, "eid": entry_id, "flags": flags, "td": J(detail), "id": inv["id"]})
    await tx.audit("commerce.invoice_posted", "invoice", inv["id"],
                   {"number": number, "entry_id": str(entry_id), "doc_type": inv["doc_type"],
                    "total_minor": int(inv["total_minor"]), "currency": inv["currency"], "flags": flags})
    for flag in flags:
        if flag in ("lut_missing", "gst_registration_review"):
            await common.notify(
                tx, permission="commerce.invoices.manage", kind=f"commerce.invoice_{flag}", severity="warning",
                title=f"{number}: GST review needed",
                body=("This export was issued without a Letter of Undertaking on file; IGST liability needs review."
                      if flag == "lut_missing" else
                      "Billing this year has crossed the GST registration threshold on file. Confirm with your CA."),
                link=f"/receivables/{inv['id']}")
    event = {"invoice": "invoice.posted", "credit_note": "credit_note.posted", "debit_note": "debit_note.posted"}
    await tx.emit(event[inv["doc_type"]], {"invoice_id": str(inv["id"]), "number": number,
                                           "customer_id": str(inv["customer_id"])})
    if inv["doc_type"] == "credit_note":
        original = await _lock_invoice(tx, inv["original_invoice_id"])
        open_amount = int(original["total_minor"]) - int(original["settled_minor"])
        if open_amount > 0:
            await _apply(tx, actor.user_id if actor else None, inv["id"], original["id"],
                         min(open_amount, int(inv["total_minor"])), inv["invoice_date"])


@approvals.on_rejected("invoice")
async def _reject_invoice(tx: Tx, request: dict[str, Any], actor: Principal | None) -> None:
    await tx.execute(
        "UPDATE invoices SET status = 'rejected' WHERE org_id = app.current_org() AND id = %(i)s AND status = 'submitted'",
        {"i": request["subject_id"]})


# ---------------------------------------------------------------------------------------
# Credit applications
# ---------------------------------------------------------------------------------------
class ApplyCreditIn(StrictModel):
    invoice_id: uuid.UUID
    amount_minor: common.PositivePaise
    applied_on: date | None = None


async def _apply(tx: Tx, user_id: uuid.UUID | None, credit_note_id: uuid.UUID, invoice_id: uuid.UUID, amount: int,
                 applied_on: date) -> None:
    first, second = sorted([credit_note_id, invoice_id], key=str)
    locked = {first: await _lock_invoice(tx, first), second: await _lock_invoice(tx, second)}
    note, target = locked[credit_note_id], locked[invoice_id]
    if note["doc_type"] != "credit_note" or note["status"] != "posted":
        raise Conflict("Only a posted credit note can be applied.", code="not_a_credit_note")
    if target["doc_type"] == "credit_note" or target["status"] != "posted" or target["customer_id"] != note["customer_id"]:
        raise Invalid("A credit note is applied to a posted invoice or debit note of the same customer.",
                      code="document_not_open")
    if target["currency"] != note["currency"]:
        raise Invalid("The credit note and the invoice are in different currencies.", code="currency_mismatch")
    if applied_on < max(note["invoice_date"], target["invoice_date"]):
        raise Invalid("A credit cannot be applied before both documents exist.", code="applied_too_early")
    held = int(await tx.fetch_val(
        "SELECT coalesce(sum(settled_minor), 0) FROM payment_allocations WHERE org_id = app.current_org() "
        "AND invoice_id = %(i)s AND status = 'pending'", {"i": invoice_id}) or 0)
    note_open = int(note["total_minor"]) - int(note["settled_minor"])
    target_open = int(target["total_minor"]) - int(target["settled_minor"]) - held
    if amount > note_open or amount > target_open:
        raise Conflict("That is more than is open on the credit note or the invoice.", code="over_settled",
                       details={"credit_open_minor": note_open, "invoice_open_minor": target_open})
    note_base_open = int(note["base_total_minor"]) - int(note["base_settled_minor"])
    target_base_open = int(target["base_total_minor"]) - int(target["base_settled_minor"])
    base = min(note_base_open, common.relieve_base(amount, int(target["total_minor"]) - int(target["settled_minor"]),
                                                   target_base_open, target["fx_rate_e8"]))
    await tx.execute(
        "UPDATE invoices SET settled_minor = settled_minor + %(a)s, base_settled_minor = base_settled_minor + %(b)s "
        "WHERE org_id = app.current_org() AND id = ANY (%(ids)s)", {"a": amount, "b": base, "ids": [credit_note_id, invoice_id]})
    await tx.execute(
        "INSERT INTO credit_applications (org_id, credit_note_id, invoice_id, amount_minor, base_minor, applied_on, applied_by) "
        "VALUES (app.current_org(), %(c)s, %(i)s, %(a)s, %(b)s, %(on)s, %(u)s)",
        {"c": credit_note_id, "i": invoice_id, "a": amount, "b": base, "on": applied_on, "u": user_id})
    await tx.audit("commerce.credit_applied", "invoice", invoice_id,
                   {"credit_note_id": str(credit_note_id), "amount_minor": amount, "applied_on": applied_on.isoformat()})


async def apply_credit(tx: Tx, p: Principal, credit_note_id: uuid.UUID, body: ApplyCreditIn) -> dict[str, Any]:
    await _apply(tx, p.user_id, credit_note_id, body.invoice_id, body.amount_minor,
                 body.applied_on or common.today())
    return await get_invoice(tx, credit_note_id)


# ---------------------------------------------------------------------------------------
# Collection reminders (drafts only)
# ---------------------------------------------------------------------------------------
REMINDER_LEVELS = ((1, 1), (2, 16), (3, 46))  # (level, first day overdue) — tone escalates; a house style, not a rule

_TEMPLATES = {
    1: ("Friendly reminder: invoice {number} is due",
        "Dear {customer},\n\nThis is a gentle reminder that invoice {number} dated {date} for {total} fell due on "
        "{due}. The amount outstanding is {open}.\n\nIf you have already paid, please ignore this note and share "
        "the payment reference so we can update our records.\n\nThank you,\n{entity}"),
    2: ("Overdue: invoice {number} ({days} days)",
        "Dear {customer},\n\nInvoice {number} dated {date} is now {days} days past its due date of {due}. The amount "
        "outstanding is {open}.\n\nPlease arrange payment this week, or let us know if there is a query on the "
        "invoice or tax deducted at source that we should reconcile.\n\nRegards,\n{entity}"),
    3: ("Final reminder: invoice {number} is {days} days overdue",
        "Dear {customer},\n\nDespite earlier reminders, invoice {number} dated {date} remains unpaid {days} days after "
        "its due date of {due}. The amount outstanding is {open}.\n\nPlease settle it or contact us within seven days "
        "so that we can agree a way forward.\n\nRegards,\n{entity}"),
}


async def draft_reminders(tx: Tx, *, as_of: date | None = None) -> dict[str, Any]:
    """Create reminder drafts for overdue invoices (one per invoice per escalation level). Idempotent."""
    today = as_of or common.today()
    rows = await tx.fetch_all(
        "SELECT i.id, i.number, i.customer_id, i.invoice_date, i.due_date, i.currency, i.total_minor, "
        "       i.total_minor - i.settled_minor AS open_minor, pt.name AS customer_name, pt.email, e.name AS entity_name "
        "FROM invoices i JOIN parties pt ON pt.org_id = i.org_id AND pt.id = i.customer_id "
        "JOIN entities e ON e.org_id = i.org_id AND e.id = i.entity_id "
        "WHERE i.org_id = app.current_org() AND i.status = 'posted' AND i.doc_type IN ('invoice', 'debit_note') "
        "AND i.settled_minor < i.total_minor AND i.due_date < %(d)s ORDER BY i.due_date", {"d": today})
    created: list[uuid.UUID] = []
    for row in rows:
        days = (today - row["due_date"]).days
        level = max(lv for lv, start in REMINDER_LEVELS if days >= start)

        def money(minor: int, currency: str = row["currency"]) -> str:
            return format_inr(minor) if currency == "INR" else f"{currency} {from_minor(minor):,}"

        subject, text = _TEMPLATES[level]
        fields = {"number": row["number"], "customer": row["customer_name"], "date": row["invoice_date"].isoformat(),
                  "due": row["due_date"].isoformat(), "total": money(row["total_minor"]),
                  "open": money(row["open_minor"]), "days": days, "entity": row["entity_name"]}
        new = await tx.fetch_one(
            "INSERT INTO ar_reminders (org_id, invoice_id, customer_id, level, days_overdue, outstanding_minor, "
            " to_email, subject, body) VALUES (app.current_org(), %(i)s, %(c)s, %(l)s, %(d)s, %(o)s, %(e)s, %(s)s, %(b)s) "
            "ON CONFLICT (org_id, invoice_id, level) DO NOTHING RETURNING id",
            {"i": row["id"], "c": row["customer_id"], "l": level, "d": days, "o": row["open_minor"],
             "e": row["email"], "s": subject.format(**fields)[:300], "b": text.format(**fields)[:5000]})
        if new:
            created.append(new["id"])
            await tx.audit("commerce.ar_reminder_drafted", "ar_reminder", new["id"],
                           {"invoice_id": str(row["id"]), "level": level, "days_overdue": days})
    if created:
        await common.notify(tx, permission="commerce.invoices.manage", kind="commerce.ar_reminders_drafted",
                            title=f"{len(created)} payment reminder draft(s) are ready for review",
                            body="Nothing is sent until you approve each one.", link="/receivables?tab=reminders")
        await tx.emit("ar.reminders_drafted", {"reminder_ids": [str(i) for i in created[:50]]})
    return {"created": len(created), "reminder_ids": created}


async def list_reminders(tx: Tx, *, status: str | None, limit: int, offset: int) -> dict[str, Any]:
    rows = await tx.fetch_all(
        "SELECT r.*, i.number AS invoice_number, pt.name AS customer_name, count(*) OVER () AS total "
        "FROM ar_reminders r JOIN invoices i ON i.org_id = r.org_id AND i.id = r.invoice_id "
        "JOIN parties pt ON pt.org_id = r.org_id AND pt.id = r.customer_id "
        "WHERE r.org_id = app.current_org() AND (%(s)s::text IS NULL OR r.status = %(s)s) "
        "ORDER BY r.created_at DESC LIMIT %(limit)s OFFSET %(offset)s", {"s": status, **common.clamp_page(limit, offset)})
    return common.paged(rows)


async def decide_reminder(tx: Tx, p: Principal, reminder_id: uuid.UUID, *, approve: bool) -> dict[str, Any]:
    row = await tx.fetch_one(
        "UPDATE ar_reminders SET status = %(s)s, decided_by = %(u)s, decided_at = now() "
        "WHERE org_id = app.current_org() AND id = %(i)s AND status = 'draft' RETURNING *",
        {"s": "approved" if approve else "dismissed", "u": p.user_id, "i": reminder_id})
    if row is None:
        if await tx.fetch_val("SELECT 1 FROM ar_reminders WHERE org_id = app.current_org() AND id = %(i)s", {"i": reminder_id}):
            raise Conflict("This reminder has already been decided.", code="reminder_decided")
        raise NotFound("Reminder not found.")
    await tx.audit(f"commerce.ar_reminder_{row['status']}", "ar_reminder", reminder_id,
                   {"invoice_id": str(row["invoice_id"]), "level": row["level"]})
    if approve:
        # The mail module owns delivery; this module's job ends with a human-approved draft.
        await tx.emit("ar.reminder_approved", {"reminder_id": str(reminder_id), "invoice_id": str(row["invoice_id"])})
    return row
