"""Recurring work for the approval engine."""

from __future__ import annotations

from typing import Any

from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.registry import recurring
from koshai.modules.approvals import engine


@recurring("approvals.escalate_overdue", every_minutes=15)
async def escalate(c: Container, tx: Tx, payload: dict[str, Any]) -> None:
    await engine.escalate_overdue(tx)
