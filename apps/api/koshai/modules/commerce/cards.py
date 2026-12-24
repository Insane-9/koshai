"""Cards: registry, statement import, reconciliation, subscriptions and alerts.

PCI-DSS minimisation is structural: the only card identifier this module ever accepts or stores is
the masked last four digits. A full card number in a request body is rejected by ``CardSafeModel``,
in an uploaded statement by ``statements.assert_no_card_number`` — in both cases before anything is
written, and without echoing the number into errors, logs or the audit trail.

Ledger effects (all through the approval engine):

    card_expense   purchase:  Expense DR            / Card payable CR
                   refund:    Card payable DR       / (original) Expense CR
    card_payment   Card payable DR / Bank CR

Matching a card transaction to an entry that is already in the books is pure reconciliation — it
links rows and posts nothing — so high-confidence matches are applied automatically, while anything
that would create a posting (expense, refund, paying a bill by card) waits for a person.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
import uuid
from datetime import date, timedelta
from difflib import SequenceMatcher
from typing import Any

from koshai.ai.gateway import AIError
from koshai.core import filesafety, storage
from koshai.core.container import Container
from koshai.core.db import J, Tx
from koshai.core.deps import Principal
from koshai.core.errors import Conflict, Invalid, NotFound, StepUpRequired
from koshai.core.money import format_inr
from koshai.modules.approvals import engine as approvals
from koshai.modules.approvals.engine import Submission
from koshai.modules.commerce import common
from koshai.modules.commerce import statements as st
from koshai.modules.ledger import service as ledger
from koshai.modules.ledger.service import JournalBuilder

PERMISSION = "commerce.cards.manage"
STATEMENT_TYPES = frozenset({"application/pdf", "text/plain", "text/csv"})

AUTO_MATCH_CONFIDENCE = 85      # at or above: reconciled without a click (ledger entries only)
SUGGEST_CONFIDENCE = 55         # at or above: offered for one-click confirmation
REFUND_LOOKBACK_DAYS = 365
BILL_LOOKBACK_DAYS = 120
DUPLICATE_WINDOW_DAYS = 3       # same merchant, same amount, this close together = possible double charge
# name, shortest gap, longest gap, nominal days — bands for "the same merchant at regular intervals"
CADENCES: tuple[tuple[str, int, int, int], ...] = (
    ("weekly", 6, 8, 7), ("monthly", 26, 35, 30), ("quarterly", 85, 97, 91), ("yearly", 355, 375, 365))

_PAYMENT_WORDS = ("payment received", "payment recd", "payment - thank", "payment thank", "thank you", "autopay",
                  "auto debit", "auto-debit", "neft payment", "imps payment", "bbps", "cc payment", "payment by")
_INTEREST_WORDS = ("interest", "finance charge")
_FEE_WORDS = ("late fee", "late payment", "annual fee", "joining fee", "membership fee", "renewal fee", "overlimit",
              "over limit", "processing fee", "markup fee", "mark-up fee", "igst", "cgst", "sgst", "surcharge",
              "cash advance fee")
_NOISE_TOKENS = frozenset({"www", "com", "in", "pos", "ecom", "ind", "ref", "txn", "intl", "net", "org"})

_BALANCE_JOIN = (
    " LEFT JOIN LATERAL (SELECT s.closing_balance_minor, s.period_end FROM card_statements s "
    "   WHERE s.org_id = c.org_id AND s.card_id = c.id AND s.closing_balance_minor IS NOT NULL "
    "   ORDER BY s.period_end DESC, s.imported_at DESC LIMIT 1) ls ON true "
    " LEFT JOIN LATERAL (SELECT coalesce(sum(t.amount_minor), 0)::bigint AS moved FROM card_transactions t "
    "   WHERE t.org_id = c.org_id AND t.card_id = c.id AND (ls.period_end IS NULL OR t.txn_date > ls.period_end)) mv ON true ")
_CARD_SELECT = (
    "SELECT c.*, a.code AS liability_account_code, a.name AS liability_account_name, u.full_name AS holder_full_name, "
    "       (coalesce(ls.closing_balance_minor, 0) + mv.moved)::bigint AS balance_minor "
    "FROM cards c JOIN accounts a ON a.org_id = c.org_id AND a.id = c.liability_account_id "
    "LEFT JOIN users u ON u.id = c.holder_user_id" + _BALANCE_JOIN)
_STATEMENT_COLUMNS = (
    "s.id, s.card_id, s.period_start, s.period_end, s.statement_date, s.due_date, s.closing_balance_minor, s.source, "
    "s.parser, s.object_id, encode(s.file_sha256, 'hex') AS file_sha256, s.row_count, s.new_count, s.duplicate_count, "
    "s.imported_by, s.imported_at")
_TXN_SELECT = (
    "SELECT t.*, c.nickname AS card_nickname, c.last4 AS card_last4, (t.receipt_object_id IS NOT NULL) AS has_receipt, "
    "       ea.code AS expense_account_code, ea.name AS expense_account_name, "
    "       pay.status AS matched_payment_status, b.invoice_number AS matched_bill_number "
    "FROM card_transactions t JOIN cards c ON c.org_id = t.org_id AND c.id = t.card_id "
    "LEFT JOIN accounts ea ON ea.org_id = t.org_id AND ea.id = t.expense_account_id "
    "LEFT JOIN payments pay ON pay.org_id = t.org_id AND pay.id = t.matched_payment_id "
    "LEFT JOIN bills b ON b.org_id = t.org_id AND b.id = t.matched_bill_id ")
_UNRECEIPTED = (
    "t.kind = 'charge' AND t.status <> 'ignored' AND t.receipt_object_id IS NULL AND NOT EXISTS ("
    " SELECT 1 FROM bill_attachments ba WHERE ba.org_id = t.org_id AND ba.bill_id = t.matched_bill_id)")


# ---------------------------------------------------------------------------------------
# Small pure helpers
# ---------------------------------------------------------------------------------------
def merchant_key(description: str) -> str:
    """Stable grouping key for a statement description: 'NETFLIX.COM 866-579-7172 CA' -> 'netflix ca'."""
    base = common.norm_name(description)
    tokens = [t for t in base.split() if len(t) > 1 and not any(ch.isdigit() for ch in t) and t not in _NOISE_TOKENS]
    return (" ".join(tokens[:5]) or base or "unknown")[:200]


def similarity(a: str, b: str) -> float:
    """0..1 likeness of two normalised names. A score for ranking candidates — never an amount."""
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    ta, tb = set(a.split()), set(b.split())
    shorter, longer = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    containment = len(shorter & longer) / len(shorter) if shorter else 0.0
    return max(SequenceMatcher(None, a, b).ratio(), containment * 0.95)


def classify(description: str, amount_minor: int) -> str:
    text = description.lower()
    if amount_minor < 0:
        return "payment" if any(word in text for word in _PAYMENT_WORDS) else "refund"
    if any(word in text for word in _INTEREST_WORDS):
        return "interest"
    if any(word in text for word in _FEE_WORDS):
        return "fee"
    return "charge"


def fingerprint(card_id: uuid.UUID, row: st.ParsedRow, ordinal: int) -> str:
    """Identity of a statement line. ``ordinal`` separates genuinely repeated lines (two identical coffees
    on one day) so that re-importing the same or an overlapping statement maps each line onto itself."""
    text = re.sub(r"\s+", " ", row.description).strip().upper()
    raw = "|".join((str(card_id), row.txn_date.isoformat(), str(row.amount_minor), text, (row.reference or "").upper(),
                    str(ordinal)))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _cadence(gap_days: int) -> tuple[str, int] | None:
    for name, low, high, nominal in CADENCES:
        if low <= gap_days <= high:
            return name, nominal
    return None


def _next_expected(last: date, cadence: str, nominal: int) -> date:
    if cadence in ("monthly", "quarterly", "yearly"):
        months = {"monthly": 1, "quarterly": 3, "yearly": 12}[cadence]
        index = last.year * 12 + (last.month - 1) + months
        year, month = divmod(index, 12)
        for day in range(last.day, 27, -1):
            try:
                return date(year, month + 1, day)
            except ValueError:
                continue
        return date(year, month + 1, min(last.day, 28))
    return last + timedelta(days=nominal)


def _card_label(card: dict[str, Any]) -> str:
    return f"{card['issuer']} ••{card['last4']}"


def _public_card(card: dict[str, Any]) -> dict[str, Any]:
    out = dict(card)
    out["masked_number"] = f"•••• {card['last4']}"
    limit, balance = card.get("credit_limit_minor"), card.get("balance_minor")
    if limit and balance is not None:
        out["utilisation_bps"] = max(0, int(balance) * 10_000 // int(limit))
        out["available_minor"] = int(limit) - int(balance)
    else:
        out["utilisation_bps"] = None
        out["available_minor"] = None
    return out


def refuse_card_number(*values: str | None) -> None:
    """For inputs that do not arrive as a JSON body (form fields, file names, query strings)."""
    for value in values:
        if value and st.has_card_number(value):
            raise Invalid(common.CARD_NUMBER_MESSAGE, code="card_number_not_allowed")


# ---------------------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------------------
async def get_card(tx: Tx, card_id: uuid.UUID, *, lock: bool = False) -> dict[str, Any]:
    if lock:  # serialises imports / reconciliation per card
        locked = await tx.fetch_val(
            "SELECT id FROM cards WHERE org_id = app.current_org() AND id = %(i)s FOR UPDATE", {"i": card_id})
        if locked is None:
            raise NotFound("Card not found.")
    card = await tx.fetch_one(_CARD_SELECT + " WHERE c.org_id = app.current_org() AND c.id = %(i)s", {"i": card_id})
    if card is None:
        raise NotFound("Card not found.")
    return card


async def card_view(tx: Tx, card_id: uuid.UUID) -> dict[str, Any]:
    """A card as the API shows it: masked number, running balance, utilisation."""
    return _public_card(await get_card(tx, card_id))


async def list_cards(tx: Tx, *, status: str | None, limit: int, offset: int) -> dict[str, Any]:
    rows = await tx.fetch_all(
        "SELECT x.*, count(*) OVER () AS total FROM (" + _CARD_SELECT +  # noqa: S608 - constant fragments
        " WHERE c.org_id = app.current_org() AND (%(s)s::text IS NULL OR c.status = %(s)s)) x "
        "ORDER BY x.status, x.nickname, x.created_at LIMIT %(limit)s OFFSET %(offset)s",
        {"s": status, **common.clamp_page(limit, offset)})
    out = common.paged(rows)
    out["items"] = [_public_card(r) for r in out["items"]]
    return out


async def _check_holder(tx: Tx, user_id: uuid.UUID | None) -> None:
    if user_id is None:
        return
    member = await tx.fetch_val(
        "SELECT 1 FROM memberships WHERE org_id = app.current_org() AND user_id = %(u)s AND status = 'active'",
        {"u": user_id})
    if not member:
        raise Invalid("The card holder must be an active member of this workspace.", code="unknown_holder")


async def _check_unique(tx: Tx, issuer: str, last4: str, exclude: uuid.UUID | None = None) -> None:
    clash = await tx.fetch_val(
        "SELECT 1 FROM cards WHERE org_id = app.current_org() AND lower(issuer) = lower(%(i)s) AND last4 = %(l)s "
        "AND status = 'active' AND id IS DISTINCT FROM %(x)s", {"i": issuer, "l": last4, "x": exclude})
    if clash:
        raise Conflict(f"A card from {issuer} ending {last4} is already registered.", code="card_exists")


async def create_card(tx: Tx, p: Principal, *, nickname: str, last4: str, issuer: str, network: str,
                      entity_id: uuid.UUID | None = None, holder_user_id: uuid.UUID | None = None,
                      holder_name: str | None = None, statement_day: int | None = None,
                      credit_limit_minor: int | None = None, liability_account: str | None = None) -> dict[str, Any]:
    entity = await common.resolve_entity(tx, p, entity_id)
    account = await common.require_account(tx, liability_account or "credit_card_payable", types=("liability",),
                                           what="card liability account")
    await _check_holder(tx, holder_user_id)
    await _check_unique(tx, issuer, last4)
    row = await tx.fetch_one(
        "INSERT INTO cards (org_id, entity_id, nickname, last4, issuer, network, holder_user_id, holder_name, "
        " statement_day, credit_limit_minor, liability_account_id, created_by) "
        "VALUES (app.current_org(), %(e)s, %(n)s, %(l)s, %(i)s, %(nw)s, %(hu)s, %(hn)s, %(sd)s, %(cl)s, %(a)s, %(u)s) "
        "RETURNING id",
        {"e": entity["id"], "n": nickname, "l": last4, "i": issuer, "nw": network, "hu": holder_user_id,
         "hn": holder_name, "sd": statement_day, "cl": credit_limit_minor, "a": account["id"], "u": p.user_id})
    assert row is not None
    await tx.audit("commerce.card_created", "card", row["id"],
                   {"issuer": issuer, "network": network, "last4": last4, "credit_limit_minor": credit_limit_minor,
                    "liability_account": account["code"]})
    return _public_card(await get_card(tx, row["id"]))


async def update_card(tx: Tx, p: Principal, card_id: uuid.UUID, changes: dict[str, Any]) -> dict[str, Any]:
    card = await get_card(tx, card_id, lock=True)
    merged = {k: changes.get(k, card[k]) for k in
              ("nickname", "issuer", "network", "holder_user_id", "holder_name", "statement_day",
               "credit_limit_minor", "status")}
    account_id = card["liability_account_id"]
    if changes.get("liability_account") is not None:
        account = await common.require_account(tx, changes["liability_account"], types=("liability",),
                                               what="card liability account")
        if account["id"] != account_id:
            used = await tx.fetch_val(
                "SELECT 1 FROM card_transactions WHERE org_id = app.current_org() AND card_id = %(c)s "
                "AND (expense_entry_id IS NOT NULL OR status IN ('matched', 'pending_approval')) "
                "UNION ALL SELECT 1 FROM card_payments WHERE org_id = app.current_org() AND card_id = %(c)s "
                "AND status <> 'rejected' LIMIT 1", {"c": card_id})
            if used:
                raise Conflict("This card already has reconciled or posted activity on its liability account; "
                               "it cannot be pointed at a different account.", code="card_account_in_use")
            account_id = account["id"]
    if "holder_user_id" in changes:
        await _check_holder(tx, changes["holder_user_id"])
    if merged["status"] == "active":
        await _check_unique(tx, merged["issuer"], card["last4"], exclude=card_id)
    await tx.execute(
        "UPDATE cards SET nickname = %(nickname)s, issuer = %(issuer)s, network = %(network)s, "
        "holder_user_id = %(holder_user_id)s, holder_name = %(holder_name)s, statement_day = %(statement_day)s, "
        "credit_limit_minor = %(credit_limit_minor)s, status = %(status)s, liability_account_id = %(account)s "
        "WHERE org_id = app.current_org() AND id = %(id)s", {**merged, "account": account_id, "id": card_id})
    await tx.audit("commerce.card_updated", "card", card_id, {"fields": sorted(changes)})
    fresh = await get_card(tx, card_id)
    await evaluate_limit(tx, fresh)
    return _public_card(fresh)


async def save_mapping(tx: Tx, p: Principal, card_id: uuid.UUID, mapping: st.CsvMapping) -> dict[str, Any]:
    await get_card(tx, card_id, lock=True)
    await tx.execute("UPDATE cards SET csv_mapping = %(m)s WHERE org_id = app.current_org() AND id = %(i)s",
                     {"m": J(mapping.model_dump(mode="json")), "i": card_id})
    await tx.audit("commerce.card_mapping_saved", "card", card_id, {"columns": sorted(
        k for k, v in mapping.model_dump().items() if v is not None)})
    return _public_card(await get_card(tx, card_id))


# ---------------------------------------------------------------------------------------
# Statement import
# ---------------------------------------------------------------------------------------
async def _parse_statement(c: Container, data: bytes, filename: str, mapping: st.CsvMapping | None,
                           saved: st.CsvMapping | None) -> tuple[list[st.ParsedRow], str, str, st.CsvMapping | None]:
    """-> (rows, source, parser, mapping to remember)."""
    mime = filesafety.sniff(data)
    if mime == "application/pdf":
        if await asyncio.to_thread(st.pdf_is_encrypted, data):
            raise st.StatementError(
                "This PDF is password-protected, so it cannot be read or virus-scanned. Remove the password "
                "(open it and 'print to PDF') or download the statement as CSV, then upload again. "
                "KoshAI never asks for statement passwords.", code="statement_password_protected")
        if c.ai.available:
            try:
                parsed = await c.ai.parse_document(data, mime=mime, filename=filename)
            except AIError:
                parsed = None  # degrade to the deterministic path rather than fail the import
            if parsed is not None:
                return st.parse_markdown(parsed.markdown, mapping or saved), "pdf", "ai", None
        text = await asyncio.to_thread(st.pdf_text, data)
        return st.parse_text(text), "pdf", "pdf_text", None
    if mime not in ("text/plain", "text/csv"):
        raise st.StatementError("Upload the statement as a CSV or PDF file.", code="statement_type_unsupported")
    rows, used = st.parse_csv(data, mapping or saved)
    return rows, "csv", "csv", used


async def import_statement(c: Container, tx: Tx, p: Principal, card_id: uuid.UUID, *, data: bytes,
                           filename: str | None, mapping: st.CsvMapping | None = None,
                           period_start: date | None = None, period_end: date | None = None,
                           due_date: date | None = None, closing_balance_minor: int | None = None,
                           remember_mapping: bool = True) -> dict[str, Any]:
    """Import a CSV or PDF statement. Idempotent: lines already known (by fingerprint) are skipped."""
    refuse_card_number(filename)
    card = await get_card(tx, card_id, lock=True)
    if card["status"] != "active":
        raise Conflict("This card is closed.", code="card_closed")
    if not data:
        raise st.StatementError("The file is empty.", code="statement_empty")
    if len(data) > c.settings.max_upload_mb * 1024 * 1024:
        raise st.StatementError(f"Statements are limited to {c.settings.max_upload_mb} MB.", code="statement_too_large")
    if period_start and period_end and period_end < period_start:
        raise Invalid("The statement period ends before it starts.")
    clean_name = storage.clean_filename(filename)
    saved = st.CsvMapping.model_validate(card["csv_mapping"]) if card["csv_mapping"] else None

    # Everything below this line is parsed and screened BEFORE a single byte is stored.
    rows, source, parser, used_mapping = await _parse_statement(c, data, clean_name, mapping, saved)
    start = period_start or min(r.txn_date for r in rows)
    end = period_end or max(r.txn_date for r in rows)
    if end < start:
        raise Invalid("The statement period ends before it starts.")

    digest = hashlib.sha256(data).digest()
    statement = await tx.fetch_one(
        f"SELECT {_STATEMENT_COLUMNS} FROM card_statements s "  # noqa: S608 - constant column list
        "WHERE s.org_id = app.current_org() AND s.card_id = %(c)s AND s.file_sha256 = %(h)s", {"c": card_id, "h": digest})
    replay = statement is not None
    if statement is None:
        stored = await storage.put(c, tx, data, filename=clean_name, purpose="statement", uploaded_by=p.user_id,
                                   allowed=STATEMENT_TYPES)
        statement = await tx.fetch_one(
            "INSERT INTO card_statements (org_id, card_id, period_start, period_end, statement_date, due_date, "
            " closing_balance_minor, source, parser, object_id, file_sha256, row_count, imported_by) "
            "VALUES (app.current_org(), %(c)s, %(ps)s, %(pe)s, %(pe)s, %(dd)s, %(cb)s, %(src)s, %(par)s, %(o)s, %(h)s, "
            " %(n)s, %(u)s) RETURNING id",
            {"c": card_id, "ps": start, "pe": end, "dd": due_date, "cb": closing_balance_minor, "src": source,
             "par": parser, "o": stored["id"], "h": digest, "n": len(rows), "u": p.user_id})
        assert statement is not None

    seen: dict[tuple[date, int, str, str], int] = {}
    new_ids: list[uuid.UUID] = []
    for row in rows:
        key = (row.txn_date, row.amount_minor, row.description.upper(), (row.reference or "").upper())
        ordinal = seen.get(key, 0)
        seen[key] = ordinal + 1
        inserted = await tx.fetch_val(
            "INSERT INTO card_transactions (org_id, card_id, statement_id, txn_date, description, merchant_norm, "
            " amount_minor, kind, reference, fingerprint) "
            "VALUES (app.current_org(), %(c)s, %(s)s, %(d)s, %(desc)s, %(m)s, %(a)s, %(k)s, %(r)s, %(f)s) "
            "ON CONFLICT (org_id, card_id, fingerprint) DO NOTHING RETURNING id",
            {"c": card_id, "s": statement["id"], "d": row.txn_date, "desc": row.description,
             "m": merchant_key(row.description), "a": row.amount_minor,
             "k": classify(row.description, row.amount_minor), "r": row.reference,
             "f": fingerprint(card_id, row, ordinal)})
        if inserted is not None:
            new_ids.append(inserted)
    duplicates = len(rows) - len(new_ids)
    if not replay:
        await tx.execute(
            "UPDATE card_statements SET new_count = %(n)s, duplicate_count = %(d)s WHERE org_id = app.current_org() "
            "AND id = %(i)s", {"n": len(new_ids), "d": duplicates, "i": statement["id"]})
    if used_mapping is not None and remember_mapping and (saved is None or mapping is not None):
        await tx.execute("UPDATE cards SET csv_mapping = %(m)s WHERE org_id = app.current_org() AND id = %(i)s",
                         {"m": J(used_mapping.model_dump(mode="json")), "i": card_id})

    settings = await common.get_settings(tx)
    matching = await _auto_match(tx, card, settings, only=new_ids) if new_ids else {"matched": 0, "suggested": 0}
    subscriptions = await _detect_subscriptions(tx, card, set(new_ids)) if new_ids else {"subscriptions": 0, "alerts": 0}
    limit_alert = await evaluate_limit(tx, await get_card(tx, card_id), settings)

    await tx.audit("commerce.card_statement_imported", "card_statement", statement["id"],
                   {"card_id": str(card_id), "source": source, "parser": parser, "rows": len(rows),
                    "new": len(new_ids), "duplicates": duplicates, "replay": replay,
                    "period": [start.isoformat(), end.isoformat()]})
    if new_ids:
        await tx.emit("card.statement_imported", {"card_id": str(card_id), "statement_id": str(statement["id"]),
                                                  "new": len(new_ids)})
    return {"statement": await get_statement(tx, statement["id"]), "rows": len(rows), "new": len(new_ids),
            "duplicates": duplicates, "idempotent_replay": replay, "parser": parser,
            "auto_matched": matching["matched"], "suggested": matching["suggested"],
            "subscriptions_detected": subscriptions["subscriptions"], "anomalies": subscriptions["alerts"],
            "limit_alert": limit_alert}


async def get_statement(tx: Tx, statement_id: uuid.UUID) -> dict[str, Any]:
    row = await tx.fetch_one(
        f"SELECT {_STATEMENT_COLUMNS}, c.nickname AS card_nickname, c.last4 AS card_last4, "  # noqa: S608
        " (SELECT count(*) FROM card_transactions t WHERE t.org_id = s.org_id AND t.statement_id = s.id) AS transactions, "
        " (SELECT count(*) FROM card_transactions t WHERE t.org_id = s.org_id AND t.statement_id = s.id "
        "    AND t.status IN ('unmatched', 'suggested')) AS open_transactions, "
        " (SELECT coalesce(sum(cp.amount_minor), 0) FROM card_payments cp WHERE cp.org_id = s.org_id "
        "    AND cp.statement_id = s.id AND cp.status = 'posted')::bigint AS paid_minor "
        "FROM card_statements s JOIN cards c ON c.org_id = s.org_id AND c.id = s.card_id "
        "WHERE s.org_id = app.current_org() AND s.id = %(i)s", {"i": statement_id})
    if row is None:
        raise NotFound("Statement not found.")
    return row


async def list_statements(tx: Tx, card_id: uuid.UUID, *, limit: int, offset: int) -> dict[str, Any]:
    await get_card(tx, card_id)
    rows = await tx.fetch_all(
        f"SELECT {_STATEMENT_COLUMNS}, count(*) OVER () AS total FROM card_statements s "  # noqa: S608
        "WHERE s.org_id = app.current_org() AND s.card_id = %(c)s ORDER BY s.period_end DESC, s.imported_at DESC "
        "LIMIT %(limit)s OFFSET %(offset)s", {"c": card_id, **common.clamp_page(limit, offset)})
    return common.paged(rows)


# ---------------------------------------------------------------------------------------
# Transactions: reads
# ---------------------------------------------------------------------------------------
async def get_transaction(tx: Tx, txn_id: uuid.UUID, *, lock: bool = False) -> dict[str, Any]:
    if lock:
        locked = await tx.fetch_val(
            "SELECT id FROM card_transactions WHERE org_id = app.current_org() AND id = %(i)s FOR UPDATE", {"i": txn_id})
        if locked is None:
            raise NotFound("Card transaction not found.")
    row = await tx.fetch_one(_TXN_SELECT + " WHERE t.org_id = app.current_org() AND t.id = %(i)s", {"i": txn_id})
    if row is None:
        raise NotFound("Card transaction not found.")
    return row


async def list_transactions(tx: Tx, *, card_id: uuid.UUID | None = None, statement_id: uuid.UUID | None = None,
                            status: str | None = None, kind: str | None = None, unreceipted: bool = False,
                            date_from: date | None = None, date_to: date | None = None, q: str | None = None,
                            limit: int = 50, offset: int = 0) -> dict[str, Any]:
    refuse_card_number(q)
    needle = (q or "").replace("%", "").replace("_", " ").strip() or None
    rows = await tx.fetch_all(
        "SELECT x.*, count(*) OVER () AS total FROM (" + _TXN_SELECT +  # noqa: S608 - constant fragments
        " WHERE t.org_id = app.current_org() "
        " AND (%(card)s::uuid IS NULL OR t.card_id = %(card)s) "
        " AND (%(stmt)s::uuid IS NULL OR t.statement_id = %(stmt)s) "
        " AND (%(status)s::text IS NULL OR t.status = %(status)s) "
        " AND (%(kind)s::text IS NULL OR t.kind = %(kind)s) "
        " AND (%(df)s::date IS NULL OR t.txn_date >= %(df)s) AND (%(dt)s::date IS NULL OR t.txn_date <= %(dt)s) "
        " AND (%(q)s::text IS NULL OR t.description ILIKE '%%' || %(q)s || '%%') "
        " AND (NOT %(unr)s OR (" + _UNRECEIPTED + "))) x "
        "ORDER BY x.txn_date DESC, x.created_at DESC, x.id LIMIT %(limit)s OFFSET %(offset)s",
        {"card": card_id, "stmt": statement_id, "status": status, "kind": kind, "df": date_from, "dt": date_to,
         "q": needle, "unr": unreceipted, **common.clamp_page(limit, offset)})
    return common.paged(rows)


async def suggest_transactions(tx: Tx, *, amount_minor: int, on: date, merchant: str | None = None,
                               window_days: int | None = None, limit: int = 5) -> list[dict[str, Any]]:
    """Unreceipted card charges that could be what a captured receipt / voice note describes.

    For the capture module: returns candidates with a 0–100 ``confidence``; it links nothing.
    """
    window = (await common.get_settings(tx))["card_match_window_days"] if window_days is None else window_days
    rows = await tx.fetch_all(
        _TXN_SELECT + " WHERE t.org_id = app.current_org() AND t.amount_minor = %(a)s AND " + _UNRECEIPTED +
        " AND t.txn_date BETWEEN %(d)s::date - %(w)s::int AND %(d)s::date + %(w)s::int",
        {"a": amount_minor, "d": on, "w": window})
    wanted = merchant_key(merchant) if merchant else ""
    for row in rows:
        days = abs((row["txn_date"] - on).days)
        row["confidence"] = min(100, 50 + round(25 * (1 - days / (window + 1)))
                                + round(25 * similarity(row["merchant_norm"], wanted)))
    rows.sort(key=lambda r: (-r["confidence"], r["txn_date"]))
    return rows[:max(1, limit)]


# ---------------------------------------------------------------------------------------
# Reconciliation
# ---------------------------------------------------------------------------------------
_LEDGER_CANDIDATES = (
    "SELECT l.id AS line_id, l.entry_id, l.entry_date, l.memo, e.narration, e.source_type, e.seq, "
    "       (SELECT pm.id FROM payments pm WHERE pm.org_id = l.org_id AND pm.posted_entry_id = l.entry_id LIMIT 1) AS payment_id "
    "FROM ledger_lines l JOIN journal_entries e ON e.org_id = l.org_id AND e.id = l.entry_id "
    "WHERE l.org_id = app.current_org() AND l.account_id = %(acc)s AND {side} = %(amt)s "
    "AND l.entry_date BETWEEN %(d)s::date - %(w)s::int AND %(d)s::date + %(w)s::int "
    "AND e.entry_type <> 'reversal' AND coalesce(e.source_type, '') <> 'card_txn' "
    "AND NOT EXISTS (SELECT 1 FROM journal_entries r WHERE r.org_id = e.org_id AND r.reverses_entry_id = e.id) "
    "AND NOT EXISTS (SELECT 1 FROM card_transactions m WHERE m.org_id = l.org_id AND m.matched_line_id = l.id "
    "                 AND m.status = 'matched' AND m.id <> %(self)s)")
_CREDIT_CANDIDATES = _LEDGER_CANDIDATES.format(side="l.credit_minor")  # purchases: the books credited the card
_DEBIT_CANDIDATES = _LEDGER_CANDIDATES.format(side="l.debit_minor")    # payments / refunds: the books debited it


async def _ledger_candidates(tx: Tx, card: dict[str, Any], txn: dict[str, Any], window: int) -> list[dict[str, Any]]:
    sql = _CREDIT_CANDIDATES if txn["amount_minor"] > 0 else _DEBIT_CANDIDATES
    rows = await tx.fetch_all(sql, {"acc": card["liability_account_id"], "amt": abs(txn["amount_minor"]),
                                    "d": txn["txn_date"], "w": window, "self": txn["id"]})
    out = []
    for row in rows:
        days = abs((row["entry_date"] - txn["txn_date"]).days)
        if txn["kind"] == "payment":
            likeness = 0.9 if row["source_type"] in ("card_payment", "payment") else 0.3
        else:
            likeness = similarity(txn["merchant_norm"], merchant_key(f"{row['narration']} {row['memo'] or ''}"))
        confidence = min(100, 50 + round(25 * (1 - days / (window + 1))) + round(25 * likeness))
        out.append({"type": "payment" if row["payment_id"] else "ledger_entry", "confidence": confidence,
                    "entry_id": row["entry_id"], "line_id": row["line_id"], "payment_id": row["payment_id"],
                    "detail": {"entry_seq": row["seq"], "entry_date": row["entry_date"].isoformat(),
                               "days_apart": days, "narration": row["narration"][:200]}})
    return out


async def _bill_candidates(tx: Tx, card: dict[str, Any], txn: dict[str, Any], window: int) -> list[dict[str, Any]]:
    rows = await tx.fetch_all(
        "SELECT b.id, b.bill_date, b.due_date, b.invoice_number, v.name, v.name_norm "
        "FROM bills b JOIN parties v ON v.org_id = b.org_id AND v.id = b.vendor_id "
        "WHERE b.org_id = app.current_org() AND b.status = 'posted' AND b.currency = 'INR' AND b.entity_id = %(e)s "
        "AND (b.total_minor - b.settled_minor) - (b.tds_minor - b.tds_withheld_minor) = %(amt)s "
        "AND b.bill_date BETWEEN %(d)s::date - %(back)s::int AND %(d)s::date + %(w)s::int "
        "AND NOT EXISTS (SELECT 1 FROM card_transactions m WHERE m.org_id = b.org_id AND m.matched_bill_id = b.id "
        "                 AND m.status = 'matched' AND m.id <> %(self)s)",
        {"e": card["entity_id"], "amt": txn["amount_minor"], "d": txn["txn_date"], "back": BILL_LOOKBACK_DAYS,
         "w": window, "self": txn["id"]})
    out = []
    for row in rows:
        likeness = similarity(txn["merchant_norm"], merchant_key(row["name"]))
        if likeness < 0.5:
            continue  # the amount alone is not enough to propose paying somebody
        in_term = row["bill_date"] <= txn["txn_date"] <= row["due_date"] + timedelta(days=window)
        confidence = min(100, 50 + round(35 * likeness) + (15 if in_term else 5))
        out.append({"type": "bill", "confidence": confidence, "bill_id": row["id"],
                    "detail": {"vendor": row["name"], "invoice_number": row["invoice_number"],
                               "bill_date": row["bill_date"].isoformat()}})
    return out


async def _refund_candidates(tx: Tx, txn: dict[str, Any]) -> list[dict[str, Any]]:
    """Earlier purchases on the same card this credit could be refunding — any statement, up to a year back."""
    amount = -txn["amount_minor"]
    rows = await tx.fetch_all(
        "SELECT o.id, o.txn_date, o.amount_minor, o.merchant_norm, o.description, o.status, "
        "       coalesce((SELECT sum(-r.amount_minor) FROM card_transactions r WHERE r.org_id = o.org_id "
        "                  AND r.refund_of_txn_id = o.id AND r.id <> %(self)s "
        "                  AND r.status IN ('pending_approval', 'expensed')), 0)::bigint AS refunded_minor "
        "FROM card_transactions o WHERE o.org_id = app.current_org() AND o.card_id = %(c)s AND o.kind = 'charge' "
        "AND o.status <> 'ignored' AND o.amount_minor >= %(a)s "
        "AND o.txn_date BETWEEN %(d)s::date - %(back)s::int AND %(d)s::date",
        {"c": txn["card_id"], "a": amount, "d": txn["txn_date"], "back": REFUND_LOOKBACK_DAYS, "self": txn["id"]})
    out = []
    for row in rows:
        likeness = similarity(txn["merchant_norm"], row["merchant_norm"])
        if likeness < 0.6 or row["refunded_minor"] + amount > row["amount_minor"]:
            continue
        exact = row["amount_minor"] == amount
        confidence = min(100, 40 + (30 if exact else 15) + round(30 * likeness))
        out.append({"type": "refund_of", "confidence": confidence, "refund_of": row["id"], "date": row["txn_date"],
                    "detail": {"original_date": row["txn_date"].isoformat(), "original_amount_minor": row["amount_minor"],
                               "original_description": row["description"][:200], "full_refund": exact,
                               "original_booked": row["status"] in ("expensed", "matched")}})
    out.sort(key=lambda r: (-r["confidence"], -r["date"].toordinal()))
    for item in out:
        item.pop("date")
    return out


async def _apply_candidate(tx: Tx, txn: dict[str, Any], best: dict[str, Any] | None, *, auto: bool) -> str:
    """Persist the outcome for one transaction. Returns its new status."""
    if best is None or best["confidence"] < SUGGEST_CONFIDENCE:
        if txn["status"] == "suggested":
            await tx.execute(
                "UPDATE card_transactions SET status = 'unmatched', match_type = NULL, match_confidence = NULL, "
                "match_detail = '{}', matched_entry_id = NULL, matched_line_id = NULL, matched_bill_id = NULL, "
                "matched_payment_id = NULL, refund_of_txn_id = NULL WHERE org_id = app.current_org() AND id = %(i)s",
                {"i": txn["id"]})
        return "unmatched"
    status = "matched" if auto else "suggested"
    await tx.execute(
        "UPDATE card_transactions SET status = %(s)s, match_type = %(t)s, match_confidence = %(conf)s, "
        "match_detail = %(d)s, matched_entry_id = %(e)s, matched_line_id = %(l)s, matched_bill_id = %(b)s, "
        "matched_payment_id = %(p)s, refund_of_txn_id = %(r)s WHERE org_id = app.current_org() AND id = %(i)s",
        {"s": status, "t": best["type"], "conf": best["confidence"], "d": J({**best["detail"], "automatic": auto}),
         "e": best.get("entry_id"), "l": best.get("line_id"), "b": best.get("bill_id"), "p": best.get("payment_id"),
         "r": best.get("refund_of"), "i": txn["id"]})
    return status


async def _auto_match(tx: Tx, card: dict[str, Any], settings: dict[str, Any],
                      only: list[uuid.UUID] | None = None) -> dict[str, int]:
    window = int(settings["card_match_window_days"])
    txns = await tx.fetch_all(
        "SELECT * FROM card_transactions WHERE org_id = app.current_org() AND card_id = %(c)s "
        "AND status IN ('unmatched', 'suggested') AND (%(only)s::uuid[] IS NULL OR id = ANY (%(only)s)) "
        "ORDER BY txn_date, created_at, id FOR UPDATE", {"c": card["id"], "only": only})
    counts = {"matched": 0, "suggested": 0}
    for txn in txns:
        best: dict[str, Any] | None = None
        auto = False
        if txn["kind"] == "refund":
            refunds = await _refund_candidates(tx, txn)
            best = refunds[0] if refunds else None
        if best is None:
            candidates = await _ledger_candidates(tx, card, txn, window)
            if txn["kind"] == "charge":
                candidates += await _bill_candidates(tx, card, txn, window)
            # Entries already in the books win ties over proposals that would create a payment.
            candidates.sort(key=lambda r: (-r["confidence"], r["type"] == "bill"))
            if candidates:
                best = candidates[0]
                unambiguous = len(candidates) == 1 or candidates[1]["confidence"] < best["confidence"]
                auto = best["type"] != "bill" and best["confidence"] >= AUTO_MATCH_CONFIDENCE and unambiguous
        outcome = await _apply_candidate(tx, txn, best, auto=auto)
        if outcome in counts:
            counts[outcome] += 1
    return counts


async def reconcile(tx: Tx, p: Principal | None, card_id: uuid.UUID) -> dict[str, Any]:
    """Re-run matching for everything still open on a card. Posts nothing to the ledger."""
    card = await get_card(tx, card_id, lock=True)
    settings = await common.get_settings(tx)
    released = await tx.execute(
        "UPDATE card_transactions t SET status = 'unmatched', match_type = NULL, match_confidence = NULL, "
        "match_detail = '{}', matched_bill_id = NULL, matched_payment_id = NULL, matched_entry_id = NULL, "
        "matched_line_id = NULL FROM payments pm WHERE t.org_id = app.current_org() AND t.card_id = %(c)s "
        "AND t.status = 'matched' AND pm.org_id = t.org_id AND pm.id = t.matched_payment_id "
        "AND pm.status IN ('rejected', 'reversed')", {"c": card_id})
    counts = await _auto_match(tx, card, settings)
    limit_alert = await evaluate_limit(tx, card, settings)
    summary = await tx.fetch_one(
        "SELECT count(*) FILTER (WHERE status = 'unmatched') AS unmatched, "
        "       count(*) FILTER (WHERE status = 'suggested') AS suggested, "
        "       count(*) FILTER (WHERE status = 'matched') AS matched, "
        "       count(*) FILTER (WHERE status = 'expensed') AS expensed, "
        "       count(*) FILTER (WHERE status = 'pending_approval') AS pending_approval, "
        "       count(*) FILTER (WHERE " + _UNRECEIPTED + ") AS unreceipted "
        "FROM card_transactions t WHERE t.org_id = app.current_org() AND t.card_id = %(c)s", {"c": card_id})
    assert summary is not None
    if counts["matched"] or counts["suggested"] or released:
        await tx.audit("commerce.card_reconciled", "card", card_id,
                       {"auto_matched": counts["matched"], "suggested": counts["suggested"], "released": released})
    return {"card_id": card_id, "auto_matched": counts["matched"], "newly_suggested": counts["suggested"],
            "released": released, "limit_alert": limit_alert, "totals": summary}


async def confirm_match(tx: Tx, c: Container, p: Principal, txn_id: uuid.UUID) -> dict[str, Any]:
    """One click on a suggestion. Ledger / payment matches just link; a bill match pays the bill from the card."""
    txn = await get_transaction(tx, txn_id, lock=True)
    if txn["status"] != "suggested":
        raise Conflict("This transaction has no pending suggestion.", code="no_suggestion")
    card = await get_card(tx, txn["card_id"])
    if txn["match_type"] == "refund_of":
        raise Invalid("Refunds are applied with 'apply refund', which credits the original expense.",
                      code="use_apply_refund")
    payment_id = txn["matched_payment_id"]
    entry_id = txn["matched_entry_id"]
    if txn["match_type"] == "bill":
        if not p.has_fresh_step_up(c.settings.step_up_minutes):
            raise StepUpRequired("Paying a bill moves money. Confirm with your authenticator app to continue.")
        from koshai.modules.commerce import payments

        payment = await payments.pay_bill_from_account(
            tx, c, p, bill_id=txn["matched_bill_id"], cash_minor=txn["amount_minor"], paid_on=txn["txn_date"],
            account_id=card["liability_account_id"], reference=f"Card ••{card['last4']} {txn['reference'] or ''}".strip(),
            method="card")
        payment_id, entry_id = payment["id"], payment.get("posted_entry_id")
    else:
        taken = await tx.fetch_val(
            "SELECT 1 FROM card_transactions WHERE org_id = app.current_org() AND matched_line_id = %(l)s "
            "AND status = 'matched' AND id <> %(i)s", {"l": txn["matched_line_id"], "i": txn_id})
        if taken:
            raise Conflict("That ledger entry is already reconciled to another card transaction.", code="already_matched")
    await tx.execute(
        "UPDATE card_transactions SET status = 'matched', matched_payment_id = %(p)s, matched_entry_id = %(e)s, "
        "reviewed_by = %(u)s, reviewed_at = now() WHERE org_id = app.current_org() AND id = %(i)s",
        {"p": payment_id, "e": entry_id, "u": p.user_id, "i": txn_id})
    await tx.audit("commerce.card_match_confirmed", "card_transaction", txn_id,
                   {"match_type": txn["match_type"], "confidence": txn["match_confidence"],
                    "entry_id": str(entry_id) if entry_id else None,
                    "bill_id": str(txn["matched_bill_id"]) if txn["matched_bill_id"] else None,
                    "payment_id": str(payment_id) if payment_id else None})
    return await get_transaction(tx, txn_id)


async def unmatch(tx: Tx, p: Principal, txn_id: uuid.UUID, reason: str | None = None) -> dict[str, Any]:
    txn = await get_transaction(tx, txn_id, lock=True)
    if txn["status"] not in ("matched", "suggested"):
        raise Conflict("Only a matched or suggested transaction can be un-matched.", code="not_matched")
    if txn["status"] == "matched" and txn["match_type"] == "bill" and \
            txn["matched_payment_status"] not in (None, "rejected", "reversed"):
        raise Conflict("This match created a payment. Reverse the payment instead of un-matching.",
                       code="match_has_payment")
    await tx.execute(
        "UPDATE card_transactions SET status = 'unmatched', match_type = NULL, match_confidence = NULL, "
        "match_detail = '{}', matched_entry_id = NULL, matched_line_id = NULL, matched_bill_id = NULL, "
        "matched_payment_id = NULL, refund_of_txn_id = NULL, reviewed_by = %(u)s, reviewed_at = now() "
        "WHERE org_id = app.current_org() AND id = %(i)s", {"u": p.user_id, "i": txn_id})
    await tx.audit("commerce.card_match_removed", "card_transaction", txn_id,
                   {"was": txn["status"], "match_type": txn["match_type"], "reason": reason})
    return await get_transaction(tx, txn_id)


async def update_transaction(tx: Tx, p: Principal, txn_id: uuid.UUID, *, kind: str | None = None,
                             ignored: bool | None = None, memo: str | None = None) -> dict[str, Any]:
    txn = await get_transaction(tx, txn_id, lock=True)
    if txn["status"] in ("pending_approval", "expensed"):
        raise Conflict("This transaction is already with approvals or in the ledger.", code="card_txn_locked")
    new_kind, new_status = txn["kind"], txn["status"]
    if kind is not None and kind != txn["kind"]:
        if (kind in ("charge", "fee", "interest")) != (txn["amount_minor"] > 0):
            raise Invalid("A debit can be a charge, fee or interest; a credit can be a refund or a payment.",
                          code="kind_sign_mismatch")
        if txn["status"] == "matched":
            raise Conflict("Un-match the transaction before changing its kind.", code="card_txn_locked")
        new_kind = kind
    if ignored is True:
        if txn["status"] == "matched":
            raise Conflict("Un-match the transaction before ignoring it.", code="card_txn_locked")
        new_status = "ignored"
    elif ignored is False and txn["status"] == "ignored":
        new_status = "unmatched"
    clear = new_status == "ignored" or new_kind != txn["kind"]
    await tx.execute(
        "UPDATE card_transactions SET kind = %(k)s, status = CASE WHEN %(clear)s AND %(s)s <> 'ignored' THEN 'unmatched' "
        " ELSE %(s)s END, memo = coalesce(%(m)s, memo), reviewed_by = %(u)s, reviewed_at = now(), "
        "match_type = CASE WHEN %(clear)s THEN NULL ELSE match_type END, "
        "match_confidence = CASE WHEN %(clear)s THEN NULL ELSE match_confidence END, "
        "match_detail = CASE WHEN %(clear)s THEN '{}'::jsonb ELSE match_detail END, "
        "matched_entry_id = CASE WHEN %(clear)s THEN NULL ELSE matched_entry_id END, "
        "matched_line_id = CASE WHEN %(clear)s THEN NULL ELSE matched_line_id END, "
        "matched_bill_id = CASE WHEN %(clear)s THEN NULL ELSE matched_bill_id END, "
        "matched_payment_id = CASE WHEN %(clear)s THEN NULL ELSE matched_payment_id END, "
        "refund_of_txn_id = CASE WHEN %(clear)s THEN NULL ELSE refund_of_txn_id END "
        "WHERE org_id = app.current_org() AND id = %(i)s",
        {"k": new_kind, "s": new_status, "clear": clear, "m": memo, "u": p.user_id, "i": txn_id})
    await tx.audit("commerce.card_transaction_updated", "card_transaction", txn_id,
                   {"kind": new_kind, "status": new_status, "memo_changed": memo is not None})
    return await get_transaction(tx, txn_id)


async def attach_receipt(c: Container, tx: Tx, p: Principal, txn_id: uuid.UUID, *, data: bytes,
                         filename: str | None) -> dict[str, Any]:
    refuse_card_number(filename)
    await get_transaction(tx, txn_id, lock=True)
    stored = await storage.put(c, tx, data, filename=filename, purpose="receipt", uploaded_by=p.user_id,
                               allowed=filesafety.DOCUMENT_TYPES)
    duplicates = await storage.duplicates(tx, stored["sha256"], exclude_id=stored["id"])
    await tx.execute("UPDATE card_transactions SET receipt_object_id = %(o)s WHERE org_id = app.current_org() AND id = %(i)s",
                     {"o": stored["id"], "i": txn_id})
    await tx.audit("commerce.card_receipt_attached", "card_transaction", txn_id,
                   {"object_id": str(stored["id"]), "sha256": stored["sha256"],
                    "duplicate_of": [str(d["id"]) for d in duplicates]})
    return {"transaction": await get_transaction(tx, txn_id), "receipt": stored,
            "duplicate_receipt": bool(duplicates), "duplicates": duplicates}


# ---------------------------------------------------------------------------------------
# Expense / refund from a transaction  (approval subject: card_expense)
# ---------------------------------------------------------------------------------------
def _expense_snapshot(txn: dict[str, Any], card: dict[str, Any]) -> dict[str, Any]:
    return {
        "kind": "refund" if txn["amount_minor"] < 0 else "expense",
        "transaction_id": str(txn["id"]), "card_id": str(txn["card_id"]), "fingerprint": txn["fingerprint"],
        "txn_date": txn["txn_date"].isoformat(), "amount_minor": int(txn["amount_minor"]),
        "account_id": str(txn["expense_account_id"]) if txn["expense_account_id"] else None,
        "cost_center_id": str(txn["cost_center_id"]) if txn["cost_center_id"] else None,
        "refund_of": str(txn["refund_of_txn_id"]) if txn["refund_of_txn_id"] else None,
        "liability_account_id": str(card["liability_account_id"]), "entity_id": str(card["entity_id"]),
    }


async def _submit_card_expense(tx: Tx, p: Principal, txn_id: uuid.UUID, card: dict[str, Any], *,
                               account: dict[str, Any], cost_center_id: uuid.UUID | None, memo: str | None,
                               refund_of: uuid.UUID | None, action: str) -> dict[str, Any]:
    await tx.execute(
        "UPDATE card_transactions SET status = 'pending_approval', expense_account_id = %(a)s, cost_center_id = %(cc)s, "
        "memo = coalesce(%(m)s, memo), refund_of_txn_id = %(r)s, match_type = CASE WHEN %(r)s::uuid IS NULL THEN NULL "
        " ELSE 'refund_of' END, match_confidence = CASE WHEN %(r)s::uuid IS NULL THEN NULL ELSE match_confidence END, "
        "matched_entry_id = NULL, matched_line_id = NULL, matched_bill_id = NULL, matched_payment_id = NULL, "
        "reviewed_by = %(u)s, reviewed_at = now() WHERE org_id = app.current_org() AND id = %(i)s",
        {"a": account["id"], "cc": cost_center_id, "m": memo, "r": refund_of, "u": p.user_id, "i": txn_id})
    txn = await get_transaction(tx, txn_id)
    refund = txn["amount_minor"] < 0
    amount = abs(int(txn["amount_minor"]))
    request = await approvals.submit(tx, p, Submission(
        subject_type="card_expense", subject_id=txn_id,
        title=f"Card {'refund' if refund else 'expense'} · {txn['description'][:80]} · {format_inr(amount)}",
        amount_minor=amount, entity_id=card["entity_id"], cost_center_id=cost_center_id,
        summary={"card": _card_label(card), "txn_date": txn["txn_date"].isoformat(), "description": txn["description"],
                 "account": f"{account['code']} {account['name']}", "kind": "refund" if refund else "expense",
                 "has_receipt": bool(txn["receipt_object_id"])},
        payload=_expense_snapshot(txn, card)))
    await tx.execute("UPDATE card_transactions SET approval_request_id = %(r)s WHERE org_id = app.current_org() AND id = %(i)s",
                     {"r": request["id"], "i": txn_id})
    await tx.audit(action, "card_transaction", txn_id,
                   {"account": account["code"], "amount_minor": amount, "request_id": str(request["id"]),
                    "refund_of": str(refund_of) if refund_of else None})
    out = await get_transaction(tx, txn_id)
    out["approval_status"] = request["status"]
    out["resolution"] = request["resolution"]
    return out


async def submit_expense(tx: Tx, p: Principal, txn_id: uuid.UUID, *, account: str,
                         cost_center_id: uuid.UUID | None = None, memo: str | None = None) -> dict[str, Any]:
    """'Create expense from transaction': proposes Expense DR / Card payable CR and sends it for approval."""
    txn = await get_transaction(tx, txn_id, lock=True)
    if txn["amount_minor"] <= 0:
        raise Invalid("Only purchases, fees and interest can be booked as an expense. Use 'apply refund' for credits.",
                      code="not_a_charge")
    if txn["status"] not in ("unmatched", "suggested"):
        raise Conflict(f"This transaction is already {txn['status'].replace('_', ' ')}.", code="card_txn_not_open")
    card = await get_card(tx, txn["card_id"])
    target = await common.require_account(tx, account, types=("expense", "asset"), what="expense account")
    if target["id"] == card["liability_account_id"]:
        raise Invalid("The expense cannot be booked to the card's own liability account.", code="wrong_account_type")
    await common.check_dimensions(tx, {cost_center_id} if cost_center_id else set(), set())
    return await _submit_card_expense(tx, p, txn_id, card, account=target, cost_center_id=cost_center_id, memo=memo,
                                      refund_of=None, action="commerce.card_expense_submitted")


async def _original_booking(tx: Tx, original: dict[str, Any]) -> tuple[uuid.UUID, uuid.UUID | None] | None:
    """Where the refunded purchase was booked: (account, cost centre)."""
    if original["status"] == "expensed" and original["expense_account_id"]:
        return original["expense_account_id"], original["cost_center_id"]
    if original["status"] == "matched" and original["matched_entry_id"]:
        row = await tx.fetch_one(
            "SELECT l.account_id, l.cost_center_id FROM ledger_lines l JOIN accounts a ON a.org_id = l.org_id "
            "AND a.id = l.account_id WHERE l.org_id = app.current_org() AND l.entry_id = %(e)s AND l.debit_minor > 0 "
            "AND a.type = 'expense' ORDER BY l.debit_minor DESC, l.line_no LIMIT 1", {"e": original["matched_entry_id"]})
        if row:
            return row["account_id"], row["cost_center_id"]
    return None


async def submit_refund(tx: Tx, p: Principal, txn_id: uuid.UUID, *, original_transaction_id: uuid.UUID | None = None,
                        account: str | None = None, memo: str | None = None) -> dict[str, Any]:
    """Apply a refund: Card payable DR / original expense account CR, dated when the refund arrived."""
    txn = await get_transaction(tx, txn_id, lock=True)
    if txn["kind"] != "refund":
        raise Invalid("Only refund credits can be applied this way.", code="not_a_refund")
    if txn["status"] not in ("unmatched", "suggested"):
        raise Conflict(f"This transaction is already {txn['status'].replace('_', ' ')}.", code="card_txn_not_open")
    card = await get_card(tx, txn["card_id"])
    original_id = original_transaction_id or txn["refund_of_txn_id"]
    booking: tuple[uuid.UUID, uuid.UUID | None] | None = None
    if original_id is not None:
        original = await tx.fetch_one(
            "SELECT * FROM card_transactions WHERE org_id = app.current_org() AND id = %(i)s FOR UPDATE", {"i": original_id})
        if original is None or original["card_id"] != txn["card_id"]:
            raise NotFound("The original purchase was not found on this card.")
        if original["kind"] != "charge" or original["txn_date"] > txn["txn_date"]:
            raise Invalid("A refund must point at an earlier purchase on the same card.", code="invalid_refund_link")
        already = int(await tx.fetch_val(
            "SELECT coalesce(sum(-amount_minor), 0) FROM card_transactions WHERE org_id = app.current_org() "
            "AND refund_of_txn_id = %(o)s AND id <> %(i)s AND status IN ('pending_approval', 'expensed')",
            {"o": original_id, "i": txn_id}) or 0)
        if already - txn["amount_minor"] > original["amount_minor"]:
            raise Invalid("Refunds linked to that purchase would exceed what was charged.", code="refund_exceeds_charge")
        booking = await _original_booking(tx, original)
    if account is not None:
        target = await common.require_account(tx, account, types=("expense", "asset"), what="expense account")
        cost_center = booking[1] if booking else None
    elif booking is not None:
        target = await common.require_account(tx, booking[0], what="original expense account")
        cost_center = booking[1]
    else:
        raise Invalid(
            "The original purchase has not been booked yet, so there is no expense to credit. Book the purchase "
            "first, or choose the account this refund belongs to.", code="original_expense_not_booked")
    if cost_center is not None:
        active = await tx.fetch_val("SELECT status = 'active' FROM org_nodes WHERE org_id = app.current_org() AND id = %(i)s",
                                    {"i": cost_center})
        cost_center = cost_center if active else None
    return await _submit_card_expense(tx, p, txn_id, card, account=target, cost_center_id=cost_center, memo=memo,
                                      refund_of=original_id, action="commerce.card_refund_submitted")


@approvals.on_approved("card_expense")
async def _post_card_expense(tx: Tx, request: dict[str, Any], actor: Principal | None) -> None:
    txn = await tx.fetch_one(
        "SELECT * FROM card_transactions WHERE org_id = app.current_org() AND id = %(i)s FOR UPDATE",
        {"i": request["subject_id"]})
    if txn is None or txn["status"] != "pending_approval":
        raise Conflict("The card transaction is no longer waiting for approval.", code="card_txn_not_pending")
    card = await get_card(tx, txn["card_id"])
    approvals.assert_unchanged(request, _expense_snapshot(txn, card))
    amount = abs(int(txn["amount_minor"]))
    refund = txn["amount_minor"] < 0
    memo = (txn["memo"] or txn["description"])[:500]
    jb = JournalBuilder(
        entry_date=txn["txn_date"], entity_id=card["entity_id"], source_type="card_txn", source_id=txn["id"],
        narration=f"Card {'refund' if refund else 'expense'} · {_card_label(card)} · {txn['description']}"[:1000],
        idempotency_key=f"card_txn:{txn['id']}",
        metadata={"card_id": str(card["id"]), "kind": "refund" if refund else "expense",
                  "refund_of": str(txn["refund_of_txn_id"]) if txn["refund_of_txn_id"] else None})
    if refund:
        jb.debit(card["liability_account_id"], amount, memo=memo)
        jb.credit(txn["expense_account_id"], amount, cost_center_id=txn["cost_center_id"], memo=memo)
    else:
        jb.debit(txn["expense_account_id"], amount, cost_center_id=txn["cost_center_id"], memo=memo)
        jb.credit(card["liability_account_id"], amount, memo=memo)
    entry_id = await ledger.post(tx, jb.build(), approval_request_id=request["id"],
                                 allow_soft_closed=bool(actor and actor.can("ledger.periods.manage")))
    await tx.execute(
        "UPDATE card_transactions SET status = 'expensed', expense_entry_id = %(e)s WHERE org_id = app.current_org() "
        "AND id = %(i)s", {"e": entry_id, "i": txn["id"]})
    await tx.audit("commerce.card_refund_posted" if refund else "commerce.card_expense_posted", "card_transaction",
                   txn["id"], {"entry_id": str(entry_id), "amount_minor": amount, "request_id": str(request["id"])})
    await tx.emit("card.expense_posted", {"transaction_id": str(txn["id"]), "card_id": str(card["id"]),
                                          "entry_id": str(entry_id), "kind": "refund" if refund else "expense"})


@approvals.on_rejected("card_expense")
async def _reject_card_expense(tx: Tx, request: dict[str, Any], actor: Principal | None) -> None:
    await tx.execute(
        "UPDATE card_transactions SET status = CASE WHEN refund_of_txn_id IS NULL THEN 'unmatched' ELSE 'suggested' END, "
        "expense_account_id = NULL, cost_center_id = NULL WHERE org_id = app.current_org() AND id = %(i)s "
        "AND status = 'pending_approval'", {"i": request["subject_id"]})
    await tx.audit("commerce.card_expense_rejected", "card_transaction", request["subject_id"],
                   {"request_id": str(request["id"]), "outcome": request["status"]})


# ---------------------------------------------------------------------------------------
# Statement payments  (approval subject: card_payment)
# ---------------------------------------------------------------------------------------
def _payment_snapshot(row: dict[str, Any], card: dict[str, Any]) -> dict[str, Any]:
    return {"card_payment_id": str(row["id"]), "card_id": str(row["card_id"]), "amount_minor": int(row["amount_minor"]),
            "paid_on": row["paid_on"].isoformat(), "bank_account_id": str(row["bank_account_id"]),
            "liability_account_id": str(card["liability_account_id"]), "entity_id": str(card["entity_id"]),
            "statement_id": str(row["statement_id"]) if row["statement_id"] else None}


async def get_payment(tx: Tx, payment_id: uuid.UUID) -> dict[str, Any]:
    row = await tx.fetch_one(
        "SELECT cp.*, a.code AS bank_account_code, a.name AS bank_account_name, ar.status AS approval_status, "
        "       ar.resolution, ar.version AS approval_version "
        "FROM card_payments cp JOIN accounts a ON a.org_id = cp.org_id AND a.id = cp.bank_account_id "
        "LEFT JOIN approval_requests ar ON ar.org_id = cp.org_id AND ar.id = cp.approval_request_id "
        "WHERE cp.org_id = app.current_org() AND cp.id = %(i)s", {"i": payment_id})
    if row is None:
        raise NotFound("Card payment not found.")
    return row


async def list_payments(tx: Tx, card_id: uuid.UUID, *, limit: int, offset: int) -> dict[str, Any]:
    await get_card(tx, card_id)
    rows = await tx.fetch_all(
        "SELECT cp.*, a.code AS bank_account_code, a.name AS bank_account_name, count(*) OVER () AS total "
        "FROM card_payments cp JOIN accounts a ON a.org_id = cp.org_id AND a.id = cp.bank_account_id "
        "WHERE cp.org_id = app.current_org() AND cp.card_id = %(c)s ORDER BY cp.paid_on DESC, cp.created_at DESC "
        "LIMIT %(limit)s OFFSET %(offset)s", {"c": card_id, **common.clamp_page(limit, offset)})
    return common.paged(rows)


async def submit_payment(tx: Tx, p: Principal, card_id: uuid.UUID, *, amount_minor: int, paid_on: date,
                         bank_account: str | None = None, statement_id: uuid.UUID | None = None,
                         reference: str | None = None) -> dict[str, Any]:
    """Pay the issuer: proposes Card payable DR / Bank CR and sends it for approval."""
    card = await get_card(tx, card_id, lock=True)
    bank = await common.require_account(tx, bank_account or "bank_primary", types=("asset",), what="bank account")
    if not bank["is_cash"]:
        raise Invalid("Card payments are made from a bank or cash account.", code="wrong_account_type")
    if statement_id is not None:
        owner = await tx.fetch_val(
            "SELECT card_id FROM card_statements WHERE org_id = app.current_org() AND id = %(i)s", {"i": statement_id})
        if owner != card_id:
            raise NotFound("Statement not found for this card.")
    row = await tx.fetch_one(
        "INSERT INTO card_payments (org_id, card_id, statement_id, amount_minor, paid_on, bank_account_id, reference, "
        " created_by) VALUES (app.current_org(), %(c)s, %(s)s, %(a)s, %(d)s, %(b)s, %(r)s, %(u)s) RETURNING *",
        {"c": card_id, "s": statement_id, "a": amount_minor, "d": paid_on, "b": bank["id"], "r": reference,
         "u": p.user_id})
    assert row is not None
    request = await approvals.submit(tx, p, Submission(
        subject_type="card_payment", subject_id=row["id"],
        title=f"Card payment · {_card_label(card)} · {format_inr(amount_minor)}",
        amount_minor=amount_minor, entity_id=card["entity_id"],
        summary={"card": _card_label(card), "paid_on": paid_on.isoformat(), "bank_account": f"{bank['code']} {bank['name']}",
                 "reference": reference},
        payload=_payment_snapshot(row, card)))
    await tx.execute("UPDATE card_payments SET approval_request_id = %(r)s WHERE org_id = app.current_org() AND id = %(i)s",
                     {"r": request["id"], "i": row["id"]})
    await tx.audit("commerce.card_payment_submitted", "card_payment", row["id"],
                   {"card_id": str(card_id), "amount_minor": amount_minor, "bank_account": bank["code"],
                    "request_id": str(request["id"])})
    return await get_payment(tx, row["id"])


@approvals.on_approved("card_payment")
async def _post_card_payment(tx: Tx, request: dict[str, Any], actor: Principal | None) -> None:
    row = await tx.fetch_one(
        "SELECT * FROM card_payments WHERE org_id = app.current_org() AND id = %(i)s FOR UPDATE",
        {"i": request["subject_id"]})
    if row is None or row["status"] != "submitted":
        raise Conflict("The card payment is no longer waiting for approval.", code="card_payment_not_pending")
    card = await get_card(tx, row["card_id"])
    approvals.assert_unchanged(request, _payment_snapshot(row, card))
    jb = JournalBuilder(
        entry_date=row["paid_on"], entity_id=card["entity_id"], source_type="card_payment", source_id=row["id"],
        narration=f"Card payment · {_card_label(card)}" + (f" · {row['reference']}" if row["reference"] else ""),
        idempotency_key=f"card_payment:{row['id']}", metadata={"card_id": str(card["id"])})
    jb.debit(card["liability_account_id"], row["amount_minor"])
    jb.credit(row["bank_account_id"], row["amount_minor"])
    entry_id = await ledger.post(tx, jb.build(), approval_request_id=request["id"],
                                 allow_soft_closed=bool(actor and actor.can("ledger.periods.manage")))
    await tx.execute("UPDATE card_payments SET status = 'posted', posted_entry_id = %(e)s WHERE org_id = app.current_org() "
                     "AND id = %(i)s", {"e": entry_id, "i": row["id"]})
    await tx.audit("commerce.card_payment_posted", "card_payment", row["id"],
                   {"entry_id": str(entry_id), "amount_minor": int(row["amount_minor"]), "request_id": str(request["id"])})
    await tx.emit("card.payment_posted", {"card_payment_id": str(row["id"]), "card_id": str(card["id"]),
                                          "entry_id": str(entry_id)})


@approvals.on_rejected("card_payment")
async def _reject_card_payment(tx: Tx, request: dict[str, Any], actor: Principal | None) -> None:
    await tx.execute("UPDATE card_payments SET status = 'rejected' WHERE org_id = app.current_org() AND id = %(i)s "
                     "AND status = 'submitted'", {"i": request["subject_id"]})
    await tx.audit("commerce.card_payment_rejected", "card_payment", request["subject_id"],
                   {"request_id": str(request["id"]), "outcome": request["status"]})


# ---------------------------------------------------------------------------------------
# Limit utilisation
# ---------------------------------------------------------------------------------------
async def evaluate_limit(tx: Tx, card: dict[str, Any], settings: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """Open (or auto-resolve) the card's limit alert. Returns the open alert, if any."""
    limit = card.get("credit_limit_minor")
    open_alert = await tx.fetch_one(
        "SELECT * FROM card_alerts WHERE org_id = app.current_org() AND card_id = %(c)s AND kind = 'limit_utilisation' "
        "AND status = 'open' FOR UPDATE", {"c": card["id"]})
    if not limit:
        return open_alert
    settings = settings or await common.get_settings(tx)
    threshold_bps = int(settings["card_limit_alert_bps"])
    balance = int(card["balance_minor"])
    over = balance * 10_000 >= int(limit) * threshold_bps
    if over and open_alert is None:
        detail = {"balance_minor": balance, "credit_limit_minor": int(limit),
                  "utilisation_bps": balance * 10_000 // int(limit), "threshold_bps": threshold_bps}
        alert = await tx.fetch_one(
            "INSERT INTO card_alerts (org_id, card_id, kind, detail) VALUES (app.current_org(), %(c)s, "
            "'limit_utilisation', %(d)s) ON CONFLICT DO NOTHING RETURNING *", {"c": card["id"], "d": J(detail)})
        if alert is None:
            return None
        percent = detail["utilisation_bps"] // 100
        await common.notify(
            tx, permission=PERMISSION, kind="card.limit_alert", severity="warning",
            title=f"{_card_label(card)} is at {percent}% of its limit",
            body=f"{format_inr(balance)} used of {format_inr(int(limit))}. New charges may be declined.",
            link=f"/cards/{card['id']}")
        await tx.audit("commerce.card_limit_alert", "card", card["id"], detail)
        await tx.emit("card.limit_alert", {"alert_id": str(alert["id"]), "card_id": str(card["id"])})
        return alert
    if not over and open_alert is not None:
        await tx.execute(
            "UPDATE card_alerts SET status = 'resolved', resolved_at = now(), resolution_note = 'utilisation fell below "
            "the alert threshold' WHERE org_id = app.current_org() AND id = %(i)s", {"i": open_alert["id"]})
        await tx.audit("commerce.card_limit_alert_cleared", "card", card["id"], {"balance_minor": balance})
        return None
    return open_alert


# ---------------------------------------------------------------------------------------
# Subscriptions and anomalies
# ---------------------------------------------------------------------------------------
async def _raise_anomaly(tx: Tx, card: dict[str, Any], subscription_id: uuid.UUID, txn: dict[str, Any], kind: str,
                         detail: dict[str, Any], title: str, body: str) -> bool:
    alert = await tx.fetch_one(
        "INSERT INTO card_alerts (org_id, card_id, kind, transaction_id, subscription_id, detail) "
        "VALUES (app.current_org(), %(c)s, %(k)s, %(t)s, %(s)s, %(d)s) ON CONFLICT DO NOTHING RETURNING id",
        {"c": card["id"], "k": kind, "t": txn["id"], "s": subscription_id, "d": J(detail)})
    if alert is None:
        return False  # already raised for this transaction
    await common.notify(tx, permission=PERMISSION, kind="card.anomaly", severity="warning", title=title, body=body,
                        link=f"/cards/transactions/{txn['id']}")
    await tx.audit("commerce.card_anomaly", "card_transaction", txn["id"], {"kind": kind, **detail})
    await tx.emit("card.anomaly", {"alert_id": str(alert["id"]), "card_id": str(card["id"]),
                                   "transaction_id": str(txn["id"]), "kind": kind})
    return True


async def _detect_subscriptions(tx: Tx, card: dict[str, Any], new_ids: set[uuid.UUID]) -> dict[str, int]:
    """Find merchants charging at a regular interval and flag price changes / double charges among new lines.

    A subscription is *established* by three charges of the same amount whose two gaps fall in the same
    cadence band. From then on a different amount is a price change, and a second identical charge within
    a few days is a possible duplicate. Only lines new in this import raise alerts, so history imported
    in one go does not produce a burst of stale warnings beyond what is genuinely new information.
    """
    merchants = [r["merchant_norm"] for r in await tx.fetch_all(
        "SELECT DISTINCT merchant_norm FROM card_transactions WHERE org_id = app.current_org() AND card_id = %(c)s "
        "AND kind = 'charge' AND id = ANY (%(ids)s)", {"c": card["id"], "ids": list(new_ids)})]
    found = alerts = 0
    for merchant in merchants:
        charges = await tx.fetch_all(
            "SELECT id, txn_date, amount_minor, description FROM card_transactions WHERE org_id = app.current_org() "
            "AND card_id = %(c)s AND merchant_norm = %(m)s AND kind = 'charge' AND status <> 'ignored' "
            "ORDER BY txn_date, created_at, id", {"c": card["id"], "m": merchant})
        regular: list[dict[str, Any]] = []
        repeats: list[tuple[dict[str, Any], dict[str, Any]]] = []
        for charge in charges:
            previous = regular[-1] if regular else None
            if previous is not None and charge["amount_minor"] == previous["amount_minor"] \
                    and (charge["txn_date"] - previous["txn_date"]).days <= DUPLICATE_WINDOW_DAYS:
                repeats.append((charge, previous))
            else:
                regular.append(charge)
        established: int | None = None
        cadence: tuple[str, int] | None = None
        for index in range(2, len(regular)):
            first = _cadence((regular[index - 1]["txn_date"] - regular[index - 2]["txn_date"]).days)
            second = _cadence((regular[index]["txn_date"] - regular[index - 1]["txn_date"]).days)
            same_price = regular[index]["amount_minor"] == regular[index - 1]["amount_minor"] == regular[index - 2]["amount_minor"]
            if first is not None and first == second:
                if established is None and same_price:
                    established = index
                if established is not None:
                    cadence = second  # follow the most recent consistent rhythm (monthly -> yearly plan, ...)
        if established is None or cadence is None:
            continue
        expected = int(regular[established]["amount_minor"])
        events: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
        for charge in regular[established + 1:]:
            if charge["amount_minor"] != expected:
                events.append(("price_change", charge, {"previous_amount_minor": expected,
                                                        "amount_minor": int(charge["amount_minor"])}))
                expected = int(charge["amount_minor"])
        for charge, original in repeats:
            if charge["txn_date"] >= regular[established]["txn_date"]:
                events.append(("duplicate_charge", charge, {
                    "amount_minor": int(charge["amount_minor"]), "duplicate_of_transaction_id": str(original["id"]),
                    "days_apart": (charge["txn_date"] - original["txn_date"]).days}))
        last = regular[-1]
        subscription = await tx.fetch_one(
            "INSERT INTO card_subscriptions (org_id, card_id, merchant_norm, display_name, cadence, expected_amount_minor, "
            " occurrences, first_charged_on, last_charged_on, next_expected_on) "
            "VALUES (app.current_org(), %(c)s, %(m)s, %(n)s, %(cad)s, %(amt)s, %(occ)s, %(first)s, %(last)s, %(next)s) "
            "ON CONFLICT (org_id, card_id, merchant_norm) DO UPDATE SET cadence = EXCLUDED.cadence, "
            " expected_amount_minor = EXCLUDED.expected_amount_minor, occurrences = EXCLUDED.occurrences, "
            " first_charged_on = EXCLUDED.first_charged_on, last_charged_on = EXCLUDED.last_charged_on, "
            " next_expected_on = EXCLUDED.next_expected_on, display_name = EXCLUDED.display_name "
            "RETURNING id, status, (xmax = 0) AS created",
            {"c": card["id"], "m": merchant, "n": last["description"][:300], "cad": cadence[0], "amt": expected,
             "occ": len(regular), "first": regular[0]["txn_date"], "last": last["txn_date"],
             "next": _next_expected(last["txn_date"], cadence[0], cadence[1])})
        assert subscription is not None
        await tx.execute(
            "UPDATE card_transactions SET subscription_id = %(s)s WHERE org_id = app.current_org() AND id = ANY (%(ids)s) "
            "AND subscription_id IS DISTINCT FROM %(s)s",
            {"s": subscription["id"], "ids": [ch["id"] for ch in charges]})
        if subscription["created"]:
            found += 1
            await tx.audit("commerce.card_subscription_detected", "card_subscription", subscription["id"],
                           {"card_id": str(card["id"]), "merchant": merchant, "cadence": cadence[0],
                            "expected_amount_minor": expected, "occurrences": len(regular)})
        if subscription["status"] == "dismissed":
            continue
        for kind, charge, detail in events:
            if charge["id"] not in new_ids:
                continue
            facts = {**detail, "merchant": merchant, "txn_date": charge["txn_date"].isoformat(), "cadence": cadence[0]}
            when = charge["txn_date"].strftime("%d %b %Y")
            if kind == "price_change":
                title = f"Subscription price changed: {charge['description'][:80]}"
                body = (f"{format_inr(facts['previous_amount_minor'])} → {format_inr(facts['amount_minor'])} on {when} "
                        f"({_card_label(card)}).")
            else:
                title = f"Possible duplicate charge: {charge['description'][:80]}"
                body = (f"{format_inr(facts['amount_minor'])} was charged again on {when}, {facts['days_apart']} day(s) "
                        f"after the previous charge ({_card_label(card)}).")
            if await _raise_anomaly(tx, card, subscription["id"], charge, kind, facts, title, body):
                alerts += 1
    return {"subscriptions": found, "alerts": alerts}


async def list_subscriptions(tx: Tx, *, card_id: uuid.UUID | None, status: str | None, limit: int,
                             offset: int) -> dict[str, Any]:
    rows = await tx.fetch_all(
        "SELECT s.*, c.nickname AS card_nickname, c.last4 AS card_last4, count(*) OVER () AS total "
        "FROM card_subscriptions s JOIN cards c ON c.org_id = s.org_id AND c.id = s.card_id "
        "WHERE s.org_id = app.current_org() AND (%(c)s::uuid IS NULL OR s.card_id = %(c)s) "
        "AND (%(st)s::text IS NULL OR s.status = %(st)s) ORDER BY s.status, s.next_expected_on, s.display_name "
        "LIMIT %(limit)s OFFSET %(offset)s", {"c": card_id, "st": status, **common.clamp_page(limit, offset)})
    return common.paged(rows)


async def set_subscription_status(tx: Tx, p: Principal, subscription_id: uuid.UUID, status: str) -> dict[str, Any]:
    row = await tx.fetch_one(
        "UPDATE card_subscriptions SET status = %(s)s, dismissed_by = CASE WHEN %(s)s = 'dismissed' THEN %(u)s END, "
        "dismissed_at = CASE WHEN %(s)s = 'dismissed' THEN now() END WHERE org_id = app.current_org() AND id = %(i)s "
        "RETURNING *", {"s": status, "u": p.user_id, "i": subscription_id})
    if row is None:
        raise NotFound("Subscription not found.")
    await tx.audit("commerce.card_subscription_" + status, "card_subscription", subscription_id,
                   {"merchant": row["merchant_norm"]})
    return row


async def list_alerts(tx: Tx, *, card_id: uuid.UUID | None, status: str | None, kind: str | None, limit: int,
                      offset: int) -> dict[str, Any]:
    rows = await tx.fetch_all(
        "SELECT a.*, c.nickname AS card_nickname, c.last4 AS card_last4, t.description AS transaction_description, "
        "       t.txn_date AS transaction_date, count(*) OVER () AS total "
        "FROM card_alerts a JOIN cards c ON c.org_id = a.org_id AND c.id = a.card_id "
        "LEFT JOIN card_transactions t ON t.org_id = a.org_id AND t.id = a.transaction_id "
        "WHERE a.org_id = app.current_org() AND (%(c)s::uuid IS NULL OR a.card_id = %(c)s) "
        "AND (%(st)s::text IS NULL OR a.status = %(st)s) AND (%(k)s::text IS NULL OR a.kind = %(k)s) "
        "ORDER BY (a.status = 'open') DESC, a.created_at DESC LIMIT %(limit)s OFFSET %(offset)s",
        {"c": card_id, "st": status, "k": kind, **common.clamp_page(limit, offset)})
    return common.paged(rows)


async def resolve_alert(tx: Tx, p: Principal, alert_id: uuid.UUID, note: str | None) -> dict[str, Any]:
    row = await tx.fetch_one(
        "UPDATE card_alerts SET status = 'resolved', resolved_by = %(u)s, resolved_at = now(), resolution_note = %(n)s "
        "WHERE org_id = app.current_org() AND id = %(i)s AND status = 'open' RETURNING *",
        {"u": p.user_id, "n": note, "i": alert_id})
    if row is None:
        exists = await tx.fetch_val("SELECT 1 FROM card_alerts WHERE org_id = app.current_org() AND id = %(i)s",
                                    {"i": alert_id})
        if not exists:
            raise NotFound("Alert not found.")
        raise Conflict("This alert is already resolved.", code="already_resolved")
    await tx.audit("commerce.card_alert_resolved", "card_alert", alert_id, {"kind": row["kind"], "note": note})
    return row
