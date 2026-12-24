"""Recurring work for contracts."""

from __future__ import annotations

from typing import Any

from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.registry import recurring
from koshai.modules.contracts import service


@recurring("contracts.expire_due", every_minutes=15)
async def expire_due(c: Container, tx: Tx, payload: dict[str, Any]) -> None:
    """Close signing links that passed their expiry date and tell the sender."""
    await service.expire_due(tx)
