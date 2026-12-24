"""Workflow management: save (versioned), enable/disable, dry-run, run history, manual retry,
and the human side of ``propose_journal`` (confirm / decline)."""

from __future__ import annotations

import uuid
from typing import Any

import psycopg

from koshai.core.db import J, Tx
from koshai.core.deps import Principal
from koshai.core.errors import Conflict, Forbidden, Invalid, NotFound
from koshai.modules.ledger import service as ledger
from koshai.modules.ledger.service import JournalIn
from koshai.modules.platform import catalogue, definition, engine, expr, plugins
from koshai.modules.platform.catalogue import ACTIONS, SCHEDULE_EVENT
from koshai.modules.platform.common import redact


def analyse(raw: Any) -> definition.Analysis:
    try:
        return definition.analyse(raw)
    except definition.DefinitionError as exc:
        codes = sorted(exc.codes)
        raise Invalid("The workflow definition is not valid: " + str(exc)[:400],
                      code="unknown_action" if codes == ["unknown_action"] else "invalid_workflow",
                      details={"problems": [p.as_dict() for p in exc.problems]}) from exc


def require_action_permissions(p: Principal, analysis: definition.Analysis) -> None:
    missing = sorted(perm for perm in analysis.permissions if not p.can(perm))
    if missing:
        raise Forbidden("This workflow uses actions you are not allowed to use yourself.", code="action_not_permitted",
                        details={"missing": missing})


async def render_context(tx: Tx, analysis: definition.Analysis, owner_label: str = "you") -> definition.RenderContext:
    roles, users, plugin_ids = definition.referenced_ids(analysis)
    ctx = definition.RenderContext(owner_label=owner_label)
    if roles:
        ctx.roles = {r["key"]: r["name"] for r in await tx.fetch_all(
            "SELECT key, name FROM roles WHERE org_id = app.current_org() AND key = ANY (%(k)s)", {"k": sorted(roles)})}
    if users:
        ctx.users = {str(r["id"]): r["full_name"] for r in await tx.fetch_all(
            "SELECT u.id, u.full_name FROM users u JOIN memberships m ON m.user_id = u.id "
            "WHERE m.org_id = app.current_org() AND m.status = 'active' AND u.id::text = ANY (%(u)s)", {"u": sorted(users)})}
    if plugin_ids:
        ctx.plugins = {str(r["id"]): r["display_name"] for r in await tx.fetch_all(
            "SELECT id, display_name FROM platform_plugins WHERE org_id = app.current_org() AND status = 'active' "
            "AND id = ANY (%(p)s)", {"p": sorted(plugin_ids)})}
    return ctx


async def reference_problems(tx: Tx, analysis: definition.Analysis, ctx: definition.RenderContext) -> list[str]:
    """Roles, members and plugins the document names but the workspace does not have."""
    roles, users, plugin_ids = definition.referenced_ids(analysis)
    problems = [f"No role with key '{r}' exists in this workspace." for r in sorted(roles - set(ctx.roles))]
    problems += [f"'{u}' is not an active member of this workspace." for u in sorted(users - set(ctx.users))]
    problems += [f"Plugin '{p}' is not installed or is suspended." for p in sorted(map(str, plugin_ids)) if p not in ctx.plugins]
    if plugin_ids:
        needed = plugins.workflow_webhook_scope(analysis.trigger_event)
        rows = await tx.fetch_all("SELECT id, display_name, scopes FROM platform_plugins WHERE org_id = app.current_org() "
                                  "AND id = ANY (%(p)s)", {"p": sorted(plugin_ids)})
        for row in rows:
            if needed is None or needed not in row["scopes"]:
                problems.append(f"Plugin '{row['display_name']}' may not receive '{analysis.trigger_event}' events "
                                f"(needs scope {needed or 'that no plugin can hold'}).")
    return problems


async def describe(tx: Tx, p: Principal | None, analysis: definition.Analysis, owner_id: Any = None) -> dict[str, Any]:
    label = "you"
    if owner_id is not None and (p is None or p.user_id != owner_id):
        label = str(await tx.fetch_val("SELECT full_name FROM users WHERE id = %(u)s", {"u": owner_id}) or "the owner")
    ctx = await render_context(tx, analysis, label)
    out = definition.render(analysis, ctx)
    out["warnings"] = list(analysis.warnings) + await reference_problems(tx, analysis, ctx)
    out["required_permissions"] = sorted(analysis.permissions)
    return out


async def validate(tx: Tx, p: Principal, raw: Any) -> dict[str, Any]:
    analysis = analyse(raw)
    return {"valid": True, "definition": analysis.definition.canonical(), "rendering": await describe(tx, p, analysis),
            "emits": sorted(analysis.emits)}


def _present(row: dict[str, Any], version: dict[str, Any] | None = None) -> dict[str, Any]:
    out = dict(row)
    if version is not None:
        out["definition"] = version["definition"]
        out["summary"] = version["summary"]
    return out


async def create(tx: Tx, p: Principal, *, name: str, description: str | None, raw: Any, source: str = "manual",
                 source_text: str | None = None) -> dict[str, Any]:
    analysis = analyse(raw)
    require_action_permissions(p, analysis)
    rendering = await describe(tx, p, analysis)
    try:
        async with tx.conn.transaction():
            row = await tx.fetch_one(
                "INSERT INTO platform_workflows (org_id, name, description, status, owner_user_id, current_version, "
                " trigger_event, emits, source, source_text, created_by) VALUES (app.current_org(), %(n)s, %(d)s, 'draft', "
                " %(u)s, 1, %(te)s, %(em)s, %(src)s, %(st)s, %(u)s) RETURNING *",
                {"n": name.strip(), "d": description, "u": p.user_id, "te": analysis.bus_event,
                 "em": sorted(analysis.emits), "src": source, "st": (source_text or "")[:2000] or None})
    except psycopg.errors.UniqueViolation as exc:
        raise Conflict("A workflow with that name already exists.", code="workflow_exists") from exc
    assert row is not None
    version = await _add_version(tx, p, row["id"], 1, analysis, rendering["summary"])
    await tx.audit("platform.workflow_created", "platform_workflow", row["id"],
                   {"name": row["name"], "trigger": analysis.trigger_event, "source": source,
                    "actions": sorted({s.action for s in analysis.definition.steps})})
    return {**_present(row, version), "rendering": rendering}


async def _add_version(tx: Tx, p: Principal, workflow_id: Any, number: int, analysis: definition.Analysis,
                       summary: str) -> dict[str, Any]:
    row = await tx.fetch_one(
        "INSERT INTO platform_workflow_versions (org_id, workflow_id, version, definition, summary, created_by) "
        "VALUES (app.current_org(), %(w)s, %(v)s, %(d)s, %(s)s, %(u)s) RETURNING version, definition, summary, created_at",
        {"w": workflow_id, "v": number, "d": J(analysis.definition.canonical()), "s": summary[:4000], "u": p.user_id})
    assert row is not None
    return row


async def _load(tx: Tx, workflow_id: uuid.UUID, *, lock: bool = False) -> dict[str, Any]:
    row = await tx.fetch_one(
        "SELECT * FROM platform_workflows WHERE org_id = app.current_org() AND id = %(i)s"  # noqa: S608 - constant suffix
        + (" FOR UPDATE" if lock else ""), {"i": workflow_id})
    if row is None:
        raise NotFound("Workflow not found.")
    return row


async def _version(tx: Tx, workflow_id: Any, number: int) -> dict[str, Any]:
    row = await tx.fetch_one(
        "SELECT v.version, v.definition, v.summary, v.created_at, v.created_by, u.full_name AS created_by_name "
        "FROM platform_workflow_versions v LEFT JOIN users u ON u.id = v.created_by "
        "WHERE v.org_id = app.current_org() AND v.workflow_id = %(w)s AND v.version = %(v)s", {"w": workflow_id, "v": number})
    if row is None:
        raise NotFound("Workflow version not found.")
    return row


async def get(tx: Tx, p: Principal, workflow_id: uuid.UUID) -> dict[str, Any]:
    row = await _load(tx, workflow_id)
    version = await _version(tx, workflow_id, row["current_version"])
    out = _present(row, version)
    try:
        out["rendering"] = await describe(tx, p, definition.analyse(version["definition"]), row["owner_user_id"])
    except definition.DefinitionError as exc:  # a stored version that an upgraded catalogue no longer accepts
        out["rendering"] = {"summary": version["summary"], "warnings": [str(exc)[:300]], "steps": []}
    return out


async def list_(tx: Tx, *, status: str | None, limit: int, offset: int) -> dict[str, Any]:
    rows = await tx.fetch_all(
        "SELECT w.*, v.summary, u.full_name AS owner_name, count(*) OVER () AS total, "
        " (SELECT r.status FROM platform_workflow_runs r WHERE r.org_id = w.org_id AND r.workflow_id = w.id "
        "   ORDER BY r.created_at DESC LIMIT 1) AS last_run_status, "
        " (SELECT max(r.created_at) FROM platform_workflow_runs r WHERE r.org_id = w.org_id AND r.workflow_id = w.id) AS last_run_at "
        "FROM platform_workflows w "
        "JOIN platform_workflow_versions v ON v.org_id = w.org_id AND v.workflow_id = w.id AND v.version = w.current_version "
        "LEFT JOIN users u ON u.id = w.owner_user_id "
        "WHERE w.org_id = app.current_org() AND (CASE WHEN %(s)s::text IS NULL THEN w.status <> 'archived' ELSE w.status = %(s)s END) "
        "ORDER BY w.updated_at DESC, w.id LIMIT %(l)s OFFSET %(o)s", {"s": status, "l": limit, "o": offset})
    total = rows[0]["total"] if rows else 0
    for row in rows:
        row.pop("total")
    return {"items": rows, "total": total}


async def update(tx: Tx, p: Principal, workflow_id: uuid.UUID, *, name: str | None, description: str | None,
                 raw: Any | None) -> dict[str, Any]:
    row = await _load(tx, workflow_id, lock=True)
    if row["status"] == "archived":
        raise Conflict("An archived workflow cannot be changed.", code="workflow_archived")
    changed: dict[str, Any] = {}
    if raw is not None:
        analysis = analyse(raw)
        require_action_permissions(p, analysis)
        current = await _version(tx, workflow_id, row["current_version"])
        if analysis.definition.canonical() != current["definition"]:
            rendering = await describe(tx, p, analysis)
            number = row["current_version"] + 1
            await _add_version(tx, p, workflow_id, number, analysis, rendering["summary"])
            # A changed document is a different workflow: it goes back to a person for enabling.
            await tx.execute(
                "UPDATE platform_workflows SET current_version = %(v)s, trigger_event = %(te)s, emits = %(em)s, "
                " status = CASE WHEN status = 'enabled' THEN 'disabled' ELSE status END, "
                " status_reason = CASE WHEN status = 'enabled' THEN 'definition changed — review and enable again' "
                "                      ELSE status_reason END WHERE org_id = app.current_org() AND id = %(i)s",
                {"v": number, "te": analysis.bus_event, "em": sorted(analysis.emits), "i": workflow_id})
            changed["version"] = number
    try:
        async with tx.conn.transaction():
            if name is not None or description is not None:
                await tx.execute(
                    "UPDATE platform_workflows SET name = coalesce(%(n)s, name), description = coalesce(%(d)s, description) "
                    "WHERE org_id = app.current_org() AND id = %(i)s",
                    {"n": name.strip() if name else None, "d": description, "i": workflow_id})
                changed["fields"] = sorted(k for k, v in (("name", name), ("description", description)) if v is not None)
    except psycopg.errors.UniqueViolation as exc:
        raise Conflict("A workflow with that name already exists.", code="workflow_exists") from exc
    if changed:
        await tx.audit("platform.workflow_updated", "platform_workflow", workflow_id,
                       {**changed, "was_enabled": row["status"] == "enabled"})
    return await get(tx, p, workflow_id)


async def versions(tx: Tx, workflow_id: uuid.UUID) -> dict[str, Any]:
    await _load(tx, workflow_id)
    rows = await tx.fetch_all(
        "SELECT v.version, v.summary, v.created_at, v.created_by, u.full_name AS created_by_name "
        "FROM platform_workflow_versions v LEFT JOIN users u ON u.id = v.created_by "
        "WHERE v.org_id = app.current_org() AND v.workflow_id = %(w)s ORDER BY v.version DESC", {"w": workflow_id})
    return {"items": rows, "total": len(rows)}


async def get_version(tx: Tx, workflow_id: uuid.UUID, number: int) -> dict[str, Any]:
    await _load(tx, workflow_id)
    return await _version(tx, workflow_id, number)


async def _graph(tx: Tx, exclude: Any) -> list[definition.GraphNode]:
    rows = await tx.fetch_all(
        "SELECT id, name, trigger_event, emits FROM platform_workflows WHERE org_id = app.current_org() "
        "AND status = 'enabled' AND id <> %(x)s", {"x": exclude})
    return [definition.GraphNode(str(r["id"]), r["name"], r["trigger_event"], frozenset(r["emits"] or ())) for r in rows]


async def enable(tx: Tx, p: Principal, workflow_id: uuid.UUID) -> dict[str, Any]:
    """Enable = a person, freshly authenticated, takes ownership of what will run."""
    if p.api_key_id is not None:
        raise Forbidden("Workflows are enabled by a person, not by an API key.", code="session_required")
    await tx.lock("platform.workflows.enable")  # serialise so two enables cannot jointly close a loop
    row = await _load(tx, workflow_id, lock=True)
    if row["status"] == "archived":
        raise Conflict("An archived workflow cannot be enabled.", code="workflow_archived")
    if row["status"] == "enabled":
        return await get(tx, p, workflow_id)
    version = await _version(tx, workflow_id, row["current_version"])
    analysis = analyse(version["definition"])
    require_action_permissions(p, analysis)
    ctx = await render_context(tx, analysis)
    problems = await reference_problems(tx, analysis, ctx)
    if problems:
        raise Invalid("This workflow refers to things that do not exist here: " + " ".join(problems)[:400],
                      code="unresolved_reference", details={"problems": problems})
    candidate = definition.GraphNode(str(workflow_id), row["name"], analysis.bus_event, frozenset(analysis.emits))
    cycle = definition.find_cycle(candidate, await _graph(tx, workflow_id))
    if cycle is not None:
        names = [n.name for n in cycle] + [row["name"]]
        raise Conflict("Enabling this workflow would create a loop: " + " → ".join(names) + ".", code="workflow_cycle",
                       details={"cycle": [{"id": n.id, "name": n.name, "trigger": n.trigger} for n in cycle]})
    await tx.execute(
        "UPDATE platform_workflows SET status = 'enabled', status_reason = NULL, owner_user_id = %(u)s, enabled_by = %(u)s, "
        " enabled_at = now(), trigger_event = %(te)s, emits = %(em)s WHERE org_id = app.current_org() AND id = %(i)s",
        {"u": p.user_id, "te": analysis.bus_event, "em": sorted(analysis.emits), "i": workflow_id})
    await tx.audit("platform.workflow_enabled", "platform_workflow", workflow_id,
                   {"name": row["name"], "version": row["current_version"], "trigger": analysis.trigger_event,
                    "summary": version["summary"][:500]})
    return await get(tx, p, workflow_id)


async def set_status(tx: Tx, p: Principal, workflow_id: uuid.UUID, status: str, reason: str | None) -> dict[str, Any]:
    row = await _load(tx, workflow_id, lock=True)
    if row["status"] == "archived":
        raise Conflict("The workflow is archived.", code="workflow_archived")
    if status == "disabled" and row["status"] == "draft":
        raise Conflict("The workflow has never been enabled.", code="not_enabled")
    await tx.execute("UPDATE platform_workflows SET status = %(s)s, status_reason = %(r)s "
                     "WHERE org_id = app.current_org() AND id = %(i)s", {"s": status, "r": reason, "i": workflow_id})
    await tx.audit(f"platform.workflow_{status}", "platform_workflow", workflow_id, {"name": row["name"], "reason": reason})
    return await get(tx, p, workflow_id)


# ---------------------------------------------------------------------------------------
# Dry run — what would happen, with no side effects at all
# ---------------------------------------------------------------------------------------


async def sample_event(tx: Tx, analysis: definition.Analysis, event_id: int | None,
                       sample: dict[str, Any] | None) -> dict[str, Any]:
    if event_id is not None:
        row = await tx.fetch_one("SELECT id, type, payload, depth FROM events WHERE org_id = app.current_org() AND id = %(i)s",
                                 {"i": event_id})
        if row is None:
            raise NotFound("Event not found.")
        return {"id": row["id"], "type": row["type"], "payload": dict(row["payload"] or {}), "depth": row["depth"]}
    sample = sample or {}
    payload = sample.get("payload")
    if payload is None:
        spec = catalogue.EVENTS.get(analysis.trigger_event)
        placeholders = {"uuid": "00000000-0000-0000-0000-000000000000", "integer": 0, "date": "2026-01-01", "string": ""}
        payload = {name: placeholders.get(kind, "") for name, (kind, _) in (spec.payload if spec else {}).items()}
    if not isinstance(payload, dict):
        raise Invalid("The sample payload must be an object.")
    return {"id": 0, "type": str(sample.get("type") or analysis.bus_event)[:120], "payload": payload, "depth": 0}


def simulate(analysis: definition.Analysis, event: dict[str, Any], owner: Principal | None) -> dict[str, Any]:
    """Pure: evaluates conditions and renders parameters; touches nothing."""
    context: dict[str, Any] = {"event": event, "steps": {}}
    trigger = analysis.definition.trigger
    matches = event["type"] == analysis.bus_event
    reason = None if matches else f"The workflow listens for '{analysis.trigger_event}', not '{event['type']}'."
    if matches and trigger.where and not expr.truthy(trigger.where, context):
        matches, reason = False, "The trigger condition is false for this event."
    steps: list[dict[str, Any]] = []
    state: dict[str, str] = {}
    unknown: set[str] = set()  # steps whose outputs only exist at run time
    for sid in analysis.order:
        step = analysis.definition.step(sid)
        spec = ACTIONS[step.action]
        entry: dict[str, Any] = {"id": sid, "action": step.action, "needs": list(step.needs),
                                 "required_permission": spec.permission,
                                 "permission_ok": bool(owner and owner.can(spec.permission))}
        refs = {path[1] for path in definition.step_references(step, analysis.params[sid]) if path[0] == "steps"}
        depends_on_runtime = bool(refs & unknown)
        if not matches:
            entry.update(would_run=False, reason="The trigger does not match.")
        elif any(state[n] == "skip" for n in step.needs):
            entry.update(would_run=False, reason="A step it needs would not run.")
        elif step.when and depends_on_runtime:
            entry.update(would_run=None, reason="Depends on the result of an earlier step.")
        elif step.when and not expr.truthy(step.when, context):
            entry.update(would_run=False, reason="Its condition is false.")
        else:
            entry.update(would_run=True, reason=None)
        if entry["would_run"] is False:
            state[sid] = "skip"
        else:
            state[sid] = "run"
            try:
                entry["params"] = redact(engine.step_inputs(analysis, sid, context))
            except expr.ExprError as exc:
                entry.update(params=None, would_run=False, reason=f"Parameters cannot be rendered: {exc}")
                state[sid] = "skip"
                continue
            finally:
                steps.append(entry)
            if step.action == "branch" and not depends_on_runtime:
                context["steps"][sid] = {"status": "succeeded",
                                         "output": {"result": expr.truthy(analysis.params[sid].condition, context)}}  # type: ignore[attr-defined]
                entry["output"] = context["steps"][sid]["output"]
            else:
                unknown.add(sid)
                context["steps"][sid] = {"status": "succeeded", "output": {k: f"‹{sid}.{k}›" for k in spec.outputs}}
            continue
        steps.append(entry)
    return {"matches": matches, "reason": reason, "event": {"type": event["type"], "payload": redact(event["payload"])},
            "steps": steps, "side_effects": "none"}


async def dry_run(tx: Tx, p: Principal, raw: Any, *, event_id: int | None, sample: dict[str, Any] | None,
                  owner_id: Any = None) -> dict[str, Any]:
    analysis = analyse(raw)
    event = await sample_event(tx, analysis, event_id, sample)
    owner = await engine.owner_principal(tx, owner_id or p.user_id)
    out = simulate(analysis, event, owner)
    out["rendering"] = await describe(tx, p, analysis, owner_id)
    return out


# ---------------------------------------------------------------------------------------
# Runs
# ---------------------------------------------------------------------------------------

_RUN_COLUMNS = ("r.id, r.workflow_id, w.name AS workflow_name, r.version, r.trigger_event_id, r.trigger_event_type, "
                "r.event_depth, r.attempt_no, r.retry_of, r.status, r.error_code, r.error, r.elapsed_ms, r.next_wake_at, "
                "r.created_at, r.started_at, r.finished_at")


async def list_runs(tx: Tx, *, workflow_id: uuid.UUID | None, status: str | None, limit: int, offset: int) -> dict[str, Any]:
    if workflow_id is not None:
        await _load(tx, workflow_id)
    rows = await tx.fetch_all(
        f"SELECT {_RUN_COLUMNS}, count(*) OVER () AS total FROM platform_workflow_runs r "  # noqa: S608
        "JOIN platform_workflows w ON w.org_id = r.org_id AND w.id = r.workflow_id "
        "WHERE r.org_id = app.current_org() AND (%(w)s::uuid IS NULL OR r.workflow_id = %(w)s) "
        "AND (%(s)s::text IS NULL OR r.status = %(s)s) ORDER BY r.created_at DESC, r.id LIMIT %(l)s OFFSET %(o)s",
        {"w": workflow_id, "s": status, "l": limit, "o": offset})
    total = rows[0]["total"] if rows else 0
    for row in rows:
        row.pop("total")
    return {"items": rows, "total": total}


async def get_run(tx: Tx, run_id: uuid.UUID) -> dict[str, Any]:
    row = await tx.fetch_one(
        f"SELECT {_RUN_COLUMNS}, r.trigger_payload FROM platform_workflow_runs r "  # noqa: S608
        "JOIN platform_workflows w ON w.org_id = r.org_id AND w.id = r.workflow_id "
        "WHERE r.org_id = app.current_org() AND r.id = %(i)s", {"i": run_id})
    if row is None:
        raise NotFound("Run not found.")
    row["trigger_payload"] = redact(row["trigger_payload"])
    row["steps"] = await tx.fetch_all(
        "SELECT step_id, action, position, status, attempts, input, output, error_code, error, resume_at, carried_from, "
        " started_at, finished_at, duration_ms FROM platform_workflow_steps "
        "WHERE org_id = app.current_org() AND run_id = %(i)s ORDER BY position", {"i": run_id})
    return row


async def retry_run(tx: Tx, p: Principal, run_id: uuid.UUID) -> dict[str, Any]:
    """A new attempt for the same event. Steps that already succeeded are carried over, not repeated."""
    run = await tx.fetch_one("SELECT * FROM platform_workflow_runs WHERE org_id = app.current_org() AND id = %(i)s FOR UPDATE",
                             {"i": run_id})
    if run is None:
        raise NotFound("Run not found.")
    if run["status"] not in ("failed", "timed_out", "stopped"):
        raise Conflict("Only a failed, timed-out or stopped run can be retried.", code="run_not_retryable")
    if run["error_code"] == "event_depth_exceeded":
        raise Conflict("This run was stopped by the automation depth limit and cannot be retried.", code="run_not_retryable")
    workflow = await _load(tx, run["workflow_id"])
    if workflow["status"] != "enabled":
        raise Conflict("Enable the workflow before retrying its runs.", code="workflow_not_enabled")
    attempt = int(await tx.fetch_val(
        "SELECT max(attempt_no) FROM platform_workflow_runs WHERE org_id = app.current_org() AND workflow_id = %(w)s "
        "AND trigger_event_id = %(e)s", {"w": run["workflow_id"], "e": run["trigger_event_id"]})) + 1
    new = await tx.fetch_one(
        "INSERT INTO platform_workflow_runs (org_id, workflow_id, version, trigger_event_id, trigger_event_type, "
        " trigger_payload, event_depth, attempt_no, retry_of, requested_by) VALUES (app.current_org(), %(w)s, %(v)s, %(e)s, "
        " %(t)s, %(p)s, %(d)s, %(a)s, %(r)s, %(u)s) RETURNING id",
        {"w": run["workflow_id"], "v": run["version"], "e": run["trigger_event_id"], "t": run["trigger_event_type"],
         "p": J(run["trigger_payload"]), "d": run["event_depth"], "a": attempt, "r": run_id, "u": p.user_id})
    assert new is not None
    await tx.execute(
        "INSERT INTO platform_workflow_steps (org_id, run_id, step_id, action, position, status, attempts, input, output, "
        " carried_from, started_at, finished_at, duration_ms) "
        "SELECT org_id, %(n)s, step_id, action, position, status, attempts, input, output, run_id, started_at, finished_at, "
        " duration_ms FROM platform_workflow_steps WHERE org_id = app.current_org() AND run_id = %(o)s "
        "AND status IN ('succeeded', 'awaiting_confirmation')", {"n": new["id"], "o": run_id})
    await tx.enqueue(engine.RUN_JOB, {"run_id": str(new["id"])}, dedupe_key=f"{new['id']}:0")
    await tx.audit("platform.workflow_run_retried", "platform_workflow_run", new["id"],
                   {"workflow_id": str(run["workflow_id"]), "retry_of": str(run_id), "attempt_no": attempt})
    return await get_run(tx, new["id"])


# ---------------------------------------------------------------------------------------
# Proposals: the person's decision
# ---------------------------------------------------------------------------------------


async def list_proposals(tx: Tx, *, status: str | None, limit: int, offset: int) -> dict[str, Any]:
    rows = await tx.fetch_all(
        "SELECT pp.id, pp.workflow_id, w.name AS workflow_name, pp.run_id, pp.step_id, pp.owner_user_id, pp.journal, "
        " pp.amount_minor, pp.narration, pp.status, pp.journal_proposal_id, pp.approval_request_id, pp.decided_by, "
        " pp.decided_at, pp.decline_reason, pp.created_at, ar.status AS approval_status, count(*) OVER () AS total "
        "FROM platform_proposals pp JOIN platform_workflows w ON w.org_id = pp.org_id AND w.id = pp.workflow_id "
        "LEFT JOIN approval_requests ar ON ar.org_id = pp.org_id AND ar.id = pp.approval_request_id "
        "WHERE pp.org_id = app.current_org() AND (%(s)s::text IS NULL OR pp.status = %(s)s) "
        "ORDER BY pp.created_at DESC, pp.id LIMIT %(l)s OFFSET %(o)s", {"s": status, "l": limit, "o": offset})
    total = rows[0]["total"] if rows else 0
    for row in rows:
        row.pop("total")
    return {"items": rows, "total": total}


async def _parked(tx: Tx, proposal_id: uuid.UUID) -> dict[str, Any]:
    row = await tx.fetch_one("SELECT * FROM platform_proposals WHERE org_id = app.current_org() AND id = %(i)s FOR UPDATE",
                             {"i": proposal_id})
    if row is None:
        raise NotFound("Proposal not found.")
    if row["status"] != "awaiting_confirmation":
        raise Conflict(f"This proposal is already {row['status']}.", code="already_decided")
    return row


async def _settle_step(tx: Tx, proposal: dict[str, Any], status: str, output: dict[str, Any], error: str | None) -> None:
    await tx.execute(
        "UPDATE platform_workflow_steps SET status = %(s)s, output = coalesce(output, '{}'::jsonb) || %(o)s, error = %(e)s, "
        " error_code = %(ec)s WHERE org_id = app.current_org() AND run_id = %(r)s AND step_id = %(sid)s "
        "AND status = 'awaiting_confirmation'",
        {"s": status, "o": J(output), "e": error, "ec": "declined" if status == "failed" else None,
         "r": proposal["run_id"], "sid": proposal["step_id"]})
    await tx.execute(
        "UPDATE platform_workflow_runs r SET status = CASE "
        "  WHEN EXISTS (SELECT 1 FROM platform_workflow_steps s WHERE s.org_id = r.org_id AND s.run_id = r.id "
        "               AND s.status = 'awaiting_confirmation') THEN 'awaiting_confirmation' "
        "  WHEN EXISTS (SELECT 1 FROM platform_workflow_steps s WHERE s.org_id = r.org_id AND s.run_id = r.id "
        "               AND s.status = 'failed') THEN 'failed' ELSE 'succeeded' END "
        "WHERE r.org_id = app.current_org() AND r.id = %(r)s AND r.status = 'awaiting_confirmation'", {"r": proposal["run_id"]})


async def confirm_proposal(tx: Tx, p: Principal, proposal_id: uuid.UUID) -> dict[str, Any]:
    """The person adopts the proposal as their own and it enters the normal approval path."""
    if p.api_key_id is not None or p.session_id is None:
        raise Forbidden("A person must confirm this from an interactive session.", code="session_required")
    proposal = await _parked(tx, proposal_id)
    journal = JournalIn.model_validate(proposal["journal"])
    submitted = await ledger.propose_journal(tx, p, journal)
    await tx.execute(
        "UPDATE platform_proposals SET status = 'submitted', journal_proposal_id = %(jp)s, approval_request_id = %(ar)s, "
        " decided_by = %(u)s, decided_at = now() WHERE org_id = app.current_org() AND id = %(i)s",
        {"jp": submitted["id"], "ar": submitted["approval_request_id"], "u": p.user_id, "i": proposal_id})
    await _settle_step(tx, proposal, "succeeded",
                       {"status": "confirmed", "approval_request_id": str(submitted["approval_request_id"])}, None)
    await tx.audit("platform.proposal_confirmed", "platform_proposal", proposal_id,
                   {"workflow_id": str(proposal["workflow_id"]), "run_id": str(proposal["run_id"]),
                    "amount_minor": proposal["amount_minor"], "approval_request_id": str(submitted["approval_request_id"]),
                    "approval_status": submitted.get("approval_status")})
    await tx.emit("platform.proposal_confirmed", {"proposal_id": str(proposal_id), "amount_minor": proposal["amount_minor"],
                                                  "approval_request_id": str(submitted["approval_request_id"])})
    return {"id": proposal_id, "status": "submitted", "journal_proposal_id": submitted["id"],
            "approval_request_id": submitted["approval_request_id"], "approval_status": submitted.get("approval_status"),
            "journal_status": submitted.get("status"), "posted_entry_id": submitted.get("posted_entry_id")}


async def decline_proposal(tx: Tx, p: Principal, proposal_id: uuid.UUID, reason: str) -> dict[str, Any]:
    proposal = await _parked(tx, proposal_id)
    await tx.execute("UPDATE platform_proposals SET status = 'declined', decided_by = %(u)s, decided_at = now(), "
                     "decline_reason = %(r)s WHERE org_id = app.current_org() AND id = %(i)s",
                     {"u": p.user_id, "r": reason[:500], "i": proposal_id})
    await _settle_step(tx, proposal, "failed", {"status": "declined"}, "Declined by a person.")
    await tx.audit("platform.proposal_declined", "platform_proposal", proposal_id,
                   {"workflow_id": str(proposal["workflow_id"]), "run_id": str(proposal["run_id"])})
    await tx.emit("platform.proposal_declined", {"proposal_id": str(proposal_id)})
    return {"id": proposal_id, "status": "declined"}


async def list_annotations(tx: Tx, *, subject_type: str | None, subject_id: str | None, limit: int, offset: int) -> dict[str, Any]:
    rows = await tx.fetch_all(
        "SELECT id, subject_type, subject_id, kind, key, value, workflow_id, run_id, created_at, updated_at, "
        " count(*) OVER () AS total FROM platform_annotations WHERE org_id = app.current_org() "
        "AND (%(st)s::text IS NULL OR subject_type = %(st)s) AND (%(sid)s::text IS NULL OR subject_id = %(sid)s) "
        "ORDER BY updated_at DESC, id LIMIT %(l)s OFFSET %(o)s",
        {"st": subject_type, "sid": subject_id, "l": limit, "o": offset})
    total = rows[0]["total"] if rows else 0
    for row in rows:
        row.pop("total")
    return {"items": rows, "total": total}


async def event_catalogue(tx: Tx) -> list[dict[str, Any]]:
    observed = {r["type"] for r in await tx.fetch_all(
        "SELECT DISTINCT type FROM (SELECT type FROM events WHERE org_id = app.current_org() ORDER BY id DESC LIMIT 2000) e")}
    out = [catalogue.event_entry(spec, observed=spec.type in observed) for spec in catalogue.EVENTS.values()]
    for name in sorted(observed - set(catalogue.EVENTS) - {SCHEDULE_EVENT}):
        out.append({"type": name, "title": name, "description": "Seen in this workspace; not documented.",
                    "module": name.split(".", 1)[0], "payload": [], "amount_field": None, "documented": False,
                    "observed": True, "plugin_scope": catalogue.plugin_scope_for_event(name)})
    return out
