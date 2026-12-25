"""Side-effect imports: approval handlers and run posters for the accounting module.

Loaded by the API (before the router) and by the worker, so an approval decided anywhere —
HTTP request, delegation, escalation job — finds its handler.
"""

from __future__ import annotations

from typing import Any

from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.registry import recurring
from koshai.modules.accounting import cash_plan, close, consolidation, costing, fx, runs

__all__ = ["cash_plan", "close", "consolidation", "costing", "fx", "runs"]

_missing = [kind for kind in runs.KINDS if kind not in runs._POSTERS]
if _missing:  # pragma: no cover - a kind without a poster would strand approved requests
    raise RuntimeError(f"accounting runs without a poster: {_missing}")


@recurring("accounting.cash_warnings", every_minutes=1440)
async def _cash_warnings(c: Container, tx: Tx, payload: dict[str, Any]) -> None:
    await cash_plan.warn(tx)
