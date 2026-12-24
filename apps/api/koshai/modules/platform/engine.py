"""Workflow execution.

    event ──on_event("*")──> start_runs()   one run per (workflow, event), idempotent
                                  │ job platform.run_workflow
                                  ▼
                             execute_run()   steps in topological order

* Every step runs in its **own** tenant transaction together with its result row, the events
  it emits and its audit entry: a step either happened and is recorded, or neither.
* A run acts as the workflow owner with exactly the permission the action needs — re-read
  from the database for every run. Owner gone or permission lost → the run fails closed.
* Per-step timeout, per-run time budget, bounded retries with back-off for transient errors.
  Waiting (retry back-off, ``delay``) never sleeps in a worker: the run is parked and a delayed
  job resumes it.
* Emitted events carry ``causation_id`` and ``depth + 1``; a run whose trigger is already at
  the depth cap is stopped cleanly instead of crashing into the database constraint.
* Frozen workspace → the run is *deferred* and picked up again once the workspace is active.
"""

from __future__ import annotations

import asyncio
import dataclasses
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import structlog

from koshai.ai.gateway import AIError
from koshai.core.container import Container
from koshai.core.db import J, Tx
from koshai.core.deps import Principal
from koshai.core.errors import AppError
from koshai.core.registry import Event
from koshai.modules.platform import actions, definition, expr
from koshai.modules.platform.catalogue import (
    ACTIONS,
    MAX_EVENT_DEPTH,
    RUN_FAILED_EVENT,
    SCHEDULE_EVENT,
    SCHEDULE_TRIGGER,
)
from koshai.modules.platform.common import IST, redact, redact_text

log = structlog.get_logger("platform.engine")

RUN_JOB = "platform.run_workflow"
RETRY_BACKOFF_SECONDS: tuple[int, ...] = (5, 30, 120, 300)
TERMINAL_STEP = frozenset({"succeeded", "failed", "timed_out", "skipped", "awaiting_confirmation"})
BLOCKING_STEP = frozenset({"failed", "timed_out", "skipped"})
OPEN_RUN = ("queued", "running", "waiting", "deferred")


class PermissionLost(AppError):
    status, code = 403, "permission_lost"


# ---------------------------------------------------------------------------------------
# Who a run acts as
# ---------------------------------------------------------------------------------------


async def owner_principal(tx: Tx, user_id: uuid.UUID) -> Principal | None:
    """The owner as they are *now*: active member, current role, current permissions. Else ``None``."""
    row = await tx.fetch_one(
        "SELECT u.id, u.email, u.full_name, u.status AS user_status, m.status, m.expires_at, m.entity_scope, "
        "       m.approval_limit_minor, r.key AS role_key, o.id AS org_id, o.name AS org_name, o.mode, o.status AS org_status, "
        "       ARRAY(SELECT rp.permission FROM role_permissions rp WHERE rp.role_id = r.id) AS permissions "
        "FROM memberships m JOIN users u ON u.id = m.user_id "
        "JOIN roles r ON r.org_id = m.org_id AND r.id = m.role_id JOIN organizations o ON o.id = m.org_id "
        "WHERE m.org_id = app.current_org() AND m.user_id = %(u)s", {"u": user_id})
    if row is None or row["status"] != "active" or row["user_status"] != "active" or row["role_key"] == "auditor" \
            or (row["expires_at"] is not None and row["expires_at"] <= datetime.now(UTC)):
        return None
    return Principal(
        user_id=row["id"], email=row["email"], full_name=row["full_name"], org_id=row["org_id"],
        org_name=row["org_name"], org_mode=row["mode"], org_status=row["org_status"], role_key=row["role_key"],
        permissions=frozenset(row["permissions"] or []),
        entity_scope=tuple(row["entity_scope"]) if row["entity_scope"] else None,
        approval_limit_minor=row["approval_limit_minor"])


def narrowed(owner: Principal, permission: str) -> Principal:
    """The intersection of what the owner may do and what this one action needs."""
    if not owner.can(permission):
        raise PermissionLost(f"The workflow owner no longer holds '{permission}'.", details={"missing": [permission]})
    return dataclasses.replace(owner, permissions=frozenset({permission}))


# ---------------------------------------------------------------------------------------
# Starting runs
# ---------------------------------------------------------------------------------------


def event_context(event_id: int, event_type: str, payload: dict[str, Any], depth: int) -> dict[str, Any]:
    return {"event": {"id": event_id, "type": event_type, "payload": payload, "depth": depth}, "steps": {}}


async def _enqueue(tx: Tx, run_id: Any, wakeups: int, delay: int = 0) -> None:
    await tx.enqueue(RUN_JOB, {"run_id": str(run_id)}, delay_seconds=max(0, delay), dedupe_key=f"{run_id}:{wakeups}",
                     max_attempts=5)


async def start_runs(tx: Tx, event: Event) -> int:
    """Create (idempotently) one run for every enabled workflow this event triggers."""
    if event.type == SCHEDULE_EVENT:
        rows = await tx.fetch_all(
            "SELECT w.id, w.name, w.owner_user_id, w.current_version, v.definition FROM platform_workflows w "
            "JOIN platform_workflow_versions v ON v.org_id = w.org_id AND v.workflow_id = w.id AND v.version = w.current_version "
            "WHERE w.org_id = app.current_org() AND w.status = 'enabled' AND w.trigger_event = %(t)s "
            "AND w.id::text = %(w)s", {"t": SCHEDULE_EVENT, "w": str(event.payload.get("workflow_id") or "")})
    else:
        rows = await tx.fetch_all(
            "SELECT w.id, w.name, w.owner_user_id, w.current_version, v.definition FROM platform_workflows w "
            "JOIN platform_workflow_versions v ON v.org_id = w.org_id AND v.workflow_id = w.id AND v.version = w.current_version "
            "WHERE w.org_id = app.current_org() AND w.status = 'enabled' AND w.trigger_event = %(t)s", {"t": event.type})
    context = event_context(event.id, event.type, event.payload, event.depth)
    started = 0
    for wf in rows:
        where = ((wf["definition"] or {}).get("trigger") or {}).get("where")
        try:
            if where and not expr.truthy(where, context):
                continue
        except expr.ExprError:
            log.warning("workflow.trigger_condition_invalid", workflow=str(wf["id"]))
            continue
        too_deep = event.depth >= MAX_EVENT_DEPTH
        run = await tx.fetch_one(
            "INSERT INTO platform_workflow_runs (org_id, workflow_id, version, trigger_event_id, trigger_event_type, "
            " trigger_payload, event_depth, status, error_code, error, finished_at) "
            "VALUES (app.current_org(), %(w)s, %(v)s, %(e)s, %(t)s, %(p)s, %(d)s, %(s)s, %(ec)s, %(em)s, "
            " CASE WHEN %(s)s = 'stopped' THEN now() END) "
            "ON CONFLICT (org_id, workflow_id, trigger_event_id, attempt_no) DO NOTHING RETURNING id",
            {"w": wf["id"], "v": wf["current_version"], "e": event.id, "t": event.type, "p": J(event.payload),
             "d": event.depth, "s": "stopped" if too_deep else "queued",
             "ec": "event_depth_exceeded" if too_deep else None,
             "em": f"The chain of automated events reached the limit of {MAX_EVENT_DEPTH}; nothing was run." if too_deep else None})
        if run is None:
            continue  # duplicate delivery of the same event
        if too_deep:
            log.warning("workflow.chain_stopped", workflow=str(wf["id"]), event_id=event.id, depth=event.depth)
            await tx.audit("platform.workflow_chain_stopped", "platform_workflow", wf["id"],
                           {"run_id": str(run["id"]), "event_id": event.id, "depth": event.depth})
            await tx.execute(
                "INSERT INTO notifications (org_id, user_id, kind, severity, title, body, link) "
                "VALUES (app.current_org(), %(u)s, 'workflow.stopped', 'warning', %(t)s, %(b)s, '/workflows')",
                {"u": wf["owner_user_id"], "t": f"Workflow “{wf['name'][:100]}” was stopped",
                 "b": "It was triggered by a long chain of automated events. Check for workflows that trigger each other."})
            continue
        await _enqueue(tx, run["id"], 0)
        started += 1
    return started


# ---------------------------------------------------------------------------------------
# Executing a run
# ---------------------------------------------------------------------------------------


def is_transient(exc: BaseException) -> bool:
    if isinstance(exc, actions.TransientError):
        return True
    if isinstance(exc, AIError):
        return bool(exc.retryable)
    if isinstance(exc, AppError):
        return exc.status == 503 and exc.code != "capability_unavailable"
    return isinstance(exc, psycopg.OperationalError | ConnectionError)


def _error(exc: BaseException) -> tuple[str, str]:
    if isinstance(exc, AppError):
        return exc.code, redact_text(exc.message, limit=500)
    if isinstance(exc, expr.ExprError):
        return "expression_error", redact_text(str(exc), limit=500)
    if isinstance(exc, psycopg.Error):
        return f"db_{getattr(exc, 'sqlstate', None) or 'error'}", "A database rule rejected this step."
    return type(exc).__name__, redact_text(str(exc) or type(exc).__name__, limit=500)


def render_params(value: Any, context: dict[str, Any]) -> Any:
    if isinstance(value, str):
        return expr.render_text(value, context) if expr.has_slots(value) else value
    if isinstance(value, dict):
        return {k: render_params(v, context) for k, v in value.items()}
    if isinstance(value, list):
        return [render_params(v, context) for v in value]
    return value


def step_inputs(analysis: definition.Analysis, step_id: str, context: dict[str, Any]) -> dict[str, Any]:
    step = analysis.definition.step(step_id)
    dumped = analysis.params[step_id].model_dump(mode="json", by_alias=True, exclude_none=True)
    if step.action == "branch":
        return dumped  # the condition is evaluated, not rendered
    return render_params(dumped, context)  # type: ignore[no-any-return]


class _Run:
    """State of one execute_run() invocation."""

    def __init__(self, c: Container, org_id: Any, run: dict[str, Any], workflow: dict[str, Any],
                 analysis: definition.Analysis, owner: Principal) -> None:
        self.c, self.org_id, self.run, self.workflow, self.analysis, self.owner = c, org_id, run, workflow, analysis, owner
        self.steps: dict[str, dict[str, Any]] = {}
        self.began = time.monotonic()
        self.event = {"id": run["trigger_event_id"], "type": run["trigger_event_type"],
                      "payload": dict(run["trigger_payload"] or {}), "depth": run["event_depth"]}

    @property
    def id(self) -> Any:
        return self.run["id"]

    def elapsed_ms(self) -> int:
        return int(self.run["elapsed_ms"] + (time.monotonic() - self.began) * 1000)

    def context(self) -> dict[str, Any]:
        return {"event": self.event,
                "steps": {sid: {"status": s["status"], "output": s["output"] or {}} for sid, s in self.steps.items()
                          if s["status"] in ("succeeded", "awaiting_confirmation")}}

    def tenant(self) -> Any:
        return self.c.db.tenant(self.org_id, self.owner.user_id, actor_kind="system")

    async def set_step(self, tx: Tx, step_id: str, status: str, **fields: Any) -> None:
        fields = {"input": None, "output": None, "error_code": None, "error": None, "resume_at": None,
                  "duration_ms": None, **fields}
        done = status in TERMINAL_STEP
        await tx.execute(
            "UPDATE platform_workflow_steps SET status = %(s)s, input = coalesce(%(i)s, input), "
            " output = coalesce(%(o)s, output), error_code = %(ec)s, error = %(e)s, resume_at = %(r)s, "
            " duration_ms = coalesce(%(ms)s, duration_ms), finished_at = CASE WHEN %(done)s THEN now() END "
            "WHERE org_id = app.current_org() AND run_id = %(run)s AND step_id = %(sid)s",
            {"s": status, "i": J(redact(fields["input"])) if fields["input"] is not None else None,
             "o": J(redact(fields["output"])) if fields["output"] is not None else None,
             "ec": fields["error_code"], "e": fields["error"], "r": fields["resume_at"], "ms": fields["duration_ms"],
             "done": done, "run": self.id, "sid": step_id})
        self.steps[step_id].update(status=status, **{k: v for k, v in fields.items() if v is not None})

    async def park(self, tx: Tx, seconds: int) -> None:
        """Stop here and come back later: the worker is released, a delayed job resumes the run."""
        wakeups = self.run["wakeups"] + 1
        await tx.execute(
            "UPDATE platform_workflow_runs SET status = 'waiting', wakeups = %(w)s, elapsed_ms = %(ms)s, "
            " next_wake_at = now() + make_interval(secs => %(d)s) WHERE org_id = app.current_org() AND id = %(i)s",
            {"w": wakeups, "ms": self.elapsed_ms(), "d": seconds, "i": self.id})
        await _enqueue(tx, self.id, wakeups, seconds)

    async def finish(self, status: str, error_code: str | None = None, error: str | None = None) -> None:
        async with self.tenant() as tx:
            await tx.execute(
                "UPDATE platform_workflow_steps SET status = 'skipped', error_code = 'run_ended', finished_at = now() "
                "WHERE org_id = app.current_org() AND run_id = %(i)s AND status NOT IN "
                "('succeeded', 'failed', 'timed_out', 'skipped', 'awaiting_confirmation')", {"i": self.id})
            await tx.execute(
                "UPDATE platform_workflow_runs SET status = %(s)s, error_code = %(ec)s, error = %(e)s, elapsed_ms = %(ms)s, "
                " next_wake_at = NULL, finished_at = now() WHERE org_id = app.current_org() AND id = %(i)s",
                {"s": status, "ec": error_code, "e": error, "ms": self.elapsed_ms(), "i": self.id})
            await tx.audit("platform.workflow_run_finished", "platform_workflow_run", self.id,
                           {"workflow_id": str(self.workflow["id"]), "status": status, "error_code": error_code})
            if status in ("failed", "timed_out"):
                await tx.execute(
                    "INSERT INTO notifications (org_id, user_id, kind, severity, title, body, link) "
                    "VALUES (app.current_org(), %(u)s, 'workflow.failed', 'warning', %(t)s, %(b)s, '/workflows')",
                    {"u": self.workflow["owner_user_id"], "t": f"Workflow “{self.workflow['name'][:100]}” {status.replace('_', ' ')}",
                     "b": (error or "A step did not complete.")[:500]})
                if self.event["type"] != RUN_FAILED_EVENT and self.event["depth"] < MAX_EVENT_DEPTH:
                    await tx.emit(RUN_FAILED_EVENT, {"workflow_id": str(self.workflow["id"]), "run_id": str(self.id),
                                                     "status": status, "error_code": error_code or "step_failed"},
                                  causation_id=self.event["id"], depth=self.event["depth"] + 1)
        log.info("workflow.run_finished", run=str(self.id), workflow=str(self.workflow["id"]), status=status,
                 error_code=error_code)


async def _fail_closed(c: Container, org_id: Any, run: dict[str, Any], workflow: dict[str, Any] | None, status: str,
                       code: str, message: str) -> None:
    async with c.db.tenant(org_id, actor_kind="system") as tx:
        await tx.execute(
            "UPDATE platform_workflow_steps SET status = 'skipped', error_code = 'run_ended', finished_at = now() "
            "WHERE org_id = app.current_org() AND run_id = %(i)s AND status NOT IN "
            "('succeeded', 'failed', 'timed_out', 'skipped', 'awaiting_confirmation')", {"i": run["id"]})
        await tx.execute(
            "UPDATE platform_workflow_runs SET status = %(s)s, error_code = %(c)s, error = %(m)s, next_wake_at = NULL, "
            "finished_at = now() WHERE org_id = app.current_org() AND id = %(i)s",
            {"s": status, "c": code, "m": message, "i": run["id"]})
        await tx.audit("platform.workflow_run_finished", "platform_workflow_run", run["id"],
                       {"workflow_id": str(run["workflow_id"]), "status": status, "error_code": code})
        if workflow is not None and status == "failed":
            await tx.execute(
                "INSERT INTO notifications (org_id, audience_permission, kind, severity, title, body, link) "
                "VALUES (app.current_org(), 'platform.workflows.manage', 'workflow.failed', 'warning', %(t)s, %(b)s, "
                " '/workflows')", {"t": f"Workflow “{workflow['name'][:100]}” failed", "b": message[:500]})
    log.warning("workflow.run_refused", run=str(run["id"]), status=status, code=code)


async def execute_run(c: Container, worker_tx: Tx, run_id: uuid.UUID) -> str:
    """Run (or resume) one workflow run. Returns the run status it ended this invocation with."""
    org_id = worker_tx.ctx.org_id
    locked = await worker_tx.fetch_val(
        "SELECT pg_try_advisory_xact_lock(hashtextextended(%(k)s, 0))", {"k": f"{org_id}:platform.run:{run_id}"})
    if not locked:
        return "busy"  # another worker is executing this run right now

    async with c.db.tenant(org_id, actor_kind="system") as tx:
        run = await tx.fetch_one(
            "SELECT * FROM platform_workflow_runs WHERE org_id = app.current_org() AND id = %(i)s FOR UPDATE", {"i": run_id})
        if run is None or run["status"] not in OPEN_RUN:
            return "done" if run else "missing"
        if await tx.fetch_val("SELECT status FROM organizations WHERE id = app.current_org()") != "active":
            if run["status"] != "deferred":
                await tx.execute("UPDATE platform_workflow_runs SET status = 'deferred', next_wake_at = NULL "
                                 "WHERE org_id = app.current_org() AND id = %(i)s", {"i": run_id})
                await tx.audit("platform.workflow_run_deferred", "platform_workflow_run", run_id,
                               {"workflow_id": str(run["workflow_id"]), "reason": "workspace_frozen"})
            return "deferred"
        workflow = await tx.fetch_one(
            "SELECT * FROM platform_workflows WHERE org_id = app.current_org() AND id = %(i)s", {"i": run["workflow_id"]})
        version = await tx.fetch_one(
            "SELECT definition FROM platform_workflow_versions WHERE org_id = app.current_org() AND workflow_id = %(w)s "
            "AND version = %(v)s", {"w": run["workflow_id"], "v": run["version"]})
        assert workflow is not None and version is not None
        owner = await owner_principal(tx, workflow["owner_user_id"])

    if workflow["status"] != "enabled":
        await _fail_closed(c, org_id, run, None, "stopped", "workflow_disabled", "The workflow is no longer enabled.")
        return "stopped"
    if owner is None or not owner.can("platform.workflows.manage"):
        await _fail_closed(c, org_id, run, workflow, "failed", "owner_unavailable",
                           "The workflow's owner has left the workspace or can no longer manage workflows. "
                           "Someone else must review and re-enable it.")
        return "failed"
    try:
        analysis = definition.analyse(version["definition"])
    except definition.DefinitionError as exc:
        await _fail_closed(c, org_id, run, workflow, "failed", "invalid_definition", redact_text(str(exc), limit=500))
        return "failed"

    state = _Run(c, org_id, run, workflow, analysis, owner)
    async with state.tenant() as tx:
        for position, sid in enumerate(analysis.order):
            await tx.execute(
                "INSERT INTO platform_workflow_steps (org_id, run_id, step_id, action, position) "
                "VALUES (app.current_org(), %(r)s, %(s)s, %(a)s, %(p)s) ON CONFLICT (org_id, run_id, step_id) DO NOTHING",
                {"r": run_id, "s": sid, "a": analysis.definition.step(sid).action, "p": position})
        await tx.execute("UPDATE platform_workflow_runs SET status = 'running', started_at = coalesce(started_at, now()) "
                         "WHERE org_id = app.current_org() AND id = %(i)s", {"i": run_id})
        for row in await tx.fetch_all("SELECT * FROM platform_workflow_steps WHERE org_id = app.current_org() "
                                      "AND run_id = %(i)s", {"i": run_id}):
            state.steps[row["step_id"]] = row

    limits = analysis.definition.limits
    for sid in analysis.order:
        step = analysis.definition.step(sid)
        current = state.steps[sid]
        if current["status"] in TERMINAL_STEP:
            continue
        await worker_tx.execute("SELECT 1")  # keep the job's own transaction from idling out
        remaining = limits.run_budget_seconds - state.elapsed_ms() / 1000
        if remaining <= 0:
            await state.finish("timed_out", "run_budget_exceeded",
                               f"The run used its time budget of {limits.run_budget_seconds} seconds.")
            return "timed_out"
        async with state.tenant() as tx:
            if await tx.fetch_val("SELECT status FROM organizations WHERE id = app.current_org()") != "active":
                await tx.execute("UPDATE platform_workflow_runs SET status = 'deferred', elapsed_ms = %(ms)s "
                                 "WHERE org_id = app.current_org() AND id = %(i)s", {"ms": state.elapsed_ms(), "i": run_id})
                await tx.audit("platform.workflow_run_deferred", "platform_workflow_run", run_id,
                               {"workflow_id": str(workflow["id"]), "reason": "workspace_frozen"})
                return "deferred"
            if any(state.steps[n]["status"] in BLOCKING_STEP for n in step.needs):
                await state.set_step(tx, sid, "skipped", error_code="dependency_not_met")
                continue
            context = state.context()
            try:
                if step.when and not expr.truthy(step.when, context):
                    await state.set_step(tx, sid, "skipped", error_code="condition_false")
                    continue
                inputs = step_inputs(analysis, sid, context)
            except expr.ExprError as exc:
                await state.set_step(tx, sid, "failed", error_code="expression_error", error=redact_text(str(exc), limit=500))
                continue

            now = datetime.now(UTC)
            if current["status"] in ("waiting", "retrying") and current["resume_at"] and current["resume_at"] > now:
                await state.park(tx, int((current["resume_at"] - now).total_seconds()) + 1)
                return "waiting"
            if step.action == "delay":
                if current["status"] == "waiting":
                    await state.set_step(tx, sid, "succeeded", output={"waited_seconds": inputs["seconds"]})
                    continue
                await state.set_step(tx, sid, "waiting", input=inputs, resume_at=now + timedelta(seconds=inputs["seconds"]))
                await tx.execute("UPDATE platform_workflow_steps SET started_at = now() WHERE org_id = app.current_org() "
                                 "AND run_id = %(r)s AND step_id = %(s)s", {"r": run_id, "s": sid})
                await state.park(tx, inputs["seconds"])
                return "waiting"
            if step.action == "branch":
                await state.set_step(tx, sid, "succeeded", input=inputs,
                                     output={"result": expr.truthy(inputs["if"], context)})
                continue
            if current["status"] == "running" and current["attempts"] >= limits.max_attempts:
                await state.set_step(tx, sid, "failed", error_code="interrupted",
                                     error="The step was interrupted repeatedly and was not retried again.")
                continue
            attempt = current["attempts"] + 1
            await tx.execute(
                "UPDATE platform_workflow_steps SET status = 'running', attempts = %(a)s, started_at = coalesce(started_at, now()), "
                "input = %(i)s WHERE org_id = app.current_org() AND run_id = %(r)s AND step_id = %(s)s",
                {"a": attempt, "i": J(redact(inputs)), "r": run_id, "s": sid})
            current.update(status="running", attempts=attempt)

        outcome = await _execute_step(state, sid, inputs, min(limits.step_timeout_seconds, max(remaining, 0.05)))
        if outcome == "timed_out":
            await state.finish("timed_out", "step_timeout", f"Step '{sid}' did not finish within its time limit.")
            return "timed_out"
        if outcome == "retry":
            return "waiting"

    statuses = {s["status"] for s in state.steps.values()}
    if "failed" in statuses:
        failed = next(s for s in state.steps.values() if s["status"] == "failed")
        await state.finish("failed", failed.get("error_code") or "step_failed",
                           f"Step '{failed['step_id']}' failed: {failed.get('error') or 'no detail'}"[:500])
        return "failed"
    final = "awaiting_confirmation" if "awaiting_confirmation" in statuses else "succeeded"
    await state.finish(final)
    return final


async def _execute_step(state: _Run, sid: str, inputs: dict[str, Any], limit_seconds: float) -> str:
    """One attempt of one step in its own transaction. Returns succeeded | failed | timed_out | retry."""
    step = state.analysis.definition.step(sid)
    spec = ACTIONS[step.action]
    limits = state.analysis.definition.limits
    attempt = state.steps[sid]["attempts"]
    started = time.monotonic()
    failure: BaseException | None = None
    try:
        async with asyncio.timeout(limit_seconds):
            async with state.tenant() as tx:
                principal = narrowed(state.owner, spec.permission)
                await tx.execute(
                    "SELECT set_config('app.causation_event_id', %(e)s, true), set_config('app.causation_depth', %(d)s, true)",
                    {"e": str(state.event["id"]), "d": str(state.event["depth"])})
                result = await actions.EXECUTORS[step.action](
                    actions.StepContext(state.c, tx, principal, state.workflow, state.run, sid, state.event), inputs)
                for event_type, payload in result.events:
                    await tx.emit(event_type, payload, causation_id=state.event["id"], depth=state.event["depth"] + 1)
                await state.set_step(tx, sid, result.status, output=result.output,
                                     duration_ms=int((time.monotonic() - started) * 1000))
                await tx.audit("platform.workflow_step_executed", "platform_workflow_run", state.id,
                               {"workflow_id": str(state.workflow["id"]), "step": sid, "action": step.action,
                                "status": result.status, "attempt": attempt})
        return "succeeded"
    except TimeoutError:
        async with state.tenant() as tx:
            await state.set_step(tx, sid, "timed_out", error_code="step_timeout",
                                 error=f"No result within {limit_seconds:.0f} seconds.",
                                 duration_ms=int((time.monotonic() - started) * 1000))
        return "timed_out"
    except Exception as exc:
        failure = exc
    assert failure is not None
    code, message = _error(failure)
    duration = int((time.monotonic() - started) * 1000)
    async with state.tenant() as tx:
        if is_transient(failure) and attempt < limits.max_attempts:
            delay = RETRY_BACKOFF_SECONDS[min(attempt - 1, len(RETRY_BACKOFF_SECONDS) - 1)]
            await state.set_step(tx, sid, "retrying", error_code=code, error=message, duration_ms=duration,
                                 resume_at=datetime.now(UTC) + timedelta(seconds=delay))
            await state.park(tx, delay)
            log.info("workflow.step_retry", run=str(state.id), step=sid, attempt=attempt, code=code)
            return "retry"
        await state.set_step(tx, sid, "failed", error_code=code, error=message, duration_ms=duration)
        await tx.audit("platform.workflow_step_failed", "platform_workflow_run", state.id,
                       {"workflow_id": str(state.workflow["id"]), "step": sid, "action": step.action, "error_code": code,
                        "attempt": attempt})
    log.warning("workflow.step_failed", run=str(state.id), step=sid, code=code)
    return "failed"


# ---------------------------------------------------------------------------------------
# Housekeeping: deferred runs, lost wake-ups, schedules
# ---------------------------------------------------------------------------------------


async def resume_open_runs(tx: Tx) -> int:
    """Re-queue deferred runs (the workspace is active again) and runs whose wake-up went missing."""
    rows = await tx.fetch_all(
        "SELECT id, wakeups FROM platform_workflow_runs WHERE org_id = app.current_org() AND ("
        "  status = 'deferred' OR (status = 'waiting' AND next_wake_at < now() - interval '2 minutes') "
        "  OR (status IN ('queued', 'running') AND created_at < now() - interval '15 minutes' "
        "      AND coalesce(started_at, created_at) < now() - interval '15 minutes')) "
        "ORDER BY created_at LIMIT 200 FOR UPDATE SKIP LOCKED")
    for row in rows:
        wakeups = row["wakeups"] + 1
        await tx.execute("UPDATE platform_workflow_runs SET wakeups = %(w)s WHERE org_id = app.current_org() AND id = %(i)s",
                         {"w": wakeups, "i": row["id"]})
        await _enqueue(tx, row["id"], wakeups)
    return len(rows)


def latest_occurrence(schedule: dict[str, Any], now: datetime) -> datetime:
    """The most recent moment (IST) at or before ``now`` when this schedule was due."""
    local = now.astimezone(IST)
    hour, minute = (int(x) for x in str(schedule["time"]).split(":"))
    candidate = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    preset = schedule["preset"]
    if preset == "daily":
        return candidate if candidate <= local else candidate - timedelta(days=1)
    if preset == "weekly":
        candidate -= timedelta(days=(candidate.weekday() - int(schedule["weekday"])) % 7)
        return candidate if candidate <= local else candidate - timedelta(days=7)
    candidate = candidate.replace(day=int(schedule["day"]))
    if candidate > local:
        previous = candidate.replace(day=1) - timedelta(days=1)
        candidate = previous.replace(day=int(schedule["day"]))
    return candidate


async def fire_schedules(tx: Tx, now: datetime | None = None) -> int:
    """Emit one ``platform.schedule_fired`` per due occurrence — exactly once, never before enabling."""
    now = now or datetime.now(UTC)
    rows = await tx.fetch_all(
        "SELECT w.id, w.enabled_at, v.definition FROM platform_workflows w "
        "JOIN platform_workflow_versions v ON v.org_id = w.org_id AND v.workflow_id = w.id AND v.version = w.current_version "
        "WHERE w.org_id = app.current_org() AND w.status = 'enabled' AND w.trigger_event = %(t)s", {"t": SCHEDULE_EVENT})
    fired = 0
    for row in rows:
        schedule = ((row["definition"] or {}).get("trigger") or {}).get("schedule")
        if not schedule or ((row["definition"] or {}).get("trigger") or {}).get("event") != SCHEDULE_TRIGGER:
            continue
        due = latest_occurrence(schedule, now)
        if row["enabled_at"] is None or due <= row["enabled_at"]:
            continue
        fresh = await tx.execute(
            "INSERT INTO platform_schedule_marks (org_id, workflow_id, scheduled_for) VALUES (app.current_org(), %(w)s, %(d)s) "
            "ON CONFLICT DO NOTHING", {"w": row["id"], "d": due})
        if fresh:
            await tx.emit(SCHEDULE_EVENT, {"workflow_id": str(row["id"]), "scheduled_for": due.isoformat(),
                                           "preset": schedule["preset"]})
            fired += 1
    await tx.execute("DELETE FROM platform_schedule_marks WHERE org_id = app.current_org() "
                     "AND scheduled_for < now() - interval '400 days'")
    return fired
