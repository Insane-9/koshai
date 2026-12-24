"""The workspace itself: identity, mode (solo / team), counts and the few settings that govern approvals."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.deps import Principal, container, require, tenant_tx
from koshai.core.errors import Invalid, NotFound
from koshai.modules.approvals import engine as approvals
from koshai.modules.org.common import Name, mode_of, require_step_up, require_unscoped

router = APIRouter(tags=["org"])

# Step-up can be made stricter freely, but never relaxed past this: above ₹1 crore an approval
# always needs a fresh authenticator code, whatever the workspace prefers.
MAX_STEP_UP_THRESHOLD_MINOR = 1_00_00_000_00


class SettingsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    step_up_threshold_minor: int | None = Field(
        default=None, ge=0, le=MAX_STEP_UP_THRESHOLD_MINOR,
        description="Approvals at or above this amount (paise) need a fresh authenticator code. "
                    "null restores the default.")


class WorkspacePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Name | None = None
    industry: Literal["saas", "agency", "manufacturing", "d2c", "other"] | None = None
    settings: SettingsPatch | None = None
    escalation_proxy_user_id: uuid.UUID | None = None


async def describe(tx: Tx) -> dict[str, Any]:
    row = await tx.fetch_one(
        "SELECT o.id, o.name, o.industry, o.fy_start_month, o.base_currency, o.country, o.status, o.frozen_reason, "
        "       o.settings, o.escalation_proxy_user_id, pu.full_name AS escalation_proxy_name, "
        "       o.created_at, o.updated_at, app.controlling_member_count() AS controlling_members, "
        "  (SELECT count(*) FROM memberships m WHERE m.org_id = o.id AND m.status = 'active' "
        "      AND (m.expires_at IS NULL OR m.expires_at > now())) AS members, "
        "  (SELECT count(*) FROM memberships m WHERE m.org_id = o.id AND m.status = 'suspended') AS suspended_members, "
        "  (SELECT count(*) FROM entities e WHERE e.org_id = o.id AND e.status = 'active') AS entities, "
        "  (SELECT count(*) FROM org_nodes n WHERE n.org_id = o.id AND n.status <> 'archived') AS nodes, "
        "  (SELECT count(*) FROM positions p WHERE p.org_id = o.id AND p.status = 'active') AS positions, "
        "  (SELECT count(*) FROM positions p WHERE p.org_id = o.id AND p.status = 'active' "
        "      AND p.holder_user_id IS NULL) AS vacant_positions "
        "FROM organizations o LEFT JOIN users pu ON pu.id = o.escalation_proxy_user_id "
        "WHERE o.id = app.current_org()")
    if row is None:
        raise NotFound("Workspace not found.")
    settings: dict[str, Any] = dict(row["settings"] or {})
    custom = settings.get("step_up_threshold_minor")
    controlling = int(row["controlling_members"] or 0)
    return {
        "id": row["id"], "name": row["name"], "industry": row["industry"],
        "fy_start_month": row["fy_start_month"], "base_currency": row["base_currency"], "country": row["country"],
        "status": row["status"], "frozen_reason": row["frozen_reason"],
        "mode": mode_of(controlling), "controlling_members": controlling,
        "settings": settings,
        "step_up": {
            "threshold_minor": approvals.DEFAULT_STEP_UP_THRESHOLD_MINOR if custom is None else int(custom),
            "is_default": custom is None,
            "default_threshold_minor": approvals.DEFAULT_STEP_UP_THRESHOLD_MINOR,
            "max_threshold_minor": MAX_STEP_UP_THRESHOLD_MINOR,
        },
        "escalation_proxy": ({"user_id": row["escalation_proxy_user_id"], "name": row["escalation_proxy_name"]}
                             if row["escalation_proxy_user_id"] else None),
        "counts": {"members": row["members"], "suspended_members": row["suspended_members"],
                   "entities": row["entities"], "nodes": row["nodes"], "positions": row["positions"],
                   "vacant_positions": row["vacant_positions"]},
        "created_at": row["created_at"], "updated_at": row["updated_at"],
    }


@router.get("/org")
async def get_workspace(p: Principal = Depends(require("org.read")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Workspace profile. ``mode`` is computed, never stored: "solo" while at most one person can
    approve, "team" from the moment a second approver exists."""
    return await describe(tx)


@router.patch("/org")
async def update_workspace(body: WorkspacePatch, p: Principal = Depends(require("org.manage")),
                           tx: Tx = Depends(tenant_tx, scope="function"), c: Container = Depends(container)) -> dict[str, Any]:
    fields = body.model_fields_set
    if not fields or (fields == {"settings"} and body.settings is not None and not body.settings.model_fields_set):
        raise Invalid("Nothing to change.")
    require_unscoped(p, "Changing workspace settings")
    changes: dict[str, Any] = {}

    if "name" in fields:
        if body.name is None:
            raise Invalid("A workspace needs a name.")
        await tx.execute("UPDATE organizations SET name = %(n)s WHERE id = app.current_org()", {"n": body.name})
        changes["name"] = body.name
    if "industry" in fields:
        if body.industry is None:
            raise Invalid("Pick an industry.")
        await tx.execute("UPDATE organizations SET industry = %(i)s WHERE id = app.current_org()", {"i": body.industry})
        changes["industry"] = body.industry

    sensitive = "escalation_proxy_user_id" in fields or (
        body.settings is not None and bool(body.settings.model_fields_set))
    if sensitive:
        # Both of these decide who may release money and how hard we check them: policy edits.
        require_step_up(c, p, "Confirm with your authenticator app to change approval safeguards.")

    if body.settings is not None and "step_up_threshold_minor" in body.settings.model_fields_set:
        threshold = body.settings.step_up_threshold_minor
        if threshold is None:
            await tx.execute("UPDATE organizations SET settings = settings - 'step_up_threshold_minor' "
                             "WHERE id = app.current_org()")
        else:
            await tx.execute(
                "UPDATE organizations SET settings = settings || jsonb_build_object('step_up_threshold_minor', %(t)s::bigint) "
                "WHERE id = app.current_org()", {"t": threshold})
        changes["step_up_threshold_minor"] = threshold

    if "escalation_proxy_user_id" in fields:
        proxy = body.escalation_proxy_user_id
        if proxy is not None:
            member = await tx.fetch_one(
                "SELECT m.status, (m.expires_at IS NOT NULL AND m.expires_at <= now()) AS expired, "
                "       app.is_controlling_member(m.user_id) AS can_approve "
                "FROM memberships m WHERE m.org_id = app.current_org() AND m.user_id = %(u)s", {"u": proxy})
            if member is None or member["status"] != "active" or member["expired"]:
                raise Invalid("The escalation proxy must be an active member of this workspace.",
                              code="proxy_not_active_member", details={"field": "escalation_proxy_user_id"})
            if not member["can_approve"]:
                # A proxy who cannot approve would strand every request that falls through to them.
                raise Invalid("The escalation proxy must hold a role that can approve requests.",
                              code="proxy_cannot_approve", details={"field": "escalation_proxy_user_id"})
        await tx.execute("UPDATE organizations SET escalation_proxy_user_id = %(u)s WHERE id = app.current_org()",
                         {"u": proxy})
        changes["escalation_proxy_user_id"] = str(proxy) if proxy else None

    if not changes:
        raise Invalid("Nothing to change.")
    await tx.audit("org.updated", "organization", p.org_id, changes)
    await tx.emit("org.updated", {"changed": sorted(changes)})
    return await describe(tx)
