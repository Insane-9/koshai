"""Executors for the action catalogue.

Each executor receives a :class:`StepContext` (the step's own tenant transaction, a principal
that holds *only* the permission the action needs, the triggering event) and the step's
rendered parameters, and returns a :class:`StepResult`. Executors never commit, never open
their own ledger path and never emit events themselves — the engine persists the result,
emits the declared events with causation and audits the step, all in the same transaction.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from pydantic import ValidationError

from koshai.core.container import Container
from koshai.core.db import J, Tx
from koshai.core.deps import Principal
from koshai.core.errors import Invalid, NotFound
from koshai.core.mailer import Mail
from koshai.core.money import MAX_MINOR, format_inr
from koshai.modules.ledger import service as ledger
from koshai.modules.ledger.service import JournalIn
from koshai.modules.platform import capabilities, plugins
from koshai.modules.platform.catalogue import ACTIONS
from koshai.modules.platform.common import clean_block, clean_line, today_ist

MAX_NOTIFY_RECIPIENTS = 200
MAX_EMAIL_RECIPIENTS = 50
_LINK = re.compile(r"/[A-Za-z0-9/_\-?=&.%:]{0,199}\Z")


class TransientError(Exception):
    """The step may succeed if tried again (mail relay down, upstream busy)."""


@dataclass(slots=True)
class StepContext:
    c: Container
    tx: Tx
    principal: Principal  # the workflow owner, narrowed to the one permission this action needs
    workflow: dict[str, Any]
    run: dict[str, Any]
    step_id: str
    event: dict[str, Any]  # {"id", "type", "payload", "depth"}

    @property
    def origin(self) -> dict[str, Any]:
        return {"workflow_id": str(self.workflow["id"]), "run_id": str(self.run["id"])}


@dataclass(slots=True)
class StepResult:
    output: dict[str, Any]
    status: str = "succeeded"  # or "awaiting_confirmation"
    events: list[tuple[str, dict[str, Any]]] = field(default_factory=list)


Executor = Callable[[StepContext, dict[str, Any]], Awaitable[StepResult]]


async def resolve_members(tx: Tx, recipients: list[dict[str, Any]], owner_id: uuid.UUID) -> dict[uuid.UUID, dict[str, Any]]:
    """Recipients → active members of THIS workspace. Anyone else simply does not resolve."""
    wanted_users = [uuid.UUID(str(r["ref"])) for r in recipients if r["type"] == "user"]
    if any(r["type"] == "owner" for r in recipients):
        wanted_users.append(owner_id)
    roles = [r["ref"] for r in recipients if r["type"] == "role"]
    perms = [r["ref"] for r in recipients if r["type"] == "permission"]
    perm_grants = sorted({g for p in perms for g in ("*", p, p.split(".", 1)[0] + ".*")}) if perms else []
    rows = await tx.fetch_all(
        "SELECT m.user_id, u.email, u.full_name FROM memberships m "
        "JOIN users u ON u.id = m.user_id JOIN roles r ON r.org_id = m.org_id AND r.id = m.role_id "
        "WHERE m.org_id = app.current_org() AND m.status = 'active' AND (m.expires_at IS NULL OR m.expires_at > now()) "
        "AND u.status = 'active' AND r.key <> 'auditor' AND ("
        "  m.user_id = ANY (%(users)s) OR r.key = ANY (%(roles)s) "
        "  OR EXISTS (SELECT 1 FROM role_permissions rp WHERE rp.role_id = r.id AND rp.permission = ANY (%(perms)s))) "
        "ORDER BY m.created_at LIMIT 500",
        {"users": wanted_users, "roles": roles, "perms": perm_grants})
    return {r["user_id"]: r for r in rows}


async def _notify(ctx: StepContext, p: dict[str, Any]) -> StepResult:
    members = await resolve_members(ctx.tx, p["to"], ctx.workflow["owner_user_id"])
    if len(members) > MAX_NOTIFY_RECIPIENTS:
        raise Invalid(f"A notification can reach at most {MAX_NOTIFY_RECIPIENTS} people.", code="too_many_recipients")
    title = clean_line(str(p.get("title") or ""), 140) or "Workflow notification"
    body = clean_block(str(p.get("body") or ""), 1000) or None
    link = str(p["link"]) if p.get("link") and _LINK.match(str(p["link"])) else None
    for user_id in members:
        await ctx.tx.execute(
            "INSERT INTO notifications (org_id, user_id, kind, severity, title, body, link) "
            "VALUES (app.current_org(), %(u)s, 'workflow.notify', %(s)s, %(t)s, %(b)s, %(l)s)",
            {"u": user_id, "s": p.get("severity") or "info", "t": title, "b": body, "l": link})
    return StepResult({"recipients": len(members)},
                      events=[("platform.notification_sent", {**ctx.origin, "step_id": ctx.step_id,
                                                              "recipients": len(members)})])


async def _email(ctx: StepContext, p: dict[str, Any]) -> StepResult:
    members = await resolve_members(ctx.tx, p["to"], ctx.workflow["owner_user_id"])
    if len(members) > MAX_EMAIL_RECIPIENTS:
        raise Invalid(f"An email step can reach at most {MAX_EMAIL_RECIPIENTS} members.", code="too_many_recipients")
    subject = clean_line(str(p.get("subject") or ""), 150) or "Workflow notification"
    body = clean_block(str(p.get("body") or ""), 4000)
    footer = f"\n\n—\nSent by the workflow “{clean_line(ctx.workflow['name'], 120)}” in KoshAI."
    for member in members.values():
        try:
            await ctx.c.mailer.send(Mail(to=member["email"], subject=subject, body=body + footer))
        except OSError as exc:  # smtplib errors are OSError subclasses
            raise TransientError(f"mail relay unavailable ({type(exc).__name__})") from exc
    return StepResult({"recipients": len(members)},
                      events=[("platform.email_sent", {**ctx.origin, "step_id": ctx.step_id, "recipients": len(members)})])


async def _webhook(ctx: StepContext, p: dict[str, Any]) -> StepResult:
    delivery_id = await plugins.queue_workflow_delivery(
        ctx.tx, uuid.UUID(str(p["plugin_id"])), trigger_event=ctx.event["type"], run_id=ctx.run["id"],
        workflow_id=ctx.workflow["id"], step_id=ctx.step_id, event_id=ctx.event["id"], data=dict(p.get("data") or {}))
    return StepResult({"delivery_id": str(delivery_id)})


async def _create_capture_draft(ctx: StepContext, p: dict[str, Any]) -> StepResult:
    text = clean_block(str(p.get("text") or ""), 4000)
    if not text:
        raise Invalid("There is no text to capture.", code="empty_text")
    out = await capabilities.create_capture_draft(
        ctx.c, ctx.principal, text=text, client_id=f"wf-{ctx.run['id']}-{ctx.step_id}")
    return StepResult(out, events=[("capture.draft_created", {"draft_id": out["draft_id"], "source": "sync", **ctx.origin})])


def _amount(value: Any, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0 or value > MAX_MINOR:
        raise Invalid(f"{where} did not resolve to a positive whole number of paise.", code="invalid_amount")
    return value


def build_journal(ctx_origin: dict[str, Any], p: dict[str, Any]) -> JournalIn:
    lines = []
    for index, line in enumerate(p["lines"], start=1):
        side = "debit_minor" if line.get("debit_minor") is not None else "credit_minor"
        lines.append({"account": line["account"], side: _amount(line[side], f"Line {index} amount"),
                      "memo": clean_line(str(line["memo"]), 200) or None if line.get("memo") else None})
    raw_date = p.get("entry_date") or "today"
    try:
        entry_date = today_ist() if raw_date == "today" else date.fromisoformat(str(raw_date)[:10])
    except ValueError as exc:
        raise Invalid("The entry date did not resolve to a date.", code="invalid_date") from exc
    try:
        return JournalIn(entry_date=entry_date, narration=clean_line(str(p.get("narration") or ""), 300), lines=lines,
                         metadata={"proposed_by": "workflow", **ctx_origin})
    except ValidationError as exc:
        raise Invalid("The proposed journal is not valid: " + "; ".join(e["msg"] for e in exc.errors()[:3]),
                      code="invalid_journal") from exc


async def would_self_approve(tx: Tx, user_id: uuid.UUID) -> bool:
    """Mirror of the approval engine's solo rule: the submitter is the only controlling member."""
    row = await tx.fetch_one(
        "SELECT app.controlling_member_count() AS n, app.is_controlling_member(%(u)s) AS me", {"u": user_id})
    return bool(row and row["n"] <= 1 and row["me"])


async def _propose_journal(ctx: StepContext, p: dict[str, Any]) -> StepResult:
    journal = build_journal(ctx.origin, p)
    await ledger.resolve_accounts(ctx.tx, {line.account for line in journal.lines})
    payload = journal.model_dump(mode="json")
    base = {"w": ctx.workflow["id"], "r": ctx.run["id"], "s": ctx.step_id, "o": ctx.principal.user_id,
            "j": J(payload), "a": journal.total_minor, "n": journal.narration}
    insert = ("INSERT INTO platform_proposals (org_id, workflow_id, run_id, step_id, owner_user_id, journal, amount_minor, "
              " narration, status, journal_proposal_id, approval_request_id) VALUES (app.current_org(), %(w)s, %(r)s, "
              " %(s)s, %(o)s, %(j)s, %(a)s, %(n)s, %(st)s, %(jp)s, %(ar)s) RETURNING id")
    if await would_self_approve(ctx.tx, ctx.principal.user_id):
        # Submitting now would be approved and posted on the spot by the engine's solo rule. A workflow
        # must never be the reason money moves, so the proposal is parked until a person confirms it.
        proposal_id = await ctx.tx.fetch_val(insert, {**base, "st": "awaiting_confirmation", "jp": None, "ar": None})
        for user_id in await resolve_members(ctx.tx, [{"type": "owner"}], ctx.workflow["owner_user_id"]):
            await ctx.tx.execute(
                "INSERT INTO notifications (org_id, user_id, kind, severity, title, body, link) "
                "VALUES (app.current_org(), %(u)s, 'workflow.proposal', 'info', 'A workflow proposed a journal', %(b)s, "
                " '/workflows')",
                {"u": user_id, "b": f"{journal.narration[:150]} · {format_inr(journal.total_minor)} — confirm or decline."})
        return StepResult(
            {"proposal_id": str(proposal_id), "status": "awaiting_confirmation", "approval_request_id": None,
             "amount_minor": journal.total_minor},
            status="awaiting_confirmation",
            events=[("platform.proposal_parked", {**ctx.origin, "proposal_id": str(proposal_id),
                                                  "amount_minor": journal.total_minor})])
    submitted = await ledger.propose_journal(ctx.tx, ctx.principal, journal)
    if submitted.get("approval_status") != "pending" or submitted.get("status") != "pending":
        # Defence in depth: whatever the engine decided, a workflow's proposal may not come back resolved.
        raise RuntimeError("a workflow proposal must wait for a human decision")
    proposal_id = await ctx.tx.fetch_val(insert, {**base, "st": "submitted", "jp": submitted["id"],
                                                  "ar": submitted["approval_request_id"]})
    return StepResult({"proposal_id": str(proposal_id), "status": "pending_approval",
                       "approval_request_id": str(submitted["approval_request_id"]), "amount_minor": journal.total_minor})


async def _request_approval_reminder(ctx: StepContext, p: dict[str, Any]) -> StepResult:
    try:
        request_id = uuid.UUID(str(p.get("request_id")))
    except ValueError as exc:
        raise Invalid("request_id did not resolve to an approval request id.", code="invalid_reference") from exc
    request = await ctx.tx.fetch_one(
        "SELECT r.id, r.title, r.status, s.approver_ids FROM approval_requests r "
        "LEFT JOIN approval_steps s ON s.org_id = r.org_id AND s.request_id = r.id AND s.status = 'active' "
        "WHERE r.org_id = app.current_org() AND r.id = %(i)s", {"i": request_id})
    if request is None:
        raise NotFound("Approval request not found.")
    if request["status"] != "pending" or not request["approver_ids"]:
        return StepResult({"reminded": 0, "status": request["status"]})
    message = clean_line(str(p.get("message") or ""), 300)
    for user_id in request["approver_ids"]:
        await ctx.tx.execute(
            "INSERT INTO notifications (org_id, user_id, kind, severity, title, body, link) "
            "VALUES (app.current_org(), %(u)s, 'approval.reminder', 'info', 'Reminder: approval needed', %(b)s, %(l)s)",
            {"u": user_id, "b": (request["title"] + (f" — {message}" if message else ""))[:1000],
             "l": f"/approvals/{request_id}"})
    count = len(request["approver_ids"])
    return StepResult({"reminded": count, "status": "pending"},
                      events=[("platform.approval_reminder_sent", {**ctx.origin, "request_id": str(request_id),
                                                                   "recipients": count})])


async def _annotate(ctx: StepContext, p: dict[str, Any], kind: str, key: str, value: Any) -> str:
    subject_id = clean_line(str(p.get("subject_id") or ""), 100)
    if not subject_id:
        raise Invalid("subject_id did not resolve to a value.", code="invalid_reference")
    return str(await ctx.tx.fetch_val(
        "INSERT INTO platform_annotations (org_id, subject_type, subject_id, kind, key, value, workflow_id, run_id) "
        "VALUES (app.current_org(), %(st)s, %(sid)s, %(k)s, %(key)s, %(v)s, %(w)s, %(r)s) "
        "ON CONFLICT (org_id, subject_type, subject_id, kind, key) DO UPDATE SET value = EXCLUDED.value, "
        " workflow_id = EXCLUDED.workflow_id, run_id = EXCLUDED.run_id RETURNING id",
        {"st": p["subject_type"], "sid": subject_id, "k": kind, "key": key, "v": J(value), "w": ctx.workflow["id"],
         "r": ctx.run["id"]}))


async def _add_tag(ctx: StepContext, p: dict[str, Any]) -> StepResult:
    annotation_id = await _annotate(ctx, p, "tag", p["tag"], True)
    return StepResult({"annotation_id": annotation_id},
                      events=[("platform.tag_added", {**ctx.origin, "subject_type": p["subject_type"],
                                                      "subject_id": clean_line(str(p["subject_id"]), 100), "tag": p["tag"]})])


async def _set_metadata(ctx: StepContext, p: dict[str, Any]) -> StepResult:
    value = p.get("value")
    if isinstance(value, str):
        value = clean_block(value, 500)
    elif not isinstance(value, int | bool) and value is not None:
        value = None
    annotation_id = await _annotate(ctx, p, "metadata", p["key"], value)
    return StepResult({"annotation_id": annotation_id},
                      events=[("platform.metadata_set", {**ctx.origin, "subject_type": p["subject_type"],
                                                         "subject_id": clean_line(str(p["subject_id"]), 100),
                                                         "key": p["key"]})])


# `delay` and `branch` are pure control flow and are handled by the engine itself.
EXECUTORS: dict[str, Executor] = {
    "notify": _notify,
    "email": _email,
    "webhook": _webhook,
    "create_capture_draft": _create_capture_draft,
    "propose_journal": _propose_journal,
    "request_approval_reminder": _request_approval_reminder,
    "add_tag": _add_tag,
    "set_metadata": _set_metadata,
}
ENGINE_ACTIONS = frozenset({"delay", "branch"})

if set(EXECUTORS) | ENGINE_ACTIONS != set(ACTIONS):  # pragma: no cover - a build-time invariant
    raise RuntimeError("the action catalogue and its executors are out of step")
