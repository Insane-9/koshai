"""Approvals inbox, decisions, policies and delegations."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, StringConstraints, model_validator

from koshai.core.container import Container
from koshai.core.db import J, Tx
from koshai.core.deps import Principal, container, require, tenant_tx
from koshai.core.errors import Invalid, NotFound, StepUpRequired
from koshai.modules.approvals import engine

router = APIRouter(tags=["approvals"])

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]


class DecisionIn(BaseModel):
    decision: Literal["approve", "reject"]
    version: int = Field(ge=1, description="The request version you reviewed (optimistic lock).")
    comment: Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)] | None = None


class ApproverSpec(BaseModel):
    type: Literal["role", "user", "position", "manager_of_submitter", "cost_center_owner", "any_approver"]
    ref: str | None = None

    @model_validator(mode="after")
    def _ref(self) -> ApproverSpec:
        if self.type in ("role", "user", "position") and not self.ref:
            raise ValueError(f"approver of type '{self.type}' needs a ref")
        return self


class StepSpec(BaseModel):
    mode: Literal["any", "all", "quorum"] = "any"
    quorum: int = Field(default=1, ge=1, le=20)
    approvers: list[ApproverSpec] = Field(min_length=1, max_length=20)
    escalate_after_hours: int = Field(default=engine.DEFAULT_ESCALATION_HOURS, ge=1, le=720)


class Conditions(BaseModel):
    min_amount_minor: int | None = Field(default=None, ge=0)
    max_amount_minor: int | None = Field(default=None, ge=0)
    entity_ids: list[uuid.UUID] | None = None
    cost_center_ids: list[uuid.UUID] | None = None

    @model_validator(mode="after")
    def _range(self) -> Conditions:
        if self.min_amount_minor is not None and self.max_amount_minor is not None \
                and self.min_amount_minor > self.max_amount_minor:
            raise ValueError("min amount is above max amount")
        return self


class PolicyIn(BaseModel):
    name: Text
    subject_type: Annotated[str, StringConstraints(pattern=r"^(\*|[a-z][a-z0-9_]{1,40})$")]
    priority: int = Field(default=100, ge=1, le=10_000)
    conditions: Conditions = Conditions()
    steps: list[StepSpec] = Field(min_length=1, max_length=8)
    require_sod: bool = True
    active: bool = True


class DelegationIn(BaseModel):
    to_user_id: uuid.UUID
    starts_at: datetime | None = None
    ends_at: datetime
    max_amount_minor: int | None = Field(default=None, ge=0)
    subject_types: list[str] | None = None
    reason: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None


async def _detail(tx: Tx, request_id: uuid.UUID) -> dict[str, Any]:
    request = await tx.fetch_one(
        "SELECT r.*, u.full_name AS submitted_by_name, encode(r.payload_hash, 'hex') AS payload_hash_hex, "
        "       pol.name AS policy_name "
        "FROM approval_requests r JOIN users u ON u.id = r.submitted_by "
        "LEFT JOIN approval_policies pol ON pol.org_id = r.org_id AND pol.id = r.policy_id "
        "WHERE r.org_id = app.current_org() AND r.id = %(i)s", {"i": request_id})
    if request is None:
        raise NotFound("Approval request not found.")
    request.pop("payload_hash", None)
    steps = await tx.fetch_all(
        "SELECT s.id, s.step_no, s.mode, s.quorum, s.status, s.approver_ids, s.escalate_at, s.escalated, "
        "       s.activated_at, s.completed_at, "
        "       (SELECT coalesce(jsonb_agg(jsonb_build_object('id', u.id, 'name', u.full_name) ORDER BY u.full_name), '[]') "
        "          FROM users u WHERE u.id = ANY (s.approver_ids)) AS approvers "
        "FROM approval_steps s WHERE s.request_id = %(i)s ORDER BY s.step_no", {"i": request_id})
    decisions = await tx.fetch_all(
        "SELECT d.id, d.step_id, d.decision, d.comment, d.decided_at, d.decided_by, u.full_name AS decided_by_name, "
        "       d.on_behalf_of, o.full_name AS on_behalf_of_name "
        "FROM approval_decisions d JOIN users u ON u.id = d.decided_by LEFT JOIN users o ON o.id = d.on_behalf_of "
        "WHERE d.request_id = %(i)s ORDER BY d.decided_at", {"i": request_id})
    return {**request, "steps": steps, "decisions": decisions}


@router.get("/approvals")
async def list_approvals(
    view: Literal["inbox", "submitted", "all"] = "inbox",
    status: Literal["pending", "approved", "rejected", "cancelled", "failed"] | None = None,
    limit: int = 50, offset: int = 0,
    p: Principal = Depends(require("approvals.read")), tx: Tx = Depends(tenant_tx, scope="function"),
) -> dict[str, Any]:
    if view == "inbox":
        items = await engine.inbox(tx, p)
        threshold = await tx.fetch_val(
            "SELECT (settings->>'step_up_threshold_minor')::bigint FROM organizations WHERE id = app.current_org()")
        for item in items:
            item.pop("payload_hash", None)
            item["requires_step_up"] = engine.requires_step_up(item, threshold)
        return {"items": items, "total": len(items)}
    rows = await tx.fetch_all(
        "SELECT r.id, r.subject_type, r.subject_id, r.title, r.summary, r.amount_minor, r.currency, r.status, "
        "       r.resolution, r.version, r.current_step, r.created_at, r.resolved_at, r.submitted_by, "
        "       u.full_name AS submitted_by_name, count(*) OVER () AS total "
        "FROM approval_requests r JOIN users u ON u.id = r.submitted_by "
        "WHERE r.org_id = app.current_org() "
        "AND (%(mine)s::uuid IS NULL OR r.submitted_by = %(mine)s) "
        "AND (%(status)s::text IS NULL OR r.status = %(status)s) "
        "ORDER BY r.created_at DESC LIMIT %(l)s OFFSET %(o)s",
        {"mine": p.user_id if view == "submitted" else None, "status": status,
         "l": max(1, min(limit, 200)), "o": max(0, offset)})
    total = rows[0]["total"] if rows else 0
    for row in rows:
        row.pop("total", None)
    return {"items": rows, "total": total}


@router.get("/approvals/{request_id}")
async def get_approval(request_id: uuid.UUID, p: Principal = Depends(require("approvals.read")),
                       tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    detail = await _detail(tx, request_id)
    threshold = await tx.fetch_val(
        "SELECT (settings->>'step_up_threshold_minor')::bigint FROM organizations WHERE id = app.current_org()")
    detail["requires_step_up"] = engine.requires_step_up(detail, threshold)
    return detail


@router.post("/approvals/{request_id}/decide")
async def decide(request_id: uuid.UUID, body: DecisionIn, c: Container = Depends(container),
                 p: Principal = Depends(require("approvals.decide")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    request = await tx.fetch_one(
        "SELECT subject_type, amount_minor FROM approval_requests WHERE org_id = app.current_org() AND id = %(i)s",
        {"i": request_id})
    if request is None:
        raise NotFound("Approval request not found.")
    threshold = await tx.fetch_val(
        "SELECT (settings->>'step_up_threshold_minor')::bigint FROM organizations WHERE id = app.current_org()")
    if body.decision == "approve" and engine.requires_step_up(request, threshold) \
            and not p.has_fresh_step_up(c.settings.step_up_minutes):
        raise StepUpRequired("This approval is high-value or sensitive. Confirm with your authenticator app.")
    await engine.decide(tx, p, request_id, decision=body.decision, expected_version=body.version, comment=body.comment)
    return await _detail(tx, request_id)


class RemindIn(BaseModel):
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] | None = None


@router.post("/approvals/{request_id}/remind")
async def remind(request_id: uuid.UUID, body: RemindIn, p: Principal = Depends(require("approvals.read")),
                 tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await engine.remind(tx, p, request_id, body.note)


@router.post("/approvals/{request_id}/cancel")
async def cancel(request_id: uuid.UUID, p: Principal = Depends(require("approvals.read")),
                 tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    await engine.cancel(tx, p, request_id)
    return await _detail(tx, request_id)


# --- policies ------------------------------------------------------------------------------


@router.get("/approval-policies")
async def list_policies(p: Principal = Depends(require("org.read")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    rows = await tx.fetch_all(
        "SELECT * FROM approval_policies WHERE org_id = app.current_org() ORDER BY subject_type, priority, created_at")
    solo = int(await tx.fetch_val("SELECT app.controlling_member_count()") or 0) <= 1
    return {"items": rows, "solo_mode": solo, "subject_types": sorted(engine._APPROVED)}


async def _validate_policy(tx: Tx, body: PolicyIn) -> None:
    for step in body.steps:
        if step.mode == "quorum" and step.quorum < 2:
            raise Invalid("A quorum step needs a quorum of at least 2.")
        for approver in step.approvers:
            if approver.type == "role":
                if not await tx.fetch_val("SELECT 1 FROM roles WHERE org_id = app.current_org() AND key = %(k)s",
                                          {"k": approver.ref}):
                    raise Invalid(f"Unknown role '{approver.ref}'.")
            elif approver.type == "user":
                if not await tx.fetch_val(
                        "SELECT 1 FROM memberships WHERE org_id = app.current_org() AND user_id = %(u)s::uuid",
                        {"u": approver.ref}):
                    raise Invalid("An approver is not a member of this workspace.")
            elif approver.type == "position" and not await tx.fetch_val(
                    "SELECT 1 FROM positions WHERE org_id = app.current_org() AND id = %(p)s::uuid", {"p": approver.ref}):
                raise Invalid("Unknown position in approval step.")


@router.post("/approval-policies", status_code=201)
async def create_policy(body: PolicyIn, p: Principal = Depends(require("org.policies.manage", step_up=True)),
                        tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    await _validate_policy(tx, body)
    row = await tx.fetch_one(
        "INSERT INTO approval_policies (org_id, name, subject_type, priority, conditions, steps, require_sod, active, created_by) "
        "VALUES (app.current_org(), %(n)s, %(st)s, %(pr)s, %(c)s, %(s)s, %(sod)s, %(a)s, %(u)s) RETURNING *",
        {"n": body.name, "st": body.subject_type, "pr": body.priority,
         "c": J(body.conditions.model_dump(mode="json", exclude_none=True)),
         "s": J([s.model_dump(mode="json") for s in body.steps]), "sod": body.require_sod, "a": body.active,
         "u": p.user_id})
    assert row is not None
    await tx.audit("approval_policy.created", "approval_policy", row["id"], {"name": body.name, "subject_type": body.subject_type})
    return row


@router.put("/approval-policies/{policy_id}")
async def update_policy(policy_id: uuid.UUID, body: PolicyIn,
                        p: Principal = Depends(require("org.policies.manage", step_up=True)),
                        tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    await _validate_policy(tx, body)
    row = await tx.fetch_one(
        "UPDATE approval_policies SET name = %(n)s, subject_type = %(st)s, priority = %(pr)s, conditions = %(c)s, "
        "steps = %(s)s, require_sod = %(sod)s, active = %(a)s WHERE org_id = app.current_org() AND id = %(i)s RETURNING *",
        {"n": body.name, "st": body.subject_type, "pr": body.priority,
         "c": J(body.conditions.model_dump(mode="json", exclude_none=True)),
         "s": J([s.model_dump(mode="json") for s in body.steps]), "sod": body.require_sod, "a": body.active,
         "i": policy_id})
    if row is None:
        raise NotFound("Policy not found.")
    await tx.audit("approval_policy.updated", "approval_policy", policy_id, {"name": body.name, "active": body.active})
    return row


@router.delete("/approval-policies/{policy_id}", status_code=204)
async def delete_policy(policy_id: uuid.UUID, p: Principal = Depends(require("org.policies.manage", step_up=True)),
                        tx: Tx = Depends(tenant_tx, scope="function")) -> None:
    # Policies referenced by past requests are deactivated, not deleted: history keeps its provenance.
    used = await tx.fetch_val("SELECT 1 FROM approval_requests WHERE org_id = app.current_org() AND policy_id = %(i)s LIMIT 1",
                              {"i": policy_id})
    if used:
        n = await tx.execute("UPDATE approval_policies SET active = false WHERE org_id = app.current_org() AND id = %(i)s",
                             {"i": policy_id})
    else:
        n = await tx.execute("DELETE FROM approval_policies WHERE org_id = app.current_org() AND id = %(i)s", {"i": policy_id})
    if n == 0:
        raise NotFound("Policy not found.")
    await tx.audit("approval_policy.removed", "approval_policy", policy_id, {"deactivated_only": bool(used)})


# --- delegations ---------------------------------------------------------------------------


@router.get("/delegations")
async def list_delegations(p: Principal = Depends(require("approvals.read")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    rows = await tx.fetch_all(
        "SELECT d.*, f.full_name AS from_name, t.full_name AS to_name, "
        "       (d.revoked_at IS NULL AND d.starts_at <= now() AND d.ends_at > now()) AS active "
        "FROM delegations d JOIN users f ON f.id = d.from_user_id JOIN users t ON t.id = d.to_user_id "
        "WHERE d.org_id = app.current_org() ORDER BY d.created_at DESC LIMIT 200")
    return {"items": rows}


@router.post("/delegations", status_code=201)
async def create_delegation(body: DelegationIn, p: Principal = Depends(require("approvals.delegate")),
                            tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Hand your own approval authority to a colleague for a bounded period (max 180 days)."""
    if body.to_user_id == p.user_id:
        raise Invalid("You cannot delegate to yourself.")
    eligible = await tx.fetch_val(
        "SELECT 1 FROM memberships m JOIN roles r ON r.org_id = m.org_id AND r.id = m.role_id "
        "WHERE m.org_id = app.current_org() AND m.user_id = %(u)s AND m.status = 'active' AND r.key <> 'auditor'",
        {"u": body.to_user_id})
    if not eligible:
        raise Invalid("The delegate must be an active member of this workspace.")
    row = await tx.fetch_one(
        "INSERT INTO delegations (org_id, from_user_id, to_user_id, starts_at, ends_at, max_amount_minor, subject_types, reason, created_by) "
        "VALUES (app.current_org(), %(f)s, %(t)s, coalesce(%(s)s, now()), %(e)s, %(m)s, %(st)s, %(r)s, %(f)s) RETURNING *",
        {"f": p.user_id, "t": body.to_user_id, "s": body.starts_at, "e": body.ends_at, "m": body.max_amount_minor,
         "st": body.subject_types, "r": body.reason})
    assert row is not None
    await tx.audit("delegation.created", "delegation", row["id"],
                   {"to": str(body.to_user_id), "ends_at": body.ends_at.isoformat(), "max_amount_minor": body.max_amount_minor})
    return row


@router.delete("/delegations/{delegation_id}", status_code=204)
async def revoke_delegation(delegation_id: uuid.UUID, p: Principal = Depends(require("approvals.read")),
                            tx: Tx = Depends(tenant_tx, scope="function")) -> None:
    row = await tx.fetch_one("SELECT from_user_id FROM delegations WHERE org_id = app.current_org() AND id = %(i)s",
                             {"i": delegation_id})
    if row is None:
        raise NotFound("Delegation not found.")
    if row["from_user_id"] != p.user_id and not p.can("org.policies.manage"):
        raise Invalid("Only the delegator or a policy manager can revoke this.", status=403, code="forbidden")
    await tx.execute("UPDATE delegations SET revoked_at = now() WHERE id = %(i)s AND revoked_at IS NULL", {"i": delegation_id})
    await tx.audit("delegation.revoked", "delegation", delegation_id)
