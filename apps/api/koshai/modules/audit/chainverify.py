"""Independent verifier for the audit-log hash chain.

``app.verify_audit_chain()`` checks the chain inside PostgreSQL. This module recomputes every
hash in Python from the stored rows, so a rewrite of history that also replaced the database
function is still caught. Canonical form (must match ``app.audit_canonical`` byte for byte):

    org|seq|at_micros|actor_or_-|actor_kind|action|subject_type_or_-|subject_id_or_-|sha256(detail::text)

    hash = SHA-256(prev_hash || canonical)
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from koshai.core.db import Tx

GENESIS = bytes(32)
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def _micros(ts: datetime) -> int:
    delta = ts - _EPOCH
    return (delta.days * 86_400 + delta.seconds) * 1_000_000 + delta.microseconds


def _opt(value: Any) -> str:
    return "-" if value is None else str(value)


def canonical(row: dict[str, Any]) -> bytes:
    detail_hash = hashlib.sha256(row["detail_text"].encode("utf-8")).hexdigest()
    return "|".join([
        str(row["org_id"]), str(row["seq"]), str(_micros(row["at"])), _opt(row["actor_user_id"]),
        row["actor_kind"], row["action"], _opt(row["subject_type"]), _opt(row["subject_id"]), detail_hash,
    ]).encode("utf-8")


@dataclass(frozen=True, slots=True)
class AuditChainReport:
    ok: bool
    checked: int
    first_bad_seq: int | None
    reason: str | None
    head_hash: str | None

    def as_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "checked": self.checked, "first_bad_seq": self.first_bad_seq,
                "reason": self.reason, "head_hash": self.head_hash}


async def verify(tx: Tx, *, batch: int = 2000) -> AuditChainReport:
    """Walk the whole audit chain of the current tenant, recomputing every hash in Python."""
    prev = GENESIS
    expected_seq = 1
    checked = 0
    last_seq = 0
    while True:
        rows = await tx.fetch_all(
            "SELECT org_id, seq, at, actor_user_id, actor_kind, action, subject_type, subject_id, "
            "       detail::text AS detail_text, prev_hash, hash "
            "FROM audit_log WHERE org_id = app.current_org() AND seq > %(s)s ORDER BY seq LIMIT %(l)s",
            {"s": last_seq, "l": batch})
        if not rows:
            break
        for row in rows:
            if row["seq"] != expected_seq:
                return AuditChainReport(False, checked, expected_seq, "missing or reordered record", prev.hex())
            if bytes(row["prev_hash"]) != prev:
                return AuditChainReport(False, checked, row["seq"], "previous-hash link broken", prev.hex())
            digest = hashlib.sha256(prev + canonical(row)).digest()
            if bytes(row["hash"]) != digest:
                return AuditChainReport(False, checked, row["seq"], "content does not match its hash", prev.hex())
            prev = digest
            expected_seq += 1
            checked += 1
            last_seq = row["seq"]
    head = await tx.fetch_one("SELECT seq, hash FROM chain_heads WHERE org_id = app.current_org() AND chain = 'audit'")
    if head is not None and (head["seq"] != checked or bytes(head["hash"]) != prev):
        return AuditChainReport(False, checked, checked + 1, "records are missing from the end of the chain",
                                prev.hex())
    return AuditChainReport(True, checked, None, None, prev.hex())
