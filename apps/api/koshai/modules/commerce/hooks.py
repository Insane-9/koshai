"""Commerce background work: jobs, event subscribers, approval handlers and capture consumers.

Importing the service modules registers their ``@approvals.on_approved`` handlers; the worker
process imports this file even when no HTTP router is mounted.
"""

from __future__ import annotations

import uuid
from typing import Any

from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.errors import NotFound
from koshai.core.registry import Event, capture_consumer, on_event, recurring
from koshai.modules.commerce import (  # noqa: F401
    bills,
    cards_hooks,
    common,
    invoices,
    parties,
    payments,
    purchasing,
    voice_notes,
)

capture_consumer("bill")(bills.bill_from_capture)


@on_event("mail.bank_change_detected")
async def freeze_on_bank_change_email(c: Container, tx: Tx, event: Event) -> None:
    """An inbound email asked to change where a vendor is paid: freeze that vendor and open a review task.

    Payload: ``vendor_id?``, ``sender_email``, ``sender_domain``, ``evidence``. Idempotent per event id.
    If the sender cannot be tied to exactly one vendor nothing is frozen, but people who manage vendor
    bank details are alerted so the message is still looked at.
    """
    payload = event.payload
    sender = str(payload.get("sender_email") or "")[:254] or None
    domain = str(payload.get("sender_domain") or "")[:253] or None
    vendor: dict[str, Any] | None = None
    if payload.get("vendor_id"):
        try:
            vendor = await parties.load_party(tx, uuid.UUID(str(payload["vendor_id"])), kind="vendor")
        except (ValueError, NotFound):  # unknown / malformed id: fall back to the sender
            vendor = None
    if vendor is None:
        vendor = await parties.find_vendor(tx, email=sender, domain=domain)
    evidence = {"sender_email": sender, "sender_domain": domain, "evidence": payload.get("evidence"),
                "event_id": event.id}
    if vendor is None:
        await common.security_event(tx, "bank_change_attempt", "high",
                                    {"matched_vendor": False, **parties.sanitize_evidence(evidence)})
        await common.notify(
            tx, permission="commerce.vendors.bank", kind="commerce.bank_change_email_unmatched", severity="critical",
            title="An email asked for a bank-detail change",
            body=f"Sender {sender or domain or 'unknown'} is not a known vendor contact. Do not act on it without "
                 "calling the vendor on a number you already have.", link="/commerce/vendors")
        return
    await parties.freeze_vendor(
        tx, vendor["id"],
        "An email asked to change this vendor's bank details. Verify by phone on a known number before releasing.",
        evidence, kind="bank_change_detected", source_event_id=event.id, severity="critical")


@recurring("commerce.apply_bank_changes", every_minutes=15)
async def apply_bank_changes(c: Container, tx: Tx, payload: dict[str, Any]) -> None:
    await parties.apply_due_bank_changes(tx)


@recurring("commerce.draft_ar_reminders", every_minutes=1440)
async def draft_ar_reminders(c: Container, tx: Tx, payload: dict[str, Any]) -> None:
    await invoices.draft_reminders(tx)
