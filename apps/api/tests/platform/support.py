"""Shared helpers for the platform tests."""

from __future__ import annotations

import uuid
from typing import Any

from koshai.worker import drain

NOTIFY_OWNER = {"id": "tell", "action": "notify", "with": {"to": [{"type": "owner"}], "title": "Something happened"}}


def definition(event: str = "test.thing_happened", steps: list[dict[str, Any]] | None = None, **trigger: Any) -> dict[str, Any]:
    return {"trigger": {"event": event, **trigger}, "steps": steps or [NOTIFY_OWNER]}


async def workflow(actor: Any, defn: dict[str, Any], *, name: str | None = None, enable: bool = True) -> dict[str, Any]:
    created = await actor.ok("post", "/platform/workflows",
                             {"name": name or f"wf {uuid.uuid4().hex[:8]}", "definition": defn}, status=201)
    if enable:
        created = await actor.ok("post", f"/platform/workflows/{created['id']}/enable")
        assert created["status"] == "enabled"
    return created


async def emit(world: Any, org_id: Any, event_type: str, payload: dict[str, Any] | None = None, *, depth: int = 0) -> int:
    async with world.container.db.tenant(org_id, actor_kind="system") as tx:
        return await tx.emit(event_type, payload or {}, depth=depth)


async def run_all(world: Any) -> None:
    await drain(world.container, max_rounds=200)


def runs(world: Any, workflow_id: Any) -> list[tuple[Any, ...]]:
    return world.sql("SELECT id, status, error_code, trigger_event_id FROM platform_workflow_runs WHERE workflow_id = %s "
                     "ORDER BY created_at", (workflow_id,))


def steps(world: Any, run_id: Any) -> dict[str, tuple[Any, ...]]:
    rows = world.sql("SELECT step_id, status, error_code, attempts FROM platform_workflow_steps WHERE run_id = %s",
                     (run_id,))
    return {r[0]: r[1:] for r in rows}
