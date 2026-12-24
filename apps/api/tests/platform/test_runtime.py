"""Workflow execution through the real worker: idempotency, timeouts, retries, depth cap,
fail-closed permissions and frozen workspaces."""

from __future__ import annotations

import asyncio

import pytest

from koshai.core.registry import Event
from koshai.modules.platform import actions, engine, hooks
from tests.platform.support import NOTIFY_OWNER, definition, emit, run_all, runs, steps, workflow

TAG = {"id": "tag", "action": "add_tag",
       "with": {"subject_type": "thing", "subject_id": "{{ event.payload.thing_id }}", "tag": "seen"}}
AFTER_TAG = {**NOTIFY_OWNER, "id": "tell", "needs": ["tag"]}


def _notifications(world, org_id, title="Something happened") -> int:
    return world.sql("SELECT count(*) FROM notifications WHERE org_id = %s AND title = %s", (org_id, title))[0][0]


async def test_an_event_delivered_twice_creates_exactly_one_run(world):
    founder = await world.founder()
    wf = await workflow(founder, definition())
    event_id = await emit(world, founder.org_id, "test.thing_happened", {"thing_id": "t-1"})
    await run_all(world)
    # The worker's at-least-once delivery may hand the same event over again.
    row = world.sql("SELECT id, org_id, type, payload, causation_id, depth FROM events WHERE id = %s", (event_id,))[0]
    event = Event(*row)
    async with world.container.db.tenant(founder.org_id, actor_kind="system") as tx:
        await hooks.start_workflow_runs(world.container, tx, event)
        await hooks.start_workflow_runs(world.container, tx, event)
    await run_all(world)
    assert [(r[1], r[3]) for r in runs(world, wf["id"])] == [("succeeded", event_id)]
    assert _notifications(world, founder.org_id) == 1
    detail = await founder.ok("get", f"/platform/runs/{runs(world, wf['id'])[0][0]}")
    assert detail["status"] == "succeeded" and detail["steps"][0]["status"] == "succeeded"
    listed = await founder.ok("get", f"/platform/workflows/{wf['id']}/runs")
    assert listed["total"] == 1


async def test_a_step_timeout_times_the_run_out_and_skips_later_steps(world, monkeypatch):
    founder = await world.founder()

    async def hang(ctx, params):
        await asyncio.sleep(5)
        raise AssertionError("unreachable")

    monkeypatch.setitem(actions.EXECUTORS, "add_tag", hang)
    defn = {**definition(steps=[TAG, AFTER_TAG]), "limits": {"step_timeout_seconds": 1}}
    wf = await workflow(founder, defn)
    await emit(world, founder.org_id, "test.thing_happened", {"thing_id": "t-2"})
    await run_all(world)
    [(run_id, status, code, _)] = runs(world, wf["id"])
    assert (status, code) == ("timed_out", "step_timeout")
    assert steps(world, run_id) == {"tag": ("timed_out", "step_timeout", 1), "tell": ("skipped", "run_ended", 0)}
    assert _notifications(world, founder.org_id) == 0


async def test_a_transient_failure_is_retried_and_then_succeeds(world, monkeypatch):
    founder = await world.founder()
    real = actions.EXECUTORS["add_tag"]
    calls = {"n": 0}

    async def flaky(ctx, params):
        calls["n"] += 1
        if calls["n"] == 1:
            raise actions.TransientError("upstream busy")
        return await real(ctx, params)

    monkeypatch.setitem(actions.EXECUTORS, "add_tag", flaky)
    wf = await workflow(founder, definition(steps=[TAG, AFTER_TAG]))
    await emit(world, founder.org_id, "test.thing_happened", {"thing_id": "t-3"})
    await run_all(world)
    [(run_id, status, _, _)] = runs(world, wf["id"])
    assert status == "waiting" and steps(world, run_id)["tag"][:2] == ("retrying", "TransientError")
    # Fast-forward the back-off instead of sleeping through it.
    world.sql("UPDATE platform_workflow_steps SET resume_at = now() - interval '1 second' WHERE run_id = %s", (run_id,))
    world.sql("UPDATE jobs SET run_at = now() WHERE org_id = %s AND kind = %s AND status = 'queued'",
              (founder.org_id, engine.RUN_JOB))
    await run_all(world)
    assert runs(world, wf["id"])[0][1] == "succeeded"
    assert steps(world, run_id) == {"tag": ("succeeded", None, 2), "tell": ("succeeded", None, 1)}
    assert calls["n"] == 2 and _notifications(world, founder.org_id) == 1
    tags = await founder.ok("get", "/platform/annotations", params={"subject_type": "thing"})
    assert [(a["subject_id"], a["key"]) for a in tags["items"]] == [("t-3", "seen")]


async def test_the_event_depth_cap_stops_a_runaway_chain_cleanly(world):
    founder = await world.founder()
    wf = await workflow(founder, definition(steps=[TAG]))
    await emit(world, founder.org_id, "test.thing_happened", {"thing_id": "deep"}, depth=8)
    await emit(world, founder.org_id, "test.thing_happened", {"thing_id": "almost"}, depth=7)
    await run_all(world)
    by_depth = {r[0]: r for r in world.sql(
        "SELECT event_depth, status, error_code FROM platform_workflow_runs WHERE workflow_id = %s", (wf["id"],))}
    assert by_depth[8][1:] == ("stopped", "event_depth_exceeded")
    assert by_depth[7][1:] == ("succeeded", None)
    # The depth-7 run emitted its own event at depth 8 — the ceiling, not beyond it.
    emitted = world.sql("SELECT depth FROM events WHERE org_id = %s AND type = 'platform.tag_added'", (founder.org_id,))
    assert emitted == [(8,)]
    stopped = world.sql("SELECT count(*) FROM notifications WHERE org_id = %s AND kind = 'workflow.stopped'",
                        (founder.org_id,))
    assert stopped[0][0] == 1
    assert world.sql("SELECT count(*) FROM platform_workflow_steps s JOIN platform_workflow_runs r ON r.id = s.run_id "
                     "WHERE r.workflow_id = %s AND r.event_depth = 8", (wf["id"],))[0][0] == 0


@pytest.mark.security
async def test_owner_losing_the_permission_fails_the_run_closed(world):
    founder = await world.founder()
    cfo = await world.member(founder, "finance_manager", "Meera CFO")
    wf = await workflow(cfo, definition(steps=[TAG]))
    world.sql("UPDATE memberships SET role_id = (SELECT id FROM roles WHERE org_id = %s AND key = 'accountant') "
              "WHERE org_id = %s AND user_id = %s", (founder.org_id, founder.org_id, cfo.user_id))
    await emit(world, founder.org_id, "test.thing_happened", {"thing_id": "t-4"})
    await run_all(world)
    [(run_id, status, code, _)] = runs(world, wf["id"])
    assert (status, code) == ("failed", "owner_unavailable")
    assert steps(world, run_id) == {}  # nothing ran
    assert world.sql("SELECT count(*) FROM platform_annotations WHERE org_id = %s", (founder.org_id,))[0][0] == 0


@pytest.mark.security
async def test_owner_losing_an_action_permission_fails_that_step_closed(world):
    founder = await world.founder()
    cfo = await world.member(founder, "finance_manager", "Meera CFO")
    reminder = {"id": "remind", "action": "request_approval_reminder", "with": {"request_id": "{{ event.payload.request_id }}"}}
    wf = await workflow(cfo, definition(steps=[reminder]))
    world.sql("DELETE FROM role_permissions WHERE permission = 'approvals.read' AND role_id = "
              "(SELECT m.role_id FROM memberships m WHERE m.org_id = %s AND m.user_id = %s)", (founder.org_id, cfo.user_id))
    await emit(world, founder.org_id, "test.thing_happened", {"request_id": "00000000-0000-0000-0000-000000000000"})
    await run_all(world)
    [(run_id, status, code, _)] = runs(world, wf["id"])
    assert (status, code) == ("failed", "permission_lost")
    assert steps(world, run_id)["remind"][:2] == ("failed", "permission_lost")


async def test_a_frozen_workspace_defers_runs_instead_of_dropping_them(world):
    founder = await world.founder()
    wf = await workflow(founder, definition())
    world.sql("UPDATE organizations SET status = 'frozen', frozen_reason = 'incident' WHERE id = %s", (founder.org_id,))
    await emit(world, founder.org_id, "test.thing_happened", {"thing_id": "t-5"})
    await run_all(world)
    assert [r[1] for r in runs(world, wf["id"])] == ["deferred"]
    assert _notifications(world, founder.org_id) == 0
    world.sql("UPDATE organizations SET status = 'active', frozen_reason = NULL WHERE id = %s", (founder.org_id,))
    async with world.container.db.tenant(founder.org_id, actor_kind="system") as tx:
        await hooks.resume_open_runs(world.container, tx, {})
    await run_all(world)
    assert [r[1] for r in runs(world, wf["id"])] == ["succeeded"]
    assert _notifications(world, founder.org_id) == 1


async def test_a_failed_run_can_be_retried_and_keeps_finished_steps(world, monkeypatch):
    founder = await world.founder()

    async def broken(ctx, params):
        raise RuntimeError("boom")

    monkeypatch.setitem(actions.EXECUTORS, "notify", broken)
    wf = await workflow(founder, definition(steps=[TAG, AFTER_TAG]))
    await emit(world, founder.org_id, "test.thing_happened", {"thing_id": "t-6"})
    await run_all(world)
    [(run_id, status, _, _)] = runs(world, wf["id"])
    assert status == "failed"
    monkeypatch.undo()
    retried = await founder.ok("post", f"/platform/runs/{run_id}/retry")
    await run_all(world)
    detail = await founder.ok("get", f"/platform/runs/{retried['id']}")
    assert detail["status"] == "succeeded"
    assert {s["step_id"]: s["carried_from"] is not None for s in detail["steps"]} == {"tag": True, "tell": False}


async def test_schedules_fire_once_per_occurrence(world):
    founder = await world.founder()
    wf = await workflow(founder, definition("schedule", schedule={"preset": "daily", "time": "00:00"}))
    world.sql("UPDATE platform_workflows SET enabled_at = now() - interval '2 days' WHERE id = %s", (wf["id"],))
    for _ in range(2):
        async with world.container.db.tenant(founder.org_id, actor_kind="system") as tx:
            await hooks.fire_schedules(world.container, tx, {})
    await run_all(world)
    assert [r[1] for r in runs(world, wf["id"])] == ["succeeded"]
