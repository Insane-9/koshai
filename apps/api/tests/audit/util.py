"""Shared helpers for the audit & trust tests."""

from __future__ import annotations

import uuid
from typing import Any

from tests.helpers import Actor, World, cr, dr


async def drain(world: World) -> None:
    """Deliver every outbox event and run every due job (automated reactions, sweeps)."""
    from koshai.worker import drain as worker_drain

    await worker_drain(world.container)


async def run_audit(actor: Actor, *detectors: str) -> dict[str, Any]:
    body = {"detectors": list(detectors)} if detectors else {}
    return await actor.ok("post", "/audit/runs", body, status=201)


async def findings(actor: Actor, detector: str, **filters: str) -> list[dict[str, Any]]:
    query = "&".join([f"detector={detector}", "limit=200", *(f"{k}={v}" for k, v in filters.items())])
    return (await actor.ok("get", f"/audit/findings?{query}"))["items"]


async def expense(actor: Actor, rupees: int | str, *, narration: str = "Test entry", **extra: Any) -> dict[str, Any]:
    return await actor.journal([dr("office_expense", rupees), cr("bank_primary", rupees)], narration=narration, **extra)


async def tune(actor: Actor, detector: str, **params: Any) -> dict[str, Any]:
    return await actor.ok("patch", f"/audit/detectors/{detector}", {"params": params})


def expire_step_up(world: World, actor: Actor) -> None:
    world.sql("UPDATE sessions SET step_up_at = NULL, mfa_verified_at = now() - interval '1 hour' WHERE user_id = %s",
              (actor.user_id,))


def live_sessions(world: World, user_id: uuid.UUID | None) -> int:
    return int(world.sql("SELECT count(*) FROM sessions WHERE user_id = %s AND revoked_at IS NULL", (user_id,))[0][0])


def org_status(world: World, actor: Actor) -> str:
    return str(world.sql("SELECT status FROM organizations WHERE id = %s", (actor.org_id,))[0][0])
