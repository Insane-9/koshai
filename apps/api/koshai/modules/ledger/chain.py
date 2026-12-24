"""Independent verifier for the ledger hash chain.

The database computes and checks the chain itself (``app.verify_ledger_chain``). This
module recomputes every hash in Python from raw rows, using nothing from the database but
the stored data. If someone with database superuser rights rewrote history *and* the
verification function, this still catches it.

Canonical form (must match ``app.ledger_canonical`` byte for byte):

    v1|org|seq|entity|YYYY-MM-DD|posted_at_micros|type|sha256(narration)|source_type|source_id|
       reverses|currency|total|created_by|approval_request\\n
    line_no|account|debit|credit|txn_currency|txn_amount|fx_rate_e8|cost_center|project|sku|job|
       quantity_milli|party_type|party_id|sha256(memo)        (one row per line, joined by \\n)

    entry_hash = SHA-256(prev_hash || canonical)
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from koshai.core.db import Tx

GENESIS = bytes(32)
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def _hex(text: str | None) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def _opt(value: Any) -> str:
    return "-" if value is None else str(value)


def _micros(ts: datetime) -> int:
    delta = ts - _EPOCH
    return (delta.days * 86_400 + delta.seconds) * 1_000_000 + delta.microseconds


def canonical(entry: dict[str, Any], lines: list[dict[str, Any]]) -> bytes:
    head = "|".join([
        "v1", str(entry["org_id"]), str(entry["seq"]), str(entry["entity_id"]), entry["entry_date"].isoformat(),
        str(_micros(entry["posted_at"])), entry["entry_type"], _hex(entry["narration"]),
        _opt(entry["source_type"]), _opt(entry["source_id"]), _opt(entry["reverses_entry_id"]),
        str(entry["currency"]), str(entry["total_minor"]), _opt(entry["created_by"]),
        _opt(entry["approval_request_id"]),
    ])
    body = "\n".join(
        "|".join([
            str(line["line_no"]), str(line["account_id"]), str(line["debit_minor"]), str(line["credit_minor"]),
            _opt(line["txn_currency"]), _opt(line["txn_amount_minor"]), _opt(line["fx_rate_e8"]),
            _opt(line["cost_center_id"]), _opt(line["project_id"]), _opt(line["sku_id"]), _opt(line["job_id"]),
            _opt(line["quantity_milli"]), _opt(line["party_type"]), _opt(line["party_id"]), _hex(line["memo"]),
        ])
        for line in sorted(lines, key=lambda x: x["line_no"])
    )
    return f"{head}\n{body}".encode()


@dataclass(frozen=True, slots=True)
class ChainReport:
    ok: bool
    checked: int
    first_bad_seq: int | None
    reason: str | None
    head_hash: str | None

    def as_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "checked": self.checked, "first_bad_seq": self.first_bad_seq,
                "reason": self.reason, "head_hash": self.head_hash}


async def verify(tx: Tx, *, batch: int = 500) -> ChainReport:
    """Walk the whole chain for the current tenant, recomputing every hash in Python."""
    prev = GENESIS
    expected_seq = 1
    checked = 0
    last_seq = 0
    while True:
        entries = await tx.fetch_all(
            "SELECT * FROM journal_entries WHERE org_id = app.current_org() AND seq > %(s)s ORDER BY seq LIMIT %(l)s",
            {"s": last_seq, "l": batch})
        if not entries:
            break
        lines = await tx.fetch_all(
            "SELECT * FROM ledger_lines WHERE org_id = app.current_org() AND entry_id = ANY (%(ids)s)",
            {"ids": [e["id"] for e in entries]})
        by_entry: dict[Any, list[dict[str, Any]]] = {}
        for line in lines:
            by_entry.setdefault(line["entry_id"], []).append(line)
        for entry in entries:
            entry_lines = by_entry.get(entry["id"], [])
            if entry["seq"] != expected_seq:
                return ChainReport(False, checked, expected_seq, "missing or reordered entry", prev.hex())
            if bytes(entry["prev_hash"]) != prev:
                return ChainReport(False, checked, entry["seq"], "previous-hash link broken", prev.hex())
            debit = sum(x["debit_minor"] for x in entry_lines)
            credit = sum(x["credit_minor"] for x in entry_lines)
            if debit != credit or debit != entry["total_minor"]:
                return ChainReport(False, checked, entry["seq"], "entry no longer balances", prev.hex())
            digest = hashlib.sha256(prev + canonical(entry, entry_lines)).digest()
            if entry["entry_hash"] is None or bytes(entry["entry_hash"]) != digest:
                return ChainReport(False, checked, entry["seq"], "content does not match its hash", prev.hex())
            prev = digest
            expected_seq += 1
            checked += 1
            last_seq = entry["seq"]
    head = await tx.fetch_one("SELECT seq, hash FROM chain_heads WHERE org_id = app.current_org() AND chain = 'ledger'")
    if head is not None and (head["seq"] != checked or bytes(head["hash"]) != prev):
        return ChainReport(False, checked, checked + 1, "entries are missing from the end of the chain", prev.hex())
    return ChainReport(True, checked, None, None, prev.hex())
