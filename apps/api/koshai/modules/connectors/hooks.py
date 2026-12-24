"""Connectors background reactions."""

from __future__ import annotations

import uuid
from typing import Any

from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.errors import Conflict
from koshai.core.registry import Event, job, on_event, recurring
from koshai.modules.connectors import razorpay


@on_event("trust.connectors_quarantined")
async def quarantine_connectors(c: Container, tx: Tx, event: Event) -> None:
    """Trust's containment switch: every active connector stops. Idempotent (re-delivery changes nothing)."""
    rows = await tx.fetch_all(
        "UPDATE connectors SET status = 'quarantined' WHERE org_id = app.current_org() AND status = 'active' RETURNING id")
    if rows:
        await tx.audit("connectors.quarantined", "connector", None,
                       {"count": len(rows), "event_id": event.id, "connector_ids": [str(r["id"]) for r in rows]})


@recurring("connectors.razorpay_poll", every_minutes=30)
async def razorpay_poll(c: Container, tx: Tx, payload: dict[str, Any]) -> None:
    rows = await tx.fetch_all(
        "SELECT id FROM connectors WHERE org_id = app.current_org() AND provider = 'razorpay' AND status = 'active' "
        "AND auth_kind IS NOT NULL AND credentials_enc IS NOT NULL")
    for row in rows:
        await tx.enqueue(razorpay.SYNC_JOB, {"connector_id": str(row["id"])}, dedupe_key=str(row["id"]), max_attempts=3)


@job(razorpay.SYNC_JOB)
async def razorpay_sync(c: Container, tx: Tx, payload: dict[str, Any]) -> None:
    connector_id = uuid.UUID(str(payload["connector_id"]))
    assert tx.ctx.org_id is not None
    if not await tx.fetch_val("SELECT pg_try_advisory_xact_lock(hashtextextended(%(k)s, 0))", {"k": f"razorpay:{connector_id}"}):
        return
    try:
        run = await razorpay.sync(c, tx.ctx.org_id, connector_id)
    except Conflict:
        return  # turned off or quarantined since it was queued
    if run["more"]:
        await tx.enqueue(razorpay.SYNC_JOB, payload, dedupe_key=f"{connector_id}:{uuid.uuid4().hex[:8]}",
                         delay_seconds=2, max_attempts=3)
