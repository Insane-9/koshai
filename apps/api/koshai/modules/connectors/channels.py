"""Payment channels: any gateway, UPI app, wallet or bank account, and the one list of what they report.

A channel needs only a name, a type and the ledger account its money sits in. Transactions arrive through a
provider's API (Razorpay), a signed webhook, or an uploaded statement, and always land in ``channel_items``.

Reporting is not bookkeeping. An item reaches the ledger only when a person records it, through the same
approval route as everything else. The one exception was there before: a gateway payment that names its KoshAI
invoice goes to ``commerce.record_receipt``. Every route uses the provider's own id as the idempotency key,
so the same money cannot be recorded twice.
"""

from __future__ import annotations

import hashlib
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from koshai.core import filesafety
from koshai.core.container import Container
from koshai.core.db import J, Tx
from koshai.core.deps import Principal
from koshai.core.errors import Conflict, Forbidden, Invalid, NotFound
from koshai.core.money import format_inr
from koshai.modules.commerce import common, payments
from koshai.modules.commerce import statements as st
from koshai.modules.connectors import service
from koshai.modules.ledger import service as ledger
from koshai.modules.ledger.service import JournalBuilder

IST = timezone(timedelta(hours=5, minutes=30))
ItemKind = Literal["payment", "debit", "refund", "settlement"]
MIN_UTR = 8

_ITEM = ("i.id, i.connector_id, c.display_name AS channel, c.provider, i.kind, i.external_id, i.source, i.status, i.final, "
         "i.amount_minor, i.fee_minor, i.tax_minor, i.currency, i.method, i.reference, i.parent_ref, i.settlement_ref, "
         "i.utr, i.occurred_at, i.payment_id, i.proposal_id, i.ignored_at")
# A rejected receipt or journal frees the item, so it can be recorded again.
_STATE = ("CASE WHEN i.ignored_at IS NOT NULL THEN 'ignored' "
          "WHEN p.status = 'posted' OR jp.status = 'posted' THEN 'recorded' "
          "WHEN p.status IN ('submitted', 'pending_submission') OR jp.status = 'pending' THEN 'awaiting_approval' "
          "WHEN NOT i.final THEN 'not_final' ELSE 'to_review' END")
_FROM = ("FROM channel_items i JOIN connectors c ON c.org_id = i.org_id AND c.id = i.connector_id "
         "LEFT JOIN payments p ON p.org_id = i.org_id AND p.id = i.payment_id "
         "LEFT JOIN journal_proposals jp ON jp.org_id = i.org_id AND jp.id = i.proposal_id ")


@dataclass(slots=True)
class Item:
    kind: ItemKind
    external_id: str
    status: str
    final: bool
    amount_minor: int
    occurred_at: datetime
    fee_minor: int = 0
    tax_minor: int = 0
    currency: str = "INR"
    method: str | None = None
    reference: str | None = None
    parent_ref: str | None = None
    settlement_ref: str | None = None
    utr: str | None = None


class ChannelIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    type: Literal["gateway", "upi", "wallet", "bank"] = "gateway"
    account: str | None = Field(default=None, max_length=64, description="Ledger account: id, system_key or code")


class RecordIn(BaseModel):
    """Either a customer receipt (``invoice_id`` or ``customer_id``) or an entry against ``account``."""

    invoice_id: uuid.UUID | None = None
    customer_id: uuid.UUID | None = None
    account: str | None = Field(default=None, max_length=64)

    @model_validator(mode="after")
    def _one(self) -> RecordIn:
        if (self.account is not None) == (self.invoice_id is not None or self.customer_id is not None):
            raise ValueError("choose a customer or invoice, or an account")
        return self


class ItemPatch(BaseModel):
    ignored: bool


# ---------------------------------------------------------------------------------------
# Channels
# ---------------------------------------------------------------------------------------
async def create_channel(c: Container, tx: Tx, p: Principal, body: ChannelIn) -> dict[str, Any]:
    name = body.name.strip()
    if not name:
        raise Invalid("Give the channel a name.", code="name_required")
    common_ref = "bank_primary" if body.type == "bank" else "gateway_clearing"
    account = await common.require_account(tx, body.account or common_ref, types=("asset", "liability"),
                                           what="channel account")
    if await tx.fetch_val("SELECT 1 FROM connectors WHERE org_id = app.current_org() AND provider = 'channel' "
                          "AND lower(display_name) = lower(%(n)s)", {"n": name}):
        raise Conflict(f"“{name}” is already added.", code="channel_exists")
    out = await service.create_connector(c, tx, p, service.ConnectorIn(
        provider="channel", display_name=name, config={"type": body.type}))
    await tx.execute("UPDATE connectors SET account_id = %(a)s WHERE org_id = app.current_org() AND id = %(i)s",
                     {"a": account["id"], "i": out["id"]})
    return {**out, "account_id": account["id"]}


async def upsert(tx: Tx, connector_id: uuid.UUID, source: str, item: Item) -> dict[str, Any]:
    """Add an item, or move it forward. News that is older than what is known changes nothing.

    A gateway's ids are unique across its accounts, so when one account is connected twice (by login and by key)
    both connections move the same item instead of listing the money twice."""
    if source != "statement":
        connector_id = await tx.fetch_val(
            "SELECT i.connector_id FROM channel_items i JOIN connectors c ON c.org_id = i.org_id AND c.id = i.connector_id "
            "JOIN connectors mine ON mine.org_id = i.org_id AND mine.id = %(c)s AND mine.provider = c.provider "
            "WHERE i.org_id = app.current_org() AND i.kind = %(k)s AND i.external_id = %(x)s "
            "AND c.provider IN ('razorpay', 'stripe') AND i.source <> 'statement' ORDER BY i.created_at LIMIT 1",
            {"c": connector_id, "k": item.kind, "x": item.external_id[:200]}) or connector_id
    row = await tx.fetch_one(
        "INSERT INTO channel_items (org_id, connector_id, kind, external_id, source, status, final, amount_minor, fee_minor, "
        " tax_minor, currency, method, reference, parent_ref, settlement_ref, utr, occurred_at) "
        "VALUES (app.current_org(), %(c)s, %(k)s, %(x)s, %(src)s, %(st)s, %(f)s, %(a)s, %(fee)s, %(tax)s, %(cur)s, %(m)s, "
        " %(ref)s, %(pr)s, %(sr)s, %(utr)s, %(at)s) "
        "ON CONFLICT (org_id, connector_id, kind, external_id) DO UPDATE SET "
        " status = EXCLUDED.status, final = EXCLUDED.final, amount_minor = EXCLUDED.amount_minor, "
        " fee_minor = greatest(channel_items.fee_minor, EXCLUDED.fee_minor), "
        " tax_minor = greatest(channel_items.tax_minor, EXCLUDED.tax_minor), "
        " method = coalesce(EXCLUDED.method, channel_items.method), "
        " reference = coalesce(EXCLUDED.reference, channel_items.reference), "
        " settlement_ref = coalesce(EXCLUDED.settlement_ref, channel_items.settlement_ref), "
        " utr = coalesce(EXCLUDED.utr, channel_items.utr) "
        "WHERE EXCLUDED.final OR NOT channel_items.final "
        "RETURNING id, payment_id, (xmax = 0) AS created",
        {"c": connector_id, "k": item.kind, "x": item.external_id[:200], "src": source, "st": item.status[:40],
         "f": item.final, "a": item.amount_minor, "fee": item.fee_minor, "tax": item.tax_minor, "cur": item.currency,
         "m": item.method[:40] if item.method else None,
         "ref": st.clean_text(common.scrub_card_numbers(item.reference), 300) or None if item.reference else None,
         "pr": item.parent_ref, "sr": item.settlement_ref, "utr": item.utr[:60] if item.utr else None, "at": item.occurred_at})
    if row is None:
        row = await tx.fetch_one(
            "SELECT id, payment_id, false AS created FROM channel_items WHERE org_id = app.current_org() "
            "AND connector_id = %(c)s AND kind = %(k)s AND external_id = %(x)s",
            {"c": connector_id, "k": item.kind, "x": item.external_id[:200]})
    assert row is not None
    return row


async def link_payment(tx: Tx, item_id: uuid.UUID, payment_id: Any) -> None:
    await tx.execute("UPDATE channel_items SET payment_id = %(p)s WHERE org_id = app.current_org() AND id = %(i)s",
                     {"p": payment_id, "i": item_id})


# ---------------------------------------------------------------------------------------
# Statements
# ---------------------------------------------------------------------------------------
async def import_statement(c: Container, tx: Tx, p: Principal, connector_id: uuid.UUID, *, data: bytes,
                           filename: str | None, mapping: st.CsvMapping | None = None) -> dict[str, Any]:
    """Read a CSV export of any channel. Importing the same or an overlapping file adds nothing twice."""
    conn = await service.load(tx, connector_id, lock=True)
    if conn["provider"] not in ("channel", "custom_webhook", "razorpay", "stripe"):
        raise Invalid("This connection does not take statements.", code="statement_not_supported")
    if conn["status"] == "disabled":
        raise Conflict("This channel is turned off.", code="connector_disabled")
    if not data:
        raise st.StatementError("The file is empty.", code="statement_empty")
    if len(data) > c.settings.max_upload_mb * 1024 * 1024:
        raise st.StatementError(f"Statements are limited to {c.settings.max_upload_mb} MB.", code="statement_too_large")
    if filesafety.sniff(data) not in ("text/plain", "text/csv"):
        raise st.StatementError("Upload the statement as a CSV file.", code="statement_type_unsupported")
    chosen = mapping or (st.CsvMapping.model_validate(conn["csv_mapping"]) if conn["csv_mapping"] else None)
    rows, used = st.parse_csv(data, chosen)
    if chosen is None and used.amount and not used.direction:
        # One plain amount column: on a payment channel a positive amount is money received.
        rows, used = st.parse_csv(data, used.model_copy(update={"charges_are": "negative"}))
    seen: dict[tuple[Any, ...], int] = {}
    new = 0
    for row in rows:
        key = (row.txn_date.isoformat(), row.amount_minor, re.sub(r"\s+", " ", row.description).strip().upper(),
               (row.reference or "").upper())
        ordinal = seen.get(key, 0)
        seen[key] = ordinal + 1
        digest = hashlib.sha256("|".join(map(str, (*key, ordinal))).encode()).hexdigest()
        reference = f"{row.description} · {row.reference}" if row.reference else row.description
        saved = await upsert(tx, connector_id, "statement", Item(
            kind="debit" if row.amount_minor > 0 else "payment", external_id=f"stmt:{digest}", status="settled", final=True,
            amount_minor=abs(row.amount_minor), reference=reference, utr=row.reference,
            occurred_at=datetime.combine(row.txn_date, time(12), IST)))
        new += bool(saved["created"])
    await tx.execute("UPDATE connectors SET csv_mapping = %(m)s, last_sync_at = now(), last_error = NULL "
                     "WHERE org_id = app.current_org() AND id = %(i)s",
                     {"m": J(used.model_dump(mode="json")), "i": connector_id})
    await tx.audit("connectors.statement_imported", "connector", connector_id, {"rows": len(rows), "new": new})
    return {"rows": len(rows), "new": new, "duplicates": len(rows) - new,
            "period_start": min(r.txn_date for r in rows), "period_end": max(r.txn_date for r in rows)}


# ---------------------------------------------------------------------------------------
# The list, and recording an item in the books
# ---------------------------------------------------------------------------------------
async def list_items(tx: Tx, *, connector_id: uuid.UUID | None = None, state: str | None = None, kind: str | None = None,
                     limit: int = 50, offset: int = 0) -> dict[str, Any]:
    rows = await tx.fetch_all(
        f"SELECT * , count(*) OVER () AS total FROM (SELECT {_ITEM}, {_STATE} AS state {_FROM} "  # noqa: S608 - constant SQL
        "WHERE i.org_id = app.current_org() AND (%(c)s::uuid IS NULL OR i.connector_id = %(c)s) "
        "AND (%(k)s::text IS NULL OR i.kind = %(k)s)) x WHERE (%(s)s::text IS NULL OR x.state = %(s)s) "
        "ORDER BY occurred_at DESC, id LIMIT %(l)s OFFSET %(o)s",
        {"c": connector_id, "k": kind, "s": state, "l": max(1, min(limit, 200)), "o": max(0, offset)})
    return common.paged(rows)


async def totals(tx: Tx) -> dict[str, Any]:
    """Per channel: how many items wait for a person, and what came in and went out in the last 30 days."""
    rows = await tx.fetch_all(
        "SELECT connector_id, count(*) FILTER (WHERE state = 'to_review') AS to_review, "  # noqa: S608 - constant SQL
        " coalesce(sum(amount_minor) FILTER (WHERE kind = 'payment' AND final AND currency = 'INR' AND recent), 0)::bigint AS in_minor, "
        " coalesce(sum(amount_minor) FILTER (WHERE kind IN ('debit', 'refund') AND final AND currency = 'INR' AND recent), 0)::bigint AS out_minor "
        f"FROM (SELECT i.*, {_STATE} AS state, i.occurred_at > now() - interval '30 days' AS recent {_FROM} "
        "WHERE i.org_id = app.current_org()) x GROUP BY connector_id")
    return {"items": rows, "to_review": sum(r["to_review"] for r in rows)}


async def get_item(tx: Tx, item_id: uuid.UUID, *, lock: bool = False) -> dict[str, Any]:
    if lock:
        await tx.fetch_val("SELECT 1 FROM channel_items WHERE org_id = app.current_org() AND id = %(i)s FOR UPDATE",
                           {"i": item_id})
    row = await tx.fetch_one(
        f"SELECT {_ITEM}, c.account_id, {_STATE} AS state {_FROM} "
        "WHERE i.org_id = app.current_org() AND i.id = %(i)s", {"i": item_id})
    if row is None:
        raise NotFound("Transaction not found.")
    return row


async def patch_item(tx: Tx, p: Principal, item_id: uuid.UUID, body: ItemPatch) -> dict[str, Any]:
    item = await get_item(tx, item_id, lock=True)
    if item["state"] in ("recorded", "awaiting_approval"):
        raise Conflict("This transaction is already in the books or waiting for approval.", code="item_recorded")
    await tx.execute("UPDATE channel_items SET ignored_at = CASE WHEN %(g)s THEN now() END "
                     "WHERE org_id = app.current_org() AND id = %(i)s", {"g": body.ignored, "i": item_id})
    await tx.audit("connectors.item_ignored" if body.ignored else "connectors.item_restored", "channel_item", item_id, {})
    return await get_item(tx, item_id)


async def _twin(tx: Tx, item: dict[str, Any]) -> str | None:
    """The same bank transfer seen from the other side: a gateway settlement and the bank's line for it,
    or one gateway payment listed under two connections."""
    found = await tx.fetch_one(
        "SELECT c.display_name AS channel "
        f"{_FROM} WHERE i.org_id = app.current_org() AND i.id <> %(i)s AND i.connector_id <> %(c)s "
        "AND i.amount_minor = %(a)s AND i.ignored_at IS NULL "
        "AND (p.status IN ('submitted', 'posted', 'pending_submission') OR jp.status IN ('pending', 'posted')) "
        "AND ((c.provider = %(p)s AND c.provider IN ('razorpay', 'stripe') AND i.kind = %(k)s AND i.external_id = %(x)s) "
        " OR (length(i.utr) >= %(n)s AND (i.utr = %(u)s OR position(i.utr IN coalesce(%(r)s, '')) > 0)) "
        " OR (length(%(u)s::text) >= %(n)s AND position(%(u)s::text IN coalesce(i.reference, '')) > 0)) LIMIT 1",
        {"i": item["id"], "c": item["connector_id"], "a": item["amount_minor"], "u": item["utr"], "r": item["reference"],
         "n": MIN_UTR, "p": item["provider"], "k": item["kind"], "x": item["external_id"]})
    return found["channel"] if found else None


async def record(tx: Tx, p: Principal, item_id: uuid.UUID, body: RecordIn) -> dict[str, Any]:
    item = await get_item(tx, item_id, lock=True)
    if item["state"] != "to_review":
        reason = {"recorded": "It is already in the books.", "awaiting_approval": "It is already waiting for approval.",
                  "not_final": "The money has not moved yet.", "ignored": "Restore it first."}[item["state"]]
        raise Conflict(reason, code="item_not_recordable")
    if item["currency"] != "INR":
        raise Conflict("Record foreign-currency payments under Receivables, with the day's exchange rate.",
                       code="foreign_currency_needs_rate")
    twin = await _twin(tx, item)
    if twin:
        raise Conflict(f"The same transfer is already recorded from {twin}. Ignore this one instead.", code="same_transfer")
    channel_account = str(item["account_id"]) if item["account_id"] else "gateway_clearing"
    on = item["occurred_at"].astimezone(IST).date()

    if body.account is None:
        if not p.can("commerce.payments.manage"):
            raise Forbidden("Your role does not allow recording receipts.")
        if item["kind"] != "payment":
            raise Invalid("Only money received can go to a customer or invoice.", code="not_a_receipt")
        # The same key as the provider's webhook uses, so the two can never both post. A rejected receipt gets a new one.
        base = (f"{item['provider']}:payment:{item['external_id']}" if item["provider"] in ("razorpay", "stripe")
                else f"channel:{item['connector_id']}:{item['external_id']}")
        key = f"{base}:again:{item['payment_id']}" if item["payment_id"] else base
        payment = await payments.record_receipt(
            tx, idempotency_key=key[:200], amount_minor=item["amount_minor"], received_on=on, customer_id=body.customer_id,
            invoice_id=body.invoice_id, currency="INR", fee_minor=min(item["fee_minor"], max(0, item["amount_minor"] - 1)),
            reference=(item["utr"] or item["external_id"])[:100], method="gateway", account=channel_account, principal=p)
        await link_payment(tx, item_id, payment["id"])
        await tx.audit("connectors.item_recorded", "channel_item", item_id, {"payment_id": str(payment["id"])})
        return await get_item(tx, item_id)

    if not p.can("ledger.journal.create"):
        raise Forbidden("Your role does not allow journal entries.")
    other = await common.require_account(tx, body.account)
    own = await common.require_account(tx, channel_account)
    if other["id"] == own["id"]:
        raise Invalid("Choose a different account: this is the channel's own account.", code="same_account")
    words = {"payment": "received in", "debit": "paid from", "refund": "refunded from", "settlement": "settled by"}[item["kind"]]
    note = f" · {item['reference']}" if item["reference"] else ""
    jb = JournalBuilder(entry_date=on, narration=f"{format_inr(item['amount_minor'])} {words} {item['channel']}{note}"[:400],
                        source_type="channel_item", source_id=item_id,
                        idempotency_key=f"channel-item:{item_id}:{item['proposal_id'] or 'first'}")
    amount, fee = item["amount_minor"], item["fee_minor"]
    if item["kind"] == "payment":
        fee = min(fee, amount)
        jb.debit(own["id"], amount - fee).debit("gateway_fees", fee).credit(other["id"], amount)
    else:
        # A settlement amount is already net: its fees were taken payment by payment.
        jb.debit(other["id"], amount).credit(own["id"], amount)
    proposal = await ledger.propose_journal(tx, p, jb.build())
    await tx.execute("UPDATE channel_items SET proposal_id = %(p)s WHERE org_id = app.current_org() AND id = %(i)s",
                     {"p": proposal["id"], "i": item_id})
    await tx.audit("connectors.item_recorded", "channel_item", item_id, {"proposal_id": str(proposal["id"])})
    return await get_item(tx, item_id)


def from_epoch(value: Any) -> datetime:
    return datetime.fromtimestamp(int(value), tz=UTC) if isinstance(value, int) and value > 0 else datetime.now(UTC)
