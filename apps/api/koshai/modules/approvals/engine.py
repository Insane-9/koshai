"""Approval engine — the only route from "someone wants this" to "it happened".

    request = await approvals.submit(tx, principal, Submission(
        subject_type="bill", subject_id=bill_id, title="Bill ACME/1042 · ₹1,18,000",
        amount_minor=11_800_000, entity_id=..., cost_center_id=..., payload=bill_snapshot))

    @approvals.on_approved("bill")
    async def post_bill(tx: Tx, request: dict, actor: Principal | None) -> None:
        ...  # runs INSIDE the approving transaction; raise to veto the approval

Resolution order
  1. Solo: the submitter is the ONLY controlling member -> approved at once, marked
     'solo_self_approved' in the audit trail.
  2. First matching active policy              -> its steps (any / all / quorum, sequential).
  3. No policy                                 -> default dual control: any other approver.

Guarantees
  * Maker ≠ checker whenever more than one controlling member exists.
  * Each decision quotes the request ``version`` (optimistic lock): two approvers clicking at
    the same instant cannot both complete the same step.
  * One hop of delegation only; nobody signs twice for the same step, in person or by proxy.
  * A vacant, suspended or over-limit approver falls through to the escalation proxy, then to
    the owners. A request is never stranded.
  * The approved handler runs in the same transaction as the final decision — the approval
    and its effect commit together or not at all.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from koshai.core import jsonio
from koshai.core.db import J, Tx
from koshai.core.deps import Principal
from koshai.core.errors import Conflict, Forbidden, Invalid, NotFound
from koshai.core.money import format_inr

Handler = Callable[[Tx, dict[str, Any], Principal | None], Awaitable[None]]

_APPROVED: dict[str, Handler] = {}
_REJECTED: dict[str, Handler] = {}

# Subjects that always need a fresh authenticator check from the approver.
# Default dual control: anyone else who may approve (any role carrying approvals.decide).
DEFAULT_STEP: dict[str, Any] = {"mode": "any", "approvers": [{"type": "any_approver"}]}

SENSITIVE_SUBJECTS = frozenset({"vendor_bank_change", "period_reopen", "payroll_run", "salary_advance"})
DEFAULT_STEP_UP_THRESHOLD_MINOR = 10_000_000  # ₹1,00,000 — overridable per workspace (settings.step_up_threshold_minor)
DEFAULT_ESCALATION_HOURS = 48
REMIND_AGAIN_HOURS = 20


def on_approved(subject_type: str) -> Callable[[Handler], Handler]:
    def register(fn: Handler) -> Handler:
        if subject_type in _APPROVED and _APPROVED[subject_type] is not fn:
            raise RuntimeError(f"duplicate approval handler for {subject_type}")
        _APPROVED[subject_type] = fn
        return fn

    return register


def on_rejected(subject_type: str) -> Callable[[Handler], Handler]:
    def register(fn: Handler) -> Handler:
        _REJECTED[subject_type] = fn
        return fn

    return register


@dataclass(slots=True)
class Submission:
    subject_type: str
    subject_id: uuid.UUID
    title: str
    amount_minor: int = 0
    currency: str = "INR"
    entity_id: uuid.UUID | None = None
    cost_center_id: uuid.UUID | None = None
    summary: dict[str, Any] = field(default_factory=dict)  # what approvers see; deterministic data only
    payload: Any = None  # hashed; lets the handler prove the subject did not change after approval


def payload_hash(payload: Any) -> bytes:
    return hashlib.sha256(jsonio.dumps(payload, sort_keys=True, default=str)).digest()


def assert_unchanged(request: dict[str, Any], payload: Any) -> None:
    """Call from an approved-handler: refuse to act if the subject was edited after submission."""
    if bytes(request["payload_hash"]) != payload_hash(payload):
        raise Conflict("This item changed after it was submitted for approval. Resubmit it.", code="payload_changed")


# ---------------------------------------------------------------------------------------
# Approver resolution
# ---------------------------------------------------------------------------------------

_ELIGIBLE_SQL = """
SELECT m.user_id
  FROM memberships m JOIN roles r ON r.org_id = m.org_id AND r.id = m.role_id
 WHERE m.org_id = app.current_org() AND m.status = 'active'
   AND (m.expires_at IS NULL OR m.expires_at > now())
   AND (m.approval_limit_minor IS NULL OR m.approval_limit_minor >= %(amount)s)
   AND (m.entity_scope IS NULL OR %(entity)s::uuid IS NULL OR %(entity)s::uuid = ANY (m.entity_scope))
   AND EXISTS (SELECT 1 FROM role_permissions rp WHERE rp.role_id = r.id
                AND rp.permission IN ('*', 'approvals.decide', 'approvals.*'))
"""


async def _eligible(tx: Tx, amount: int, entity_id: uuid.UUID | None) -> set[uuid.UUID]:
    rows = await tx.fetch_all(_ELIGIBLE_SQL, {"amount": amount, "entity": entity_id})
    return {r["user_id"] for r in rows}


async def _owners(tx: Tx) -> list[uuid.UUID]:
    rows = await tx.fetch_all(
        "SELECT m.user_id FROM memberships m JOIN roles r ON r.org_id = m.org_id AND r.id = m.role_id "
        "WHERE m.org_id = app.current_org() AND m.status = 'active' AND r.key = 'owner' ORDER BY m.created_at")
    return [r["user_id"] for r in rows]


async def fallback_approvers(tx: Tx, exclude: set[uuid.UUID], *, submitter: uuid.UUID | None = None) -> list[uuid.UUID]:
    """Escalation proxy first, then owners — used for vacant seats, timeouts and departures.

    If that leaves nobody because the workspace has shrunk back to the submitter alone (they
    are now the sole controlling member), the submitter is returned: ``decide`` lets them
    confirm their own request in that one situation and marks it as a solo self-approval.
    """
    proxy = await tx.fetch_val("SELECT escalation_proxy_user_id FROM organizations WHERE id = app.current_org()")
    active = {r["user_id"] for r in await tx.fetch_all(
        "SELECT user_id FROM memberships WHERE org_id = app.current_org() AND status = 'active' "
        "AND (expires_at IS NULL OR expires_at > now())")}
    out: list[uuid.UUID] = []
    if proxy and proxy in active and proxy not in exclude:
        out.append(proxy)
    out += [o for o in await _owners(tx) if o not in exclude and o not in out]
    if not out and submitter is not None and await _is_sole_controller(tx, submitter):
        out = [submitter]
    return out


async def _is_sole_controller(tx: Tx, user_id: uuid.UUID) -> bool:
    row = await tx.fetch_one(
        "SELECT app.controlling_member_count() AS n, app.is_controlling_member(%(u)s) AS me", {"u": user_id})
    return bool(row and row["n"] <= 1 and row["me"])


_fallback = fallback_approvers  # backwards-compatible alias


async def _manager_of(tx: Tx, user_id: uuid.UUID) -> uuid.UUID | None:
    """Walk up the reporting line from the user's position to the first occupied seat."""
    row = await tx.fetch_one(
        "WITH RECURSIVE chain AS ("
        "  SELECT p.id, p.reports_to_id, 0 AS depth FROM positions p "
        "   WHERE p.org_id = app.current_org() AND p.holder_user_id = %(u)s AND p.status = 'active' "
        "  UNION ALL "
        "  SELECT up.id, up.reports_to_id, c.depth + 1 FROM chain c "
        "    JOIN positions up ON up.org_id = app.current_org() AND up.id = c.reports_to_id WHERE c.depth < 32) "
        "SELECT p.holder_user_id FROM chain c JOIN positions p ON p.id = c.id "
        " WHERE c.depth > 0 AND p.holder_user_id IS NOT NULL AND p.holder_user_id <> %(u)s AND p.status = 'active' "
        " ORDER BY c.depth LIMIT 1",
        {"u": user_id},
    )
    return row["holder_user_id"] if row else None


async def _cost_center_owner(tx: Tx, node_id: uuid.UUID | None) -> uuid.UUID | None:
    if node_id is None:
        return None
    row = await tx.fetch_one(
        "WITH RECURSIVE up AS ("
        "  SELECT n.id, n.parent_id, n.owner_user_id, 0 AS depth FROM org_nodes n "
        "   WHERE n.org_id = app.current_org() AND n.id = %(n)s "
        "  UNION ALL "
        "  SELECT p.id, p.parent_id, p.owner_user_id, up.depth + 1 FROM up "
        "    JOIN org_nodes p ON p.org_id = app.current_org() AND p.id = up.parent_id WHERE up.depth < 32) "
        "SELECT owner_user_id FROM up WHERE owner_user_id IS NOT NULL ORDER BY depth LIMIT 1",
        {"n": node_id},
    )
    return row["owner_user_id"] if row else None


async def resolve_approvers(tx: Tx, spec: list[dict[str, Any]], request: dict[str, Any], *, sod: bool) -> list[uuid.UUID]:
    """Turn a step's approver spec (roles, positions, relations) into concrete people, right now."""
    eligible = await _eligible(tx, request["amount_minor"], request["entity_id"])
    submitter: uuid.UUID = request["submitted_by"]
    found: list[uuid.UUID] = []
    for item in spec:
        kind, ref = item.get("type"), item.get("ref")
        users: list[uuid.UUID] = []
        if kind == "role" and ref:
            users = [r["user_id"] for r in await tx.fetch_all(
                "SELECT m.user_id FROM memberships m JOIN roles r ON r.org_id = m.org_id AND r.id = m.role_id "
                "WHERE m.org_id = app.current_org() AND r.key = %(k)s AND m.status = 'active'", {"k": ref})]
        elif kind == "user" and ref:
            users = [uuid.UUID(str(ref))]
        elif kind == "position" and ref:
            row = await tx.fetch_one(
                "SELECT holder_user_id, approval_limit_minor FROM positions "
                "WHERE org_id = app.current_org() AND id = %(p)s AND status = 'active'", {"p": ref})
            if row and row["holder_user_id"] and (
                    row["approval_limit_minor"] is None or row["approval_limit_minor"] >= request["amount_minor"]):
                users = [row["holder_user_id"]]
        elif kind == "manager_of_submitter":
            manager = await _manager_of(tx, submitter)
            users = [manager] if manager else []
        elif kind == "cost_center_owner":
            owner = await _cost_center_owner(tx, request["cost_center_id"])
            users = [owner] if owner else []
        elif kind == "any_approver":
            # Everyone who may approve at this amount and entity — system or custom role alike.
            users = sorted(eligible, key=str)
        for user in users:
            if user in eligible and user not in found and not (sod and user == submitter):
                found.append(user)
    if not found:
        found = await fallback_approvers(tx, {submitter} if sod else set(), submitter=submitter)
    return found


def _policy_matches(policy: dict[str, Any], sub: Submission) -> bool:
    cond = policy["conditions"] or {}
    lo, hi = cond.get("min_amount_minor"), cond.get("max_amount_minor")
    if lo is not None and sub.amount_minor < int(lo):
        return False
    if hi is not None and sub.amount_minor > int(hi):
        return False
    entities = cond.get("entity_ids")
    if entities and (sub.entity_id is None or str(sub.entity_id) not in entities):
        return False
    centers = cond.get("cost_center_ids")
    return not (centers and (sub.cost_center_id is None or str(sub.cost_center_id) not in centers))


async def _notify(tx: Tx, users: list[uuid.UUID], request: dict[str, Any], kind: str, title: str) -> None:
    for user in users:
        await tx.execute(
            "INSERT INTO notifications (org_id, user_id, kind, severity, title, body, link) "
            "VALUES (app.current_org(), %(u)s, %(k)s, 'info', %(t)s, %(b)s, %(l)s)",
            {"u": user, "k": kind, "t": title, "b": request["title"], "l": f"/approvals/{request['id']}"},
        )


async def _activate_step(tx: Tx, request: dict[str, Any], step: dict[str, Any], spec: dict[str, Any], *, sod: bool) -> None:
    approvers = await resolve_approvers(tx, spec.get("approvers") or [], request, sod=sod)
    if not approvers:
        raise Conflict(
            "Nobody is eligible to approve this. Add an approver, raise an approval limit or set an escalation proxy.",
            code="no_eligible_approver",
        )
    hours = int(spec.get("escalate_after_hours") or DEFAULT_ESCALATION_HOURS)
    await tx.execute(
        "UPDATE approval_steps SET status = 'active', approver_ids = %(a)s, activated_at = now(), "
        "escalate_at = now() + make_interval(hours => %(h)s) WHERE id = %(i)s",
        {"a": approvers, "h": hours, "i": step["id"]},
    )
    await _notify(tx, approvers, request, "approval.pending", "Approval needed")


async def _run(handlers: dict[str, Handler], tx: Tx, request: dict[str, Any], actor: Principal | None) -> None:
    handler = handlers.get(request["subject_type"])
    if handler is not None:
        await handler(tx, request, actor)


# ---------------------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------------------


async def submit(tx: Tx, p: Principal, sub: Submission) -> dict[str, Any]:
    if sub.amount_minor < 0:
        raise Invalid("Amount cannot be negative.")
    if sub.entity_id is not None and not p.can_see_entity(sub.entity_id):
        raise Forbidden("That entity is outside your access.")
    controlling = int(await tx.fetch_val("SELECT app.controlling_member_count()") or 0)
    base = {
        "st": sub.subject_type, "sid": sub.subject_id, "title": sub.title[:300], "sum": J(sub.summary),
        "amt": sub.amount_minor, "cur": sub.currency, "ent": sub.entity_id, "cc": sub.cost_center_id,
        "by": p.user_id, "ph": payload_hash(sub.payload),
    }
    insert = (
        "INSERT INTO approval_requests (org_id, subject_type, subject_id, title, summary, amount_minor, currency, "
        " entity_id, cost_center_id, submitted_by, payload_hash, status, resolution, policy_id, resolved_at) "
        "VALUES (app.current_org(), %(st)s, %(sid)s, %(title)s, %(sum)s, %(amt)s, %(cur)s, %(ent)s, %(cc)s, %(by)s, "
        " %(ph)s, %(status)s, %(res)s, %(pol)s, %(resolved)s) RETURNING *"
    )

    is_controller = bool(await tx.fetch_val("SELECT app.is_controlling_member(%(u)s)", {"u": p.user_id}))
    if controlling <= 1 and is_controller:
        # Solo mode: the submitter is the only person who could check the work. Approve, and say
        # so in the audit trail. A preparer in a one-approver workspace does NOT get this path —
        # their work routes to that approver below.
        request = await tx.fetch_one(insert, {**base, "status": "approved", "res": "solo_self_approved", "pol": None,
                                              "resolved": datetime.now(UTC)})
        assert request is not None
        await tx.audit("approval.self_approved", sub.subject_type, sub.subject_id,
                       {"request_id": str(request["id"]), "marker": "solo_self_approved",
                        "amount_minor": sub.amount_minor})
        await _run(_APPROVED, tx, request, p)
        return request

    policies = await tx.fetch_all(
        "SELECT * FROM approval_policies WHERE org_id = app.current_org() AND active "
        "AND subject_type IN (%(st)s, '*') ORDER BY priority, (subject_type = '*'), created_at",
        {"st": sub.subject_type},
    )
    policy = next((pol for pol in policies if _policy_matches(pol, sub)), None)
    if policy is not None:
        steps_spec: list[dict[str, Any]] = list(policy["steps"])
        sod = bool(policy["require_sod"])
        resolution = "policy"
    else:
        steps_spec = [dict(DEFAULT_STEP)]
        sod = True
        resolution = "default_dual_control"

    request = await tx.fetch_one(insert, {**base, "status": "pending", "res": resolution,
                                          "pol": policy["id"] if policy else None, "resolved": None})
    assert request is not None
    first: dict[str, Any] | None = None
    for number, spec in enumerate(steps_spec, start=1):
        mode = spec.get("mode", "any")
        if mode not in ("any", "all", "quorum"):
            raise Invalid(f"Unknown approval step mode '{mode}'.")
        step = await tx.fetch_one(
            "INSERT INTO approval_steps (org_id, request_id, step_no, mode, quorum, approver_ids) "
            "VALUES (app.current_org(), %(r)s, %(n)s, %(m)s, %(q)s, '{}') RETURNING *",
            {"r": request["id"], "n": number, "m": mode, "q": max(1, int(spec.get("quorum") or 1))},
        )
        if number == 1:
            first = step
    assert first is not None
    await _activate_step(tx, request, first, steps_spec[0], sod=sod)
    await tx.audit("approval.submitted", sub.subject_type, sub.subject_id,
                   {"request_id": str(request["id"]), "resolution": resolution, "amount_minor": sub.amount_minor,
                    "policy_id": str(policy["id"]) if policy else None})
    await tx.emit("approval.submitted", {"request_id": str(request["id"]), "subject_type": sub.subject_type,
                                         "subject_id": str(sub.subject_id), "amount_minor": sub.amount_minor})
    return request


async def _steps_spec(tx: Tx, request: dict[str, Any]) -> tuple[list[dict[str, Any]], bool]:
    if request["policy_id"] is None:
        return [dict(DEFAULT_STEP)], True
    policy = await tx.fetch_one("SELECT steps, require_sod FROM approval_policies WHERE id = %(i)s",
                                {"i": request["policy_id"]})
    assert policy is not None
    return list(policy["steps"]), bool(policy["require_sod"])


async def _authority(tx: Tx, p: Principal, request: dict[str, Any], step: dict[str, Any]) -> tuple[uuid.UUID | None, uuid.UUID | None]:
    """Returns (on_behalf_of, delegation_id). Raises if the caller may not sign this step."""
    approvers: list[uuid.UUID] = list(step["approver_ids"])
    # Authority is re-checked now, not just when the step was activated: a limit lowered or an
    # entity scope narrowed since then takes effect immediately.
    eligible = await _eligible(tx, request["amount_minor"], request["entity_id"])
    if p.user_id in approvers:
        if p.user_id not in eligible and not await _is_sole_controller(tx, p.user_id):
            raise Forbidden("This request is above your approval limit or outside your entity scope.",
                            code="not_an_approver")
        return None, None
    delegation = await tx.fetch_one(
        "SELECT id, from_user_id FROM delegations "
        "WHERE org_id = app.current_org() AND to_user_id = %(me)s AND from_user_id = ANY (%(a)s) "
        "AND revoked_at IS NULL AND starts_at <= now() AND ends_at > now() "
        "AND (max_amount_minor IS NULL OR max_amount_minor >= %(amt)s) "
        "AND (subject_types IS NULL OR %(st)s = ANY (subject_types)) "
        "ORDER BY created_at LIMIT 1",
        {"me": p.user_id, "a": approvers, "amt": request["amount_minor"], "st": request["subject_type"]},
    )
    if delegation is None or delegation["from_user_id"] not in eligible:
        raise Forbidden("This request is not waiting on you.", code="not_an_approver")
    return delegation["from_user_id"], delegation["id"]


def requires_step_up(request: dict[str, Any], threshold_minor: int | None) -> bool:
    limit = DEFAULT_STEP_UP_THRESHOLD_MINOR if threshold_minor is None else threshold_minor
    return request["subject_type"] in SENSITIVE_SUBJECTS or request["amount_minor"] >= limit


async def decide(tx: Tx, p: Principal, request_id: uuid.UUID, *, decision: str, expected_version: int,
                 comment: str | None = None) -> dict[str, Any]:
    if decision not in ("approve", "reject"):
        raise Invalid("Decision must be 'approve' or 'reject'.")
    request = await tx.fetch_one(
        "SELECT * FROM approval_requests WHERE org_id = app.current_org() AND id = %(i)s FOR UPDATE", {"i": request_id})
    if request is None:
        raise NotFound("Approval request not found.")
    if request["status"] != "pending":
        raise Conflict(f"This request is already {request['status']}.", code="already_resolved")
    if request["version"] != expected_version:
        raise Conflict("Someone else just acted on this request. Reload and review it again.", code="stale_version")
    step = await tx.fetch_one(
        "SELECT * FROM approval_steps WHERE request_id = %(r)s AND status = 'active' FOR UPDATE", {"r": request_id})
    if step is None:
        raise Conflict("This request has no active step.", code="no_active_step")

    steps_spec, sod = await _steps_spec(tx, request)
    on_behalf_of, delegation_id = await _authority(tx, p, request, step)
    solo_confirm = False
    if sod and request["submitted_by"] in (p.user_id, on_behalf_of):
        # The one exception: everyone else has left and the submitter is now the sole controlling
        # member. They may confirm their own stranded request; it is recorded as a self-approval.
        solo_confirm = on_behalf_of is None and decision == "approve" and await _is_sole_controller(tx, p.user_id)
        if not solo_confirm:
            raise Forbidden("Segregation of duties: you cannot decide on something you submitted. "
                            "Withdraw it instead.", code="sod_violation")
    if decision == "reject" and not (comment and comment.strip()):
        raise Invalid("Say why you are rejecting this.", code="comment_required")

    signer = on_behalf_of or p.user_id
    already = await tx.fetch_val(
        "SELECT 1 FROM approval_decisions WHERE step_id = %(s)s AND coalesce(on_behalf_of, decided_by) = %(who)s",
        {"s": step["id"], "who": signer})
    if already:
        raise Conflict("This step already carries that approver's decision.", code="already_decided")
    await tx.execute(
        "INSERT INTO approval_decisions (org_id, request_id, step_id, decided_by, on_behalf_of, delegation_id, decision, comment) "
        "VALUES (app.current_org(), %(r)s, %(s)s, %(by)s, %(obo)s, %(d)s, %(dec)s, %(c)s)",
        {"r": request_id, "s": step["id"], "by": p.user_id, "obo": on_behalf_of, "d": delegation_id,
         "dec": decision, "c": (comment or "").strip() or None},
    )
    await tx.audit(f"approval.{decision}d" if decision == "approve" else "approval.rejected",
                   request["subject_type"], request["subject_id"],
                   {"request_id": str(request_id), "step": step["step_no"],
                    "on_behalf_of": str(on_behalf_of) if on_behalf_of else None,
                    **({"marker": "solo_self_approved"} if solo_confirm else {})})

    final_status: str | None = None
    if decision == "reject":
        await tx.execute("UPDATE approval_steps SET status = 'rejected', completed_at = now() WHERE id = %(i)s",
                         {"i": step["id"]})
        final_status = "rejected"
    else:
        approvals = int(await tx.fetch_val(
            "SELECT count(DISTINCT coalesce(on_behalf_of, decided_by)) FROM approval_decisions "
            "WHERE step_id = %(s)s AND decision = 'approve'", {"s": step["id"]}) or 0)
        pool = len(step["approver_ids"])
        needed = {"any": 1, "all": pool, "quorum": min(step["quorum"], pool)}[step["mode"]]
        if approvals >= max(1, needed):
            await tx.execute("UPDATE approval_steps SET status = 'approved', completed_at = now() WHERE id = %(i)s",
                             {"i": step["id"]})
            nxt = await tx.fetch_one(
                "SELECT * FROM approval_steps WHERE request_id = %(r)s AND step_no = %(n)s",
                {"r": request_id, "n": step["step_no"] + 1})
            if nxt is None:
                final_status = "approved"
            else:
                index = nxt["step_no"] - 1
                # If the policy was edited mid-flight, a missing step spec falls through to the proxy.
                spec = steps_spec[index] if index < len(steps_spec) else {"approvers": []}
                await _activate_step(tx, request, nxt, spec, sod=sod)
                await tx.execute("UPDATE approval_requests SET current_step = %(n)s WHERE id = %(i)s",
                                 {"n": nxt["step_no"], "i": request_id})

    updated = await tx.fetch_one(
        "UPDATE approval_requests SET version = version + 1, "
        " status = coalesce(%(fs)s::text, status), resolved_at = CASE WHEN %(fs)s::text IS NOT NULL THEN now() END, "
        " resolution = CASE WHEN %(solo)s THEN 'solo_self_approved' ELSE resolution END "
        "WHERE id = %(i)s AND version = %(v)s RETURNING *",
        {"fs": final_status, "i": request_id, "v": expected_version, "solo": solo_confirm},
    )
    if updated is None:  # pragma: no cover - the row lock above makes this unreachable
        raise Conflict("Someone else just acted on this request.", code="stale_version")
    if final_status == "approved":
        await _run(_APPROVED, tx, updated, p)
        await _notify(tx, [updated["submitted_by"]], updated, "approval.approved", "Approved")
    elif final_status == "rejected":
        await _run(_REJECTED, tx, updated, p)
        await _notify(tx, [updated["submitted_by"]], updated, "approval.rejected", "Rejected")
    if final_status:
        await tx.emit(f"approval.{final_status}", {"request_id": str(request_id),
                                                   "subject_type": updated["subject_type"],
                                                   "subject_id": str(updated["subject_id"])})
    return updated


async def cancel(tx: Tx, p: Principal, request_id: uuid.UUID) -> dict[str, Any]:
    request = await tx.fetch_one(
        "SELECT * FROM approval_requests WHERE org_id = app.current_org() AND id = %(i)s FOR UPDATE", {"i": request_id})
    if request is None:
        raise NotFound("Approval request not found.")
    if request["status"] != "pending":
        raise Conflict(f"This request is already {request['status']}.", code="already_resolved")
    if request["submitted_by"] != p.user_id and not p.can("org.policies.manage"):
        raise Forbidden("Only the submitter can withdraw a request.")
    updated = await tx.fetch_one(
        "UPDATE approval_requests SET status = 'cancelled', resolved_at = now(), version = version + 1 "
        "WHERE id = %(i)s RETURNING *", {"i": request_id})
    assert updated is not None
    await tx.execute("UPDATE approval_steps SET status = 'skipped' WHERE request_id = %(i)s AND status IN ('waiting', 'active')",
                     {"i": request_id})
    await tx.audit("approval.cancelled", request["subject_type"], request["subject_id"], {"request_id": str(request_id)})
    await _run(_REJECTED, tx, updated, p)
    return updated


async def escalate_overdue(tx: Tx) -> int:
    """Timeouts: add the escalation proxy / owners to steps nobody has acted on."""
    steps = await tx.fetch_all(
        "SELECT s.*, r.submitted_by, r.title, r.id AS rid FROM approval_steps s "
        "JOIN approval_requests r ON r.id = s.request_id "
        "WHERE s.org_id = app.current_org() AND s.status = 'active' AND NOT s.escalated AND s.escalate_at <= now() "
        "FOR UPDATE OF s SKIP LOCKED")
    for step in steps:
        extra = [u for u in await fallback_approvers(tx, {step["submitted_by"]}, submitter=step["submitted_by"])
                 if u not in step["approver_ids"]]
        await tx.execute(
            "UPDATE approval_steps SET escalated = true, approver_ids = approver_ids || %(x)s::uuid[] WHERE id = %(i)s",
            {"x": extra, "i": step["id"]})
        await _notify(tx, extra, {"id": step["rid"], "title": step["title"]}, "approval.escalated",
                      "Escalated: approval overdue")
        await tx.audit("approval.escalated", "approval_request", step["rid"], {"added": [str(u) for u in extra]})
    return len(steps)


async def reroute_for_departed(tx: Tx, user_id: uuid.UUID) -> int:
    """An approver was suspended or removed mid-flight: take them off live steps, never strand a request."""
    steps = await tx.fetch_all(
        "SELECT s.id, s.approver_ids, r.submitted_by, r.id AS rid, r.title FROM approval_steps s "
        "JOIN approval_requests r ON r.id = s.request_id "
        "WHERE s.org_id = app.current_org() AND s.status = 'active' AND %(u)s = ANY (s.approver_ids) FOR UPDATE OF s",
        {"u": user_id})
    for step in steps:
        remaining = [a for a in step["approver_ids"] if a != user_id]
        if not remaining:
            remaining = await fallback_approvers(tx, {step["submitted_by"], user_id}, submitter=step["submitted_by"])
            await _notify(tx, remaining, {"id": step["rid"], "title": step["title"]}, "approval.pending",
                          "Approval re-routed to you")
        await tx.execute("UPDATE approval_steps SET approver_ids = %(a)s WHERE id = %(i)s",
                         {"a": remaining, "i": step["id"]})
        await tx.audit("approval.rerouted", "approval_request", step["rid"],
                       {"departed": str(user_id), "now": [str(u) for u in remaining]})
    return len(steps)


async def waiting_on(tx: Tx, request_ids: list[uuid.UUID]) -> dict[uuid.UUID, list[dict[str, Any]]]:
    """Who still has to sign the live step of each request."""
    rows = await tx.fetch_all(
        "SELECT s.request_id, u.id, u.full_name AS name, s.escalate_at FROM approval_steps s JOIN users u ON u.id = ANY (s.approver_ids) "
        "WHERE s.org_id = app.current_org() AND s.status = 'active' AND s.request_id = ANY (%(r)s) AND NOT EXISTS ("
        "  SELECT 1 FROM approval_decisions d WHERE d.step_id = s.id AND coalesce(d.on_behalf_of, d.decided_by) = u.id) "
        "ORDER BY u.full_name", {"r": request_ids})
    out: dict[uuid.UUID, list[dict[str, Any]]] = {}
    for row in rows:
        out.setdefault(row["request_id"], []).append(row)
    return out


async def remind(tx: Tx, p: Principal, request_id: uuid.UUID, note: str | None = None) -> dict[str, Any]:
    """Tell whoever is holding a request that someone is waiting. Once a day per request, whoever asks."""
    request = await tx.fetch_one(
        "SELECT * FROM approval_requests WHERE org_id = app.current_org() AND id = %(i)s FOR UPDATE", {"i": request_id})
    if request is None or not p.can_see_entity(request["entity_id"]):
        raise NotFound("Approval request not found.")
    if request["status"] != "pending":
        raise Conflict(f"This request is already {request['status']}.", code="already_resolved")
    if await tx.fetch_val("SELECT 1 FROM audit_log WHERE org_id = app.current_org() AND action = 'approval.reminded' "
                          "AND subject_type = 'approval_request' AND subject_id = %(i)s AND at > now() - make_interval(hours => %(h)s) LIMIT 1",
                          {"i": str(request_id), "h": REMIND_AGAIN_HOURS}):
        raise Conflict("They were already reminded in the last day.", code="already_reminded")
    people = [x for x in (await waiting_on(tx, [request_id])).get(request_id, []) if x["id"] != p.user_id]
    if not people:
        raise Conflict("This is waiting on you, not on someone else.", code="waiting_on_you")
    title = f"{p.full_name} is waiting for your approval"
    body = f"{request['title']}: {' '.join(note.split())}" if note and note.strip() else request["title"]
    for person in people:
        await tx.execute(
            "INSERT INTO notifications (org_id, user_id, kind, severity, title, body, link) "
            "VALUES (app.current_org(), %(u)s, 'approval.reminder', 'warning', %(t)s, %(b)s, %(l)s)",
            {"u": person["id"], "t": title, "b": body[:500], "l": f"/approvals/{request_id}"})
    await tx.audit("approval.reminded", "approval_request", request_id, {"people": [str(x["id"]) for x in people]})
    return {"reminded": [x["name"] for x in people]}


async def inbox(tx: Tx, p: Principal) -> list[dict[str, Any]]:
    """Requests waiting on this person, directly or through a live delegation."""
    return await tx.fetch_all(
        "SELECT r.*, s.step_no, s.mode, s.quorum, s.approver_ids, s.escalate_at, u.full_name AS submitted_by_name, "
        "       NOT (%(me)s = ANY (s.approver_ids)) AS via_delegation "
        "FROM approval_requests r "
        "JOIN approval_steps s ON s.request_id = r.id AND s.status = 'active' "
        "JOIN users u ON u.id = r.submitted_by "
        "WHERE r.org_id = app.current_org() AND r.status = 'pending' AND ("
        "  %(me)s = ANY (s.approver_ids) OR EXISTS ("
        "    SELECT 1 FROM delegations d WHERE d.org_id = r.org_id AND d.to_user_id = %(me)s "
        "      AND d.from_user_id = ANY (s.approver_ids) AND d.revoked_at IS NULL "
        "      AND d.starts_at <= now() AND d.ends_at > now() "
        "      AND (d.max_amount_minor IS NULL OR d.max_amount_minor >= r.amount_minor) "
        "      AND (d.subject_types IS NULL OR r.subject_type = ANY (d.subject_types)))) "
        "ORDER BY r.created_at",
        {"me": p.user_id},
    )


def describe_amount(minor: int) -> str:
    return format_inr(minor)


_ = timedelta  # kept for handlers that compute due dates from request rows
