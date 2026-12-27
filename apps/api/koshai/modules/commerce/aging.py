"""Receivables and payables aging, party statements and DSO / DPO inputs.

Aging is computed "as of" any date from the documents and their dated settlements, in INR at
each document's carrying amount, and is then compared with the control account in the ledger
(``reports.account_balance``). ``ties_to_ledger.ok`` is false when someone has posted to the
control account outside the sub-ledger (for example a manual journal to Accounts Receivable).
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from koshai.core.db import Tx
from koshai.core.errors import Invalid
from koshai.modules.commerce import common, parties
from koshai.modules.ledger import reports

BUCKETS = ("current", "1_30", "31_60", "61_90", "90_plus")
_SIDES = {
    "ar": {"control": "accounts_receivable", "advances": "customer_advances", "kind": "customer"},
    "ap": {"control": "accounts_payable", "advances": "vendor_advances", "kind": "vendor"},
}


def bucket_for(days_overdue: int) -> str:
    if days_overdue <= 0:
        return "current"
    if days_overdue <= 30:
        return "1_30"
    if days_overdue <= 60:
        return "31_60"
    return "61_90" if days_overdue <= 90 else "90_plus"


_AR_SQL = """
SELECT i.id, i.number, i.doc_type, i.customer_id AS party_id, pt.name AS party_name, i.invoice_date AS doc_date,
       i.due_date, i.currency,
       i.base_total_minor
         - coalesce((SELECT sum(a.base_relieved_minor) FROM payment_allocations a
                      WHERE a.org_id = i.org_id AND a.invoice_id = i.id AND a.status = 'posted' AND a.applied_on <= %(d)s), 0)
         - coalesce((SELECT sum(c.base_minor) FROM credit_applications c
                      WHERE c.org_id = i.org_id AND (c.invoice_id = i.id OR c.credit_note_id = i.id)
                        AND c.applied_on <= %(d)s), 0) AS open_minor
  FROM invoices i JOIN parties pt ON pt.org_id = i.org_id AND pt.id = i.customer_id
 WHERE i.org_id = app.current_org() AND i.status = 'posted' AND i.invoice_date <= %(d)s
   AND (%(e)s::uuid IS NULL OR i.entity_id = %(e)s)
 ORDER BY i.due_date, i.number
"""

_AP_SQL = """
SELECT b.id, b.invoice_number AS number, 'bill' AS doc_type, b.vendor_id AS party_id, pt.name AS party_name,
       b.bill_date AS doc_date, b.due_date, b.currency,
       b.base_total_minor
         - coalesce((SELECT sum(a.base_relieved_minor) FROM payment_allocations a
                      WHERE a.org_id = b.org_id AND a.bill_id = b.id AND a.status = 'posted' AND a.applied_on <= %(d)s), 0)
         AS open_minor
  FROM bills b JOIN parties pt ON pt.org_id = b.org_id AND pt.id = b.vendor_id
 WHERE b.org_id = app.current_org() AND b.bill_date <= %(d)s
   AND (b.status = 'posted' OR (b.status = 'reversed' AND b.reversed_on > %(d)s))
   AND (%(e)s::uuid IS NULL OR b.entity_id = %(e)s)
 ORDER BY b.due_date, b.invoice_number
"""


async def aging(tx: Tx, side: str, *, as_of: date | None = None, entity_id: uuid.UUID | None = None) -> dict[str, Any]:
    if side not in _SIDES:
        raise Invalid("Aging is available for 'ar' and 'ap'.")
    on = as_of or common.today()
    rows = await tx.fetch_all(_AR_SQL if side == "ar" else _AP_SQL, {"d": on, "e": entity_id})
    buckets = dict.fromkeys(BUCKETS, 0)
    by_party: dict[uuid.UUID, dict[str, Any]] = {}
    items: list[dict[str, Any]] = []
    total = 0
    for row in rows:
        amount = int(row["open_minor"])
        if amount == 0:
            continue
        if row["doc_type"] == "credit_note":
            amount = -amount  # an unapplied credit reduces what the customer owes
        days = max(0, (on - row["due_date"]).days)
        bucket = "current" if amount < 0 else bucket_for(days)
        buckets[bucket] += amount
        total += amount
        party = by_party.setdefault(row["party_id"], {"party_id": row["party_id"], "party_name": row["party_name"],
                                                      "total_minor": 0, **dict.fromkeys(BUCKETS, 0)})
        party[bucket] += amount
        party["total_minor"] += amount
        items.append({"id": row["id"], "number": row["number"], "doc_type": row["doc_type"],
                      "party_id": row["party_id"], "party_name": row["party_name"],
                      ("customer_id" if side == "ar" else "vendor_id"): row["party_id"],
                      ("customer_name" if side == "ar" else "vendor_name"): row["party_name"],
                      ("invoice_date" if side == "ar" else "bill_date"): row["doc_date"], "due_date": row["due_date"],
                      "currency": row["currency"], "outstanding_minor": amount, "days_overdue": days, "bucket": bucket})
    spec = _SIDES[side]
    ledger_balance = await reports.account_balance(tx, spec["control"], as_of=on, entity_id=entity_id)
    advances = await reports.account_balance(tx, spec["advances"], as_of=on, entity_id=entity_id)
    return {
        "side": side, "as_of": on, "buckets": buckets, "total_minor": total,
        "by_party": sorted(by_party.values(), key=lambda r: (-r["total_minor"], r["party_name"])), "items": items,
        "unapplied_advances_minor": advances,
        "ties_to_ledger": {"control_account": spec["control"], "subledger_minor": total, "ledger_minor": ledger_balance,
                           "difference_minor": total - ledger_balance, "ok": total == ledger_balance},
    }


async def statement(tx: Tx, party_id: uuid.UUID, *, date_from: date, date_to: date) -> dict[str, Any]:
    """Everything the ledger holds against one party (control account and advances), with a running balance.

    Positive balance = the customer owes us / we owe the vendor.
    """
    if date_from > date_to:
        raise Invalid("The start date is after the end date.")
    party = await parties.load_party(tx, party_id)
    spec = _SIDES["ar" if party["kind"] == "customer" else "ap"]
    sign = 1 if party["kind"] == "customer" else -1
    base = ("FROM ledger_lines l JOIN accounts a ON a.org_id = l.org_id AND a.id = l.account_id "
            "JOIN journal_entries e ON e.org_id = l.org_id AND e.id = l.entry_id "
            "WHERE l.org_id = app.current_org() AND l.party_id = %(p)s AND a.system_key = ANY (%(k)s) ")
    params = {"p": party_id, "k": [spec["control"], spec["advances"]], "f": date_from, "t": date_to}
    opening = int(await tx.fetch_val(
        "SELECT coalesce(sum(l.debit_minor - l.credit_minor), 0) " + base + "AND l.entry_date < %(f)s", params) or 0) * sign
    rows = await tx.fetch_all(
        "SELECT l.entry_id, e.seq, l.entry_date, e.narration, e.source_type, e.source_id, a.system_key AS account, "
        "       l.debit_minor, l.credit_minor, l.memo, l.txn_currency, l.txn_amount_minor " + base +
        "AND l.entry_date BETWEEN %(f)s AND %(t)s ORDER BY l.entry_date, e.seq, l.line_no LIMIT 5000", params)
    running = opening
    for row in rows:
        running += (row["debit_minor"] - row["credit_minor"]) * sign
        row["balance_minor"] = running
    return {"party": {"id": party["id"], "name": party["name"], "kind": party["kind"], "gstin": party["gstin"]},
            "date_from": date_from, "date_to": date_to, "opening_balance_minor": opening,
            "closing_balance_minor": running, "rows": rows}


async def working_capital_days(tx: Tx, *, as_of: date | None = None, days: int = 90) -> dict[str, Any]:
    """Inputs for DSO and DPO over a trailing window, and the ratios themselves (as decimal strings)."""
    on = as_of or common.today()
    days = max(1, min(days, 366))
    start = on - timedelta(days=days - 1)
    receivables = await reports.account_balance(tx, "accounts_receivable", as_of=on)
    payables = await reports.account_balance(tx, "accounts_payable", as_of=on)
    sales = int(await tx.fetch_val(
        "SELECT coalesce(sum(CASE WHEN doc_type = 'credit_note' THEN -base_total_minor ELSE base_total_minor END), 0) "
        "FROM invoices WHERE org_id = app.current_org() AND status = 'posted' AND invoice_date BETWEEN %(s)s AND %(e)s",
        {"s": start, "e": on}) or 0)
    purchases = int(await tx.fetch_val(
        "SELECT coalesce(sum(base_total_minor), 0) FROM bills WHERE org_id = app.current_org() "
        "AND (status = 'posted' OR (status = 'reversed' AND reversed_on > %(e)s)) AND bill_date BETWEEN %(s)s AND %(e)s",
        {"s": start, "e": on}) or 0)

    old = on - timedelta(days=30)
    old_sales = await tx.fetch_val("SELECT EXISTS (SELECT 1 FROM invoices WHERE org_id = app.current_org() AND status = 'posted' AND invoice_date <= %s)", (old,))
    old_bills = await tx.fetch_val("SELECT EXISTS (SELECT 1 FROM bills WHERE org_id = app.current_org() AND status = 'posted' AND bill_date <= %s)", (old,))

    def ratio(balance: int, flow: int, known: bool) -> str | None:
        """Nothing until there is a month to go by: one invoice made today would read as "90 days to get paid"."""
        return None if flow <= 0 or not known else str((Decimal(balance) * days / Decimal(flow)).quantize(Decimal("0.1")))

    return {"as_of": on, "window_days": days, "window_start": start,
            "receivables_minor": receivables, "credit_sales_minor": sales, "dso_days": ratio(receivables, sales, bool(old_sales)),
            "payables_minor": payables, "credit_purchases_minor": purchases, "dpo_days": ratio(payables, purchases, bool(old_bills))}
