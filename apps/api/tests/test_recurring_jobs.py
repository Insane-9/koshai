"""Recurring jobs run once in their own interval, not every time the worker looks."""

from __future__ import annotations

import time

from koshai import worker


async def _queued(container, org_id) -> dict[str, int]:
    async with container.db.tenant(org_id, actor_kind="system") as tx:
        return {r["kind"]: r["n"] for r in await tx.fetch_all("SELECT kind, count(*)::int AS n FROM jobs WHERE org_id = app.current_org() GROUP BY kind")}


async def test_a_daily_job_runs_once_a_day(world, container, monkeypatch) -> None:
    founder = await world.founder()
    org_id = founder.org_id
    start = (int(time.time()) // 86400 + 1) * 86400 + 60
    for minute in range(5):
        monkeypatch.setattr(worker.time, "time", lambda m=minute: start + m * 60)
        await worker.schedule_recurring(container)
    queued = await _queued(container, org_id)
    assert queued["audit.nightly"] == 1 and queued["audit.engagements_sweep"] == 1 and queued["platform.fire_schedules"] == 5, queued
    monkeypatch.setattr(worker.time, "time", lambda: start + 86400)
    await worker.schedule_recurring(container)
    assert (await _queued(container, org_id))["audit.nightly"] == 2


async def test_old_marks_are_cleared(world, container, monkeypatch) -> None:
    await world.founder()
    start = int(time.time())
    for minute in range(20):
        monkeypatch.setattr(worker.time, "time", lambda m=minute: start + m * 60)
        await worker.schedule_recurring(container)
    async with container.db.system() as tx:
        orgs = [r["id"] for r in await tx.fetch_all("SELECT app.list_active_org_ids() AS id")]
    for org_id in orgs:
        async with container.db.tenant(org_id, actor_kind="system") as tx:
            assert await tx.fetch_val("SELECT count(*) FROM job_schedule_marks WHERE org_id = app.current_org() AND kind = 'platform.fire_schedules' AND bucket < %(b)s",
                                      {"b": (start + 19 * 60) // 60 - 10}) == 0
