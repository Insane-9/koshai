"""Pre-audit red-flag scan: plain SQL over the ledger, no model involved.

Checks (each item carries the evidence rows and, where one is on file, a corpus citation):

* ``suspense_balance``       — a suspense account that does not net to zero;
* ``negative_cash``          — a cash or bank account whose running balance went below zero;
* ``personal_expense``       — expense lines whose narration looks personal (keyword list; flagged
                               for review, never auto-reclassified);
* ``founder_loan_movement``  — movements on loans from directors / founders;
* ``large_cash_expense``     — cash-in-hand payments for expenses above the per-day limit in the
                               ``copilot.cash_expense_limit`` statutory rule.

Data from other modules (open audit findings, unverified vendors, quarantined BEC mail) is
added when those tables exist.
"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any

from koshai.core import statutory
from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.money import format_inr
from koshai.modules.copilot import corpus
from koshai.modules.copilot.common import ADVISORY_NOTICE, table_exists
from koshai.modules.ledger import reports

EVIDENCE_ROWS = 10

# Words that suggest a personal rather than business purpose. A hit is a prompt to review, nothing more.
PERSONAL_KEYWORDS: tuple[str, ...] = (
    "netflix", "spotify", "hotstar", "prime video", "grocery", "groceries", "bigbasket", "blinkit", "zepto",
    "salon", "spa", "parlour", "jewellery", "jewelry", "gold", "tanishq", "gym", "school fee", "school fees",
    "tuition", "personal", "family", "vacation", "holiday", "honeymoon", "wedding", "birthday", "anniversary",
    "movie", "cinema", "pvr", "liquor", "wine", "beer", "bar tab", "clothing", "apparel", "myntra", "shopping",
    "home loan", "emi", "rent for home", "house rent", "maid", "household", "kids", "wife", "husband",
    "toys", "pet", "vet",
)


def _keyword_regex() -> str:
    escaped = [k.replace(" ", r"\s+") for k in PERSONAL_KEYWORDS]
    return r"\m(" + "|".join(escaped) + r")\M"


async def _cite(tx: Tx, topic: str, on: date, state: str | None) -> dict[str, Any] | None:
    return await corpus.cite_topic(tx, topic, on=on, state=state)


async def _suspense(tx: Tx, on: date, entity_id: uuid.UUID | None) -> list[dict[str, Any]]:
    rows = await tx.fetch_all(
        "SELECT a.id, a.code, a.name, sum(l.debit_minor - l.credit_minor)::bigint AS balance_minor, count(*) AS lines "
        "FROM accounts a JOIN ledger_lines l ON l.org_id = a.org_id AND l.account_id = a.id AND l.entry_date <= %(d)s "
        " AND (%(e)s::uuid IS NULL OR l.entity_id = %(e)s) "
        "WHERE a.org_id = app.current_org() AND a.subtype = 'suspense' "
        "GROUP BY a.id, a.code, a.name HAVING sum(l.debit_minor - l.credit_minor) <> 0 ORDER BY a.code",
        {"d": on, "e": entity_id})
    out = []
    for r in rows:
        evidence = await tx.fetch_all(
            "SELECT l.entry_id, l.entry_date, e.narration, l.debit_minor, l.credit_minor FROM ledger_lines l "
            "JOIN journal_entries e ON e.org_id = l.org_id AND e.id = l.entry_id "
            "WHERE l.org_id = app.current_org() AND l.account_id = %(a)s AND l.entry_date <= %(d)s "
            "AND (%(e)s::uuid IS NULL OR l.entity_id = %(e)s) ORDER BY l.entry_date DESC, e.seq DESC LIMIT %(n)s",
            {"a": r["id"], "d": on, "e": entity_id, "n": EVIDENCE_ROWS})
        bal = int(r["balance_minor"])
        out.append({
            "severity": "high", "code": "suspense_balance", "topic": "books_and_audit",
            "title": f"{r['name']} has an unexplained balance of {format_inr(abs(bal))}",
            "detail": f"{r['lines']} line(s) are parked in suspense. Reclassify each to its proper account before "
                      "the books are closed or handed to your CA.",
            "amount_minor": bal, "account": {"id": r["id"], "code": r["code"], "name": r["name"]},
            "evidence": evidence})
    return out


async def _negative_cash(tx: Tx, period_from: date, on: date, entity_id: uuid.UUID | None) -> list[dict[str, Any]]:
    rows = await tx.fetch_all(
        "WITH daily AS ("
        " SELECT l.account_id, l.entry_date, sum(l.debit_minor - l.credit_minor) AS net FROM ledger_lines l "
        " JOIN accounts a ON a.org_id = l.org_id AND a.id = l.account_id "
        " WHERE l.org_id = app.current_org() AND a.is_cash AND l.entry_date <= %(d)s "
        " AND (%(e)s::uuid IS NULL OR l.entity_id = %(e)s) GROUP BY l.account_id, l.entry_date), "
        "running AS (SELECT account_id, entry_date, sum(net) OVER (PARTITION BY account_id ORDER BY entry_date) AS bal FROM daily) "
        "SELECT r.account_id, a.code, a.name, min(r.bal)::bigint AS lowest_minor, "
        "       (array_agg(r.entry_date ORDER BY r.bal, r.entry_date))[1] AS lowest_on, "
        "       (array_agg(r.bal ORDER BY r.entry_date DESC))[1]::bigint AS closing_minor, "
        "       count(*) FILTER (WHERE r.bal < 0) AS negative_days "
        "FROM running r JOIN accounts a ON a.org_id = app.current_org() AND a.id = r.account_id "
        "WHERE r.entry_date >= %(f)s GROUP BY r.account_id, a.code, a.name HAVING min(r.bal) < 0 ORDER BY a.code",
        {"d": on, "f": period_from, "e": entity_id})
    out = []
    for r in rows:
        lowest = int(r["lowest_minor"])
        out.append({
            "severity": "high", "code": "negative_cash", "topic": None,
            "title": f"{r['name']} went negative (lowest {format_inr(lowest)} on {r['lowest_on']:%d %b %Y})",
            "detail": "A cash or bank balance cannot be below zero. Usually a receipt is missing, a payment was booked "
                      "twice, or an overdraft is not recorded as a borrowing.",
            "amount_minor": lowest, "account": {"id": r["account_id"], "code": r["code"], "name": r["name"]},
            "closing_minor": int(r["closing_minor"]), "negative_days": int(r["negative_days"]), "evidence": []})
    return out


async def _personal(tx: Tx, period_from: date, on: date, entity_id: uuid.UUID | None) -> list[dict[str, Any]]:
    rows = await tx.fetch_all(
        "SELECT l.entry_id, l.entry_date, e.narration, l.memo, a.code, a.name AS account_name, "
        "       (l.debit_minor - l.credit_minor)::bigint AS amount_minor, count(*) OVER () AS total, "
        "       sum(l.debit_minor - l.credit_minor) OVER ()::bigint AS total_minor "
        "FROM ledger_lines l JOIN accounts a ON a.org_id = l.org_id AND a.id = l.account_id "
        "JOIN journal_entries e ON e.org_id = l.org_id AND e.id = l.entry_id "
        "WHERE l.org_id = app.current_org() AND a.type = 'expense' AND l.debit_minor > 0 "
        "AND l.entry_date BETWEEN %(f)s AND %(d)s AND (%(e)s::uuid IS NULL OR l.entity_id = %(e)s) "
        "AND (coalesce(e.narration, '') || ' ' || coalesce(l.memo, '')) ~* %(rx)s "
        "ORDER BY l.debit_minor DESC, l.entry_date DESC LIMIT %(n)s",
        {"f": period_from, "d": on, "e": entity_id, "rx": _keyword_regex(), "n": EVIDENCE_ROWS})
    if not rows:
        return []
    total, total_minor = int(rows[0]["total"]), int(rows[0]["total_minor"])
    for r in rows:
        r.pop("total", None)
        r.pop("total_minor", None)
    return [{
        "severity": "medium", "code": "personal_expense", "topic": "business_expenditure", "review_only": True,
        "title": f"{total} expense line(s) look personal ({format_inr(total_minor)})",
        "detail": "The narration suggests a personal purpose. If so, reclassify to owner drawings or a recoverable "
                  "advance; personal spending is not a deductible business expense. This is a keyword match — "
                  "review each line, nothing has been changed.",
        "amount_minor": total_minor, "count": total, "evidence": rows}]


async def _founder_loans(tx: Tx, period_from: date, on: date, entity_id: uuid.UUID | None) -> list[dict[str, Any]]:
    rows = await tx.fetch_all(
        "SELECT a.id, a.code, a.name, "
        "       coalesce(sum(l.credit_minor) FILTER (WHERE l.entry_date >= %(f)s), 0)::bigint AS received_minor, "
        "       coalesce(sum(l.debit_minor) FILTER (WHERE l.entry_date >= %(f)s), 0)::bigint AS repaid_minor, "
        "       count(*) FILTER (WHERE l.entry_date >= %(f)s) AS movements, "
        "       coalesce(sum(l.credit_minor - l.debit_minor), 0)::bigint AS balance_minor "
        "FROM accounts a JOIN ledger_lines l ON l.org_id = a.org_id AND l.account_id = a.id AND l.entry_date <= %(d)s "
        " AND (%(e)s::uuid IS NULL OR l.entity_id = %(e)s) "
        "WHERE a.org_id = app.current_org() AND a.subtype = 'director_loan' GROUP BY a.id, a.code, a.name "
        "HAVING count(*) FILTER (WHERE l.entry_date >= %(f)s) > 0 ORDER BY a.code",
        {"f": period_from, "d": on, "e": entity_id})
    out = []
    for r in rows:
        bal = int(r["balance_minor"])
        evidence = await tx.fetch_all(
            "SELECT l.entry_id, l.entry_date, e.narration, l.debit_minor, l.credit_minor FROM ledger_lines l "
            "JOIN journal_entries e ON e.org_id = l.org_id AND e.id = l.entry_id "
            "WHERE l.org_id = app.current_org() AND l.account_id = %(a)s AND l.entry_date BETWEEN %(f)s AND %(d)s "
            "AND (%(e)s::uuid IS NULL OR l.entity_id = %(e)s) ORDER BY l.entry_date DESC, e.seq DESC LIMIT %(n)s",
            {"a": r["id"], "f": period_from, "d": on, "e": entity_id, "n": EVIDENCE_ROWS})
        owes_company = bal < 0
        out.append({
            "severity": "high" if owes_company else "medium", "code": "founder_loan_movement", "topic": "director_loans",
            "title": (f"{r['name']}: the director/founder owes the company {format_inr(-bal)}" if owes_company else
                      f"{r['name']}: {r['movements']} movement(s) this year, balance {format_inr(bal)}"),
            "detail": ("Money lent to a director is restricted for companies and needs specific approvals; get it "
                       "reviewed." if owes_company else
                       "Loans from directors and founders need board approval, a declaration that the money is the "
                       "lender's own, and annual disclosure. Keep the paperwork with each receipt and repayment."),
            "amount_minor": bal, "received_minor": int(r["received_minor"]), "repaid_minor": int(r["repaid_minor"]),
            "account": {"id": r["id"], "code": r["code"], "name": r["name"]}, "evidence": evidence})
    return out


async def _large_cash(tx: Tx, period_from: date, on: date, entity_id: uuid.UUID | None,
                      notices: list[dict[str, Any]]) -> list[dict[str, Any]]:
    limits: dict[date, int] = {}
    for probe in (period_from, on):
        rule = await statutory.find(tx, "copilot.cash_expense_limit", on=probe)
        if rule is None:
            notices.append({"code": "rule_missing", "detail": "No cash-expense limit rule is on file for "
                            f"{probe.isoformat()}; large cash payments were not checked for that date."})
            return []
        limits[probe] = rule.int("per_day_minor")
    floor = min(limits.values())
    rows = await tx.fetch_all(
        "SELECT l.entry_date, coalesce(l.party_id::text, e.id::text) AS payee, min(e.narration) AS narration, "
        "       sum(l.credit_minor)::bigint AS amount_minor, array_agg(DISTINCT e.id) AS entry_ids "
        "FROM ledger_lines l JOIN accounts a ON a.org_id = l.org_id AND a.id = l.account_id "
        "JOIN journal_entries e ON e.org_id = l.org_id AND e.id = l.entry_id "
        "WHERE l.org_id = app.current_org() AND a.subtype = 'cash' AND l.credit_minor > 0 "
        "AND l.entry_date BETWEEN %(f)s AND %(d)s AND (%(e)s::uuid IS NULL OR l.entity_id = %(e)s) "
        "AND EXISTS (SELECT 1 FROM ledger_lines x JOIN accounts xa ON xa.org_id = x.org_id AND xa.id = x.account_id "
        "            WHERE x.org_id = l.org_id AND x.entry_id = l.entry_id AND xa.type = 'expense' AND x.debit_minor > 0) "
        "GROUP BY l.entry_date, coalesce(l.party_id::text, e.id::text) HAVING sum(l.credit_minor) > %(floor)s "
        "ORDER BY sum(l.credit_minor) DESC LIMIT 200",
        {"f": period_from, "d": on, "e": entity_id, "floor": floor})
    hits: list[dict[str, Any]] = []
    rule_cache: dict[date, Any] = {}
    for r in rows:
        day = r["entry_date"]
        if day not in rule_cache:
            rule_cache[day] = await statutory.find(tx, "copilot.cash_expense_limit", on=day)
        rule = rule_cache[day]
        if rule is None:
            continue
        limit = rule.int("per_day_minor")
        if int(r["amount_minor"]) > limit:
            hits.append({"entry_date": day, "narration": r["narration"], "amount_minor": int(r["amount_minor"]),
                         "limit_minor": limit, "entry_ids": r["entry_ids"], "rule": rule.citation()})
    if not hits:
        return []
    total = sum(h["amount_minor"] for h in hits)
    return [{
        "severity": "high", "code": "large_cash_expense", "topic": "cash_payments",
        "title": f"{len(hits)} cash payment(s) above the per-day limit ({format_inr(total)})",
        "detail": "Expenses paid in cash above the per-day, per-payee limit are generally disallowed for income tax "
                  "unless an exception applies. Pay by bank, card or UPI instead, and check the exceptions with your CA.",
        "amount_minor": total, "count": len(hits), "evidence": hits[:EVIDENCE_ROWS]}]


async def _other_modules(tx: Tx) -> list[dict[str, Any]]:
    flags: list[dict[str, Any]] = []
    if await table_exists(tx, "audit_findings"):
        for f in await tx.fetch_all(
                "SELECT id, detector, severity, title FROM audit_findings WHERE org_id = app.current_org() "
                "AND status = 'open' ORDER BY last_seen_at DESC LIMIT 10"):
            flags.append({"severity": f["severity"], "code": f"audit:{f['detector']}", "title": f["title"],
                          "detail": "Detected by continuous audit.", "finding_id": f["id"], "topic": None})
    if await table_exists(tx, "parties"):
        n = int(await tx.fetch_val(
            "SELECT count(*) FROM parties WHERE org_id = app.current_org() AND kind = 'vendor' "
            "AND verification_status = 'unverified'") or 0)
        if n:
            flags.append({"severity": "low", "code": "unverified_vendors", "title": f"{n} unverified vendor(s)",
                          "detail": "Verify GSTIN/PAN and bank details before paying them.", "topic": None})
    if await table_exists(tx, "mail_messages"):
        n = int(await tx.fetch_val(
            "SELECT count(*) FROM mail_messages WHERE org_id = app.current_org() AND bec_flagged "
            "AND status = 'quarantined_bec'") or 0)
        if n:
            flags.append({"severity": "high", "code": "bec_quarantined", "title": f"{n} suspected BEC email(s) quarantined",
                          "detail": "Review quarantined emails and verify any vendor bank change out-of-band.", "topic": None})
    return flags


_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3}


async def red_flags(c: Container, tx: Tx, *, as_of: date, entity_id: uuid.UUID | None,
                    state: str | None = None) -> dict[str, Any]:
    await corpus.ensure_loaded(c)
    period_from = await reports.fiscal_year_start(tx, as_of)
    notices: list[dict[str, Any]] = []
    items: list[dict[str, Any]] = []
    items += await _suspense(tx, as_of, entity_id)
    items += await _negative_cash(tx, period_from, as_of, entity_id)
    items += await _personal(tx, period_from, as_of, entity_id)
    items += await _founder_loans(tx, period_from, as_of, entity_id)
    items += await _large_cash(tx, period_from, as_of, entity_id, notices)
    items += await _other_modules(tx)
    for item in items:
        topic = item.pop("topic", None)
        item["citation"] = await _cite(tx, topic, as_of, state) if topic else None
        item.setdefault("review_only", False)
    items.sort(key=lambda i: (_ORDER.get(i["severity"], 9), i["code"]))
    unverified = int(await tx.fetch_val("SELECT count(*) FROM statutory_rules WHERE verification_status = 'unverified'") or 0)
    if unverified:
        notices.append({"code": "unverified_statutory_rules",
                        "detail": f"{unverified} statutory rule(s) used by KoshAI are unverified — have a Chartered "
                                  "Accountant confirm them before filing."})
    return {"as_of": as_of, "period": {"date_from": period_from, "date_to": as_of}, "entity_id": entity_id,
            "items": items, "total": len(items), "notices": notices, "unverified_rules_count": unverified,
            "advisory_notice": ADVISORY_NOTICE}
