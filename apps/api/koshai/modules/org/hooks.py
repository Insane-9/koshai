"""Recurring work for the org module."""

from __future__ import annotations

from typing import Any

from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.registry import recurring
from koshai.modules.org import service


@recurring("org.sweep_expired_access", every_minutes=15)
async def sweep_expired_access(c: Container, tx: Tx, payload: dict[str, Any]) -> None:
    """Time-boxed access that has run out (auditors, contractors) stops working by itself — the
    membership is simply no longer honoured. What does not happen by itself is the hand-over of
    approvals that were waiting on that person; do it here. Idempotent: once re-routed, the
    person is on no live step and the next run finds nothing."""
    expired = await tx.fetch_all(
        "SELECT m.user_id FROM memberships m WHERE m.org_id = app.current_org() AND m.status = 'active' "
        "AND m.expires_at IS NOT NULL AND m.expires_at <= now() "
        "AND EXISTS (SELECT 1 FROM approval_steps s WHERE s.org_id = m.org_id AND s.status = 'active' "
        "             AND m.user_id = ANY (s.approver_ids))")
    for row in expired:
        await service.drop_proxy_if_unfit(tx, row["user_id"])
        rerouted = await service.reroute_approvals(tx, row["user_id"])
        await tx.audit("org.member_access_expired", "member", row["user_id"], {"approvals_rerouted": rerouted})
