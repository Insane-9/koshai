"""Platform wiring: jobs, event subscribers and recurring housekeeping.

* every outbox event → :func:`engine.start_runs` (one idempotent run per matching enabled
  workflow) and :func:`plugins.fan_out_event` (one signed delivery per subscribed plugin);
* ``platform.run_workflow`` → :func:`engine.execute_run`;
* ``platform.deliver_webhook`` → :func:`plugins.deliver`;
* ``trust.connectors_quarantined`` → every plugin is suspended (keys revoked, deliveries stop);
* schedules, lost wake-ups / deferred runs and overdue deliveries are swept on a timer.

The two ``*`` subscribers are separate handlers so the worker retries each on its own: a
failure to start runs never re-sends webhooks and vice versa. Both are idempotent.
"""

from __future__ import annotations

import uuid
from typing import Any

from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.registry import Event, job, on_event, recurring
from koshai.modules.platform import engine, plugins
from koshai.modules.platform.catalogue import QUARANTINE_EVENT, SCHEDULE_EVENT

SCHEDULE_JOB = "platform.fire_schedules"
RESUME_JOB = "platform.resume_open_runs"
REQUEUE_JOB = "platform.requeue_deliveries"


@job(engine.RUN_JOB)
async def run_workflow(c: Container, tx: Tx, payload: dict[str, Any]) -> None:
    await engine.execute_run(c, tx, uuid.UUID(str(payload["run_id"])))


@job(plugins.DELIVER_JOB)
async def deliver_webhook(c: Container, tx: Tx, payload: dict[str, Any]) -> None:
    assert tx.ctx.org_id is not None
    await plugins.deliver(c, tx.ctx.org_id, uuid.UUID(str(payload["delivery_id"])))


@on_event("*")
async def start_workflow_runs(c: Container, tx: Tx, event: Event) -> None:
    if event.type == SCHEDULE_EVENT and not event.payload.get("workflow_id"):
        return  # a schedule carrier always names its workflow; anything else is not ours to run
    await engine.start_runs(tx, event)


@on_event("*")
async def fan_out_to_plugins(c: Container, tx: Tx, event: Event) -> None:
    # plugin_scope_for_event() returns None for internal carriers (schedule_fired) and for event
    # families plugins may never see, so fan_out_event() is a no-op for those.
    await plugins.fan_out_event(tx, event.id, event.type, event.payload)


@on_event(QUARANTINE_EVENT)
async def suspend_plugins_on_quarantine(c: Container, tx: Tx, event: Event) -> None:
    await plugins.suspend_all(c, tx, "connectors_quarantined: the workspace quarantined its integrations")


@recurring(SCHEDULE_JOB, every_minutes=1)
async def fire_schedules(c: Container, tx: Tx, payload: dict[str, Any]) -> None:
    await engine.fire_schedules(tx)


@recurring(RESUME_JOB, every_minutes=5)
async def resume_open_runs(c: Container, tx: Tx, payload: dict[str, Any]) -> None:
    await engine.resume_open_runs(tx)


@recurring(REQUEUE_JOB, every_minutes=5)
async def requeue_deliveries(c: Container, tx: Tx, payload: dict[str, Any]) -> None:
    await plugins.requeue_due(tx)
