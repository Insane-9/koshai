"""Background worker: durable jobs, event delivery and recurring schedules.

    python -m koshai.worker        # dedicated process (recommended in production)

or in-process with the API (``KOSHAI_RUN_WORKER_IN_PROCESS=true``, the dev default).

Guarantees
* Jobs are claimed with ``FOR UPDATE SKIP LOCKED`` — many workers, no double execution.
* A handler runs in ONE tenant transaction together with the job's completion mark:
  it either happened and is recorded, or neither.
* Failures retry with exponential back-off; after ``max_attempts`` the job is parked as
  ``dead`` for a human to inspect.
* Events are delivered at-least-once: a failing subscriber is retried as a job. Subscribers
  must be idempotent.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import structlog

from koshai.core.container import Container
from koshai.core.registry import JOBS, RECURRING, Event, handlers_for

log = structlog.get_logger("worker")

POLL_SECONDS = 2.0
SCHEDULE_SECONDS = 60.0


def _handler_name(fn: Any) -> str:
    return f"{fn.__module__}.{fn.__qualname__}"


async def _fail(c: Container, job: dict[str, Any], error: str) -> None:
    dead = job["attempts"] >= job["max_attempts"]
    delay = min(3600, 15 * (2 ** max(0, job["attempts"] - 1)))
    async with c.db.tenant(job["org_id"], actor_kind="system") as tx:
        await tx.execute(
            "UPDATE jobs SET status = %(s)s, last_error = %(e)s, locked_at = NULL, "
            "run_at = now() + make_interval(secs => %(d)s), finished_at = CASE WHEN %(dead)s THEN now() END "
            "WHERE id = %(i)s",
            {"s": "dead" if dead else "queued", "e": error[:2000], "d": delay, "dead": dead, "i": job["id"]},
        )
    log.warning("job.failed", kind=job["kind"], job=str(job["id"]), attempts=job["attempts"], dead=dead, error=error[:300])


async def run_job(c: Container, job: dict[str, Any]) -> bool:
    handler = JOBS.get(job["kind"])
    if handler is None:
        await _fail(c, {**job, "attempts": job["max_attempts"]}, f"no handler registered for {job['kind']}")
        return False
    try:
        async with c.db.tenant(job["org_id"], actor_kind="system") as tx:
            await handler(c, tx, dict(job["payload"] or {}))
            await tx.execute("UPDATE jobs SET status = 'done', finished_at = now(), locked_at = NULL WHERE id = %(i)s",
                             {"i": job["id"]})
        return True
    except Exception as exc:
        await _fail(c, job, f"{type(exc).__name__}: {exc}")
        return False


async def deliver_event(c: Container, row: dict[str, Any]) -> None:
    event = Event(row["id"], row["org_id"], row["type"], dict(row["payload"] or {}), row["causation_id"], row["depth"])
    for handler in handlers_for(event.type):
        try:
            async with c.db.tenant(event.org_id, actor_kind="system") as tx:
                await handler(c, tx, event)
        except Exception as exc:
            log.warning("event.handler_failed", type=event.type, handler=_handler_name(handler), error=str(exc)[:300])
            async with c.db.tenant(event.org_id, actor_kind="system") as tx:
                await tx.enqueue("event.redeliver", {"event_id": event.id, "handler": _handler_name(handler)})


async def _redeliver(c: Container, tx: Any, payload: dict[str, Any]) -> None:
    row = await tx.fetch_one("SELECT * FROM events WHERE id = %(i)s", {"i": payload["event_id"]})
    if row is None:
        return
    event = Event(row["id"], row["org_id"], row["type"], dict(row["payload"] or {}), row["causation_id"], row["depth"])
    for handler in handlers_for(event.type):
        if _handler_name(handler) == payload["handler"]:
            await handler(c, tx, event)


JOBS.setdefault("event.redeliver", _redeliver)


async def schedule_recurring(c: Container) -> int:
    """Enqueue each recurring job once per (tenant, interval bucket)."""
    if not RECURRING:
        return 0
    async with c.db.system() as tx:
        org_ids = [r["id"] for r in await tx.fetch_all("SELECT app.list_active_org_ids() AS id")]
    queued = 0
    now = int(time.time())
    for org_id in org_ids:
        async with c.db.tenant(org_id, actor_kind="system") as tx:
            for kind, minutes in RECURRING.items():
                bucket = now // (minutes * 60)
                fresh = await tx.execute(
                    "INSERT INTO job_schedule_marks (org_id, kind, bucket) VALUES (app.current_org(), %(k)s, %(b)s) "
                    "ON CONFLICT DO NOTHING", {"k": kind, "b": bucket})
                if fresh:
                    await tx.enqueue(kind, {"scheduled": True})
                    queued += 1
                    # A bucket counts this job's own intervals. Compared with minutes, a daily job's mark looks
                    # ancient, is deleted at once, and the job runs again every minute.
                    await tx.execute("DELETE FROM job_schedule_marks WHERE org_id = app.current_org() "
                                     "AND kind = %(k)s AND bucket < %(b)s - 10", {"k": kind, "b": bucket})
    return queued


async def drain(c: Container, *, max_rounds: int = 50) -> int:
    """Process everything currently due. Used by tests and by the worker loop."""
    processed = 0
    for _ in range(max_rounds):
        async with c.db.system() as tx:
            events = await tx.fetch_all("SELECT * FROM app.claim_events(100)")
        for row in events:
            await deliver_event(c, row)
        async with c.db.system() as tx:
            jobs = await tx.fetch_all("SELECT * FROM app.claim_jobs(20)")
        for job_row in jobs:
            await run_job(c, job_row)
        processed += len(events) + len(jobs)
        if not events and not jobs:
            break
    return processed


async def run_worker(c: Container) -> None:
    log.info("worker.started", jobs=sorted(JOBS), recurring=dict(RECURRING))
    last_schedule = 0.0
    while True:
        try:
            if time.monotonic() - last_schedule > SCHEDULE_SECONDS:
                last_schedule = time.monotonic()
                await c.spend.refresh()     # a worker of its own must also hear that an operator switched Sarvam off
                await schedule_recurring(c)
            busy = await drain(c, max_rounds=5)
            await asyncio.sleep(0.05 if busy else POLL_SECONDS)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("worker.loop_error")
            await asyncio.sleep(5)


def main() -> None:
    from fastapi import FastAPI

    from koshai.config import get_settings
    from koshai.core.container import build_container
    from koshai.main import _mount_modules  # imports every module's hooks

    async def _run() -> None:
        c = build_container(get_settings())
        _mount_modules(FastAPI())
        await c.db.open()
        try:
            await run_worker(c)
        finally:
            await c.db.close()

    asyncio.run(_run())


if __name__ == "__main__":
    main()
