"""Positions (seats) and reporting lines.

A position exists independently of the person in it: it can be vacant, and approvals routed to
a vacant seat fall through to the escalation proxy. Reporting lines are a tree — a circular
line is refused by the database (``KX021`` -> 422 ``reporting_cycle``).
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from koshai.core.db import Tx
from koshai.core.deps import Principal, require, tenant_tx
from koshai.core.errors import Conflict, Invalid, NotFound
from koshai.modules.org.common import STRUCTURE_LOCK, Title, split_total
from koshai.modules.org.structure import assert_active_member

router = APIRouter(tags=["org"])

_SELECT = (
    "SELECT ps.id, ps.title, ps.node_id, n.code AS node_code, n.name AS node_name, n.kind AS node_kind, "
    "       n.entity_id, ps.reports_to_id, mgr.title AS reports_to_title, ps.holder_user_id, "
    "       hu.full_name AS holder_name, hu.email AS holder_email, hm.status AS holder_membership_status, "
    "       (hm.expires_at IS NOT NULL AND hm.expires_at <= now()) AS holder_expired, "
    "       ps.approval_limit_minor, ps.status, ps.created_at, ps.updated_at "
    "FROM positions ps "
    "LEFT JOIN org_nodes n ON n.org_id = ps.org_id AND n.id = ps.node_id "
    "LEFT JOIN positions mgr ON mgr.org_id = ps.org_id AND mgr.id = ps.reports_to_id "
    "LEFT JOIN users hu ON hu.id = ps.holder_user_id "
    "LEFT JOIN memberships hm ON hm.org_id = ps.org_id AND hm.user_id = ps.holder_user_id "
    "WHERE ps.org_id = app.current_org() "
)


class PositionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Title
    node_id: uuid.UUID | None = None
    reports_to_id: uuid.UUID | None = None
    holder_user_id: uuid.UUID | None = None
    approval_limit_minor: int | None = Field(default=None, ge=0, le=9_000_000_000_000_000)


class PositionPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Title | None = None
    node_id: uuid.UUID | None = None
    reports_to_id: uuid.UUID | None = None
    approval_limit_minor: int | None = Field(default=None, ge=0, le=9_000_000_000_000_000)


class HolderIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: uuid.UUID


def _public(row: dict[str, Any]) -> dict[str, Any]:
    holder = None
    if row["holder_user_id"] is not None:
        holder = {
            "user_id": row["holder_user_id"], "name": row["holder_name"], "email": row["holder_email"],
            "membership_status": row["holder_membership_status"],
            # A seat whose holder is suspended, removed or expired cannot approve anything.
            "active": row["holder_membership_status"] == "active" and not row["holder_expired"],
        }
    return {
        "id": row["id"], "title": row["title"], "status": row["status"],
        "node": ({"id": row["node_id"], "code": row["node_code"], "name": row["node_name"],
                  "kind": row["node_kind"], "entity_id": row["entity_id"]} if row["node_id"] else None),
        "reports_to_id": row["reports_to_id"], "reports_to_title": row["reports_to_title"],
        "holder": holder, "vacant": holder is None,
        "approval_limit_minor": row["approval_limit_minor"],
        "created_at": row["created_at"], "updated_at": row["updated_at"],
    }


async def _load(tx: Tx, p: Principal, position_id: uuid.UUID, *, lock: bool = False) -> dict[str, Any]:
    row = await tx.fetch_one(_SELECT + "AND ps.id = %(i)s" + (" FOR UPDATE OF ps" if lock else ""),
                             {"i": position_id})
    if row is None or not p.can_see_entity(row["entity_id"]):
        raise NotFound("Position not found.")
    return row


async def _assert_node(tx: Tx, p: Principal, node_id: uuid.UUID) -> None:
    node = await tx.fetch_one("SELECT entity_id, status FROM org_nodes WHERE org_id = app.current_org() AND id = %(i)s",
                              {"i": node_id})
    if node is None or not p.can_see_entity(node["entity_id"]):
        raise Invalid("That org unit does not exist.", code="invalid_node", details={"field": "node_id"})
    if node["status"] == "archived":
        raise Invalid("That org unit is archived.", code="invalid_node", details={"field": "node_id"})


async def _assert_manager(tx: Tx, reports_to_id: uuid.UUID) -> None:
    status = await tx.fetch_val("SELECT status FROM positions WHERE org_id = app.current_org() AND id = %(i)s",
                                {"i": reports_to_id})
    if status != "active":
        raise Invalid("The position this one reports to does not exist or is archived.", code="invalid_manager",
                      details={"field": "reports_to_id"})


@router.get("/org/positions")
async def list_positions(node_id: uuid.UUID | None = None, holder_user_id: uuid.UUID | None = None,
                         vacant: bool | None = None, include_archived: bool = False,
                         limit: int = 200, offset: int = 0,
                         p: Principal = Depends(require("org.read")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    rows = await tx.fetch_all(
        _SELECT.replace("SELECT ", "SELECT count(*) OVER () AS total, ", 1)
        + "AND (%(all)s OR ps.status = 'active') "
          "AND (%(node)s::uuid IS NULL OR ps.node_id = %(node)s) "
          "AND (%(holder)s::uuid IS NULL OR ps.holder_user_id = %(holder)s) "
          "AND (%(vacant)s::boolean IS NULL OR (ps.holder_user_id IS NULL) = %(vacant)s) "
          "AND (%(scope)s::uuid[] IS NULL OR n.entity_id IS NULL OR n.entity_id = ANY (%(scope)s)) "
          "ORDER BY ps.title, ps.created_at LIMIT %(l)s OFFSET %(o)s",
        {"all": include_archived, "node": node_id, "holder": holder_user_id, "vacant": vacant,
         "scope": list(p.entity_scope) if p.entity_scope is not None else None,
         "l": max(1, min(limit, 500)), "o": max(0, offset)})
    items, total = split_total(rows)
    return {"items": [_public(r) for r in items], "total": total}


@router.get("/org/chart")
async def org_chart(p: Principal = Depends(require("org.read")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """The reporting hierarchy: who reports to whom, who holds each seat, and which are vacant."""
    rows = await tx.fetch_all(
        _SELECT + "AND ps.status = 'active' "
                  "AND (%(scope)s::uuid[] IS NULL OR n.entity_id IS NULL OR n.entity_id = ANY (%(scope)s)) "
                  "ORDER BY ps.title, ps.created_at",
        {"scope": list(p.entity_scope) if p.entity_scope is not None else None})
    by_id: dict[uuid.UUID, dict[str, Any]] = {}
    for row in rows:
        by_id[row["id"]] = {**_public(row), "reports": [], "direct_reports": 0, "total_reports": 0}
    roots: list[dict[str, Any]] = []
    for seat in by_id.values():
        manager = by_id.get(seat["reports_to_id"]) if seat["reports_to_id"] else None
        if manager is not None:
            manager["reports"].append(seat)
        else:
            roots.append(seat)

    def roll(seat: dict[str, Any]) -> None:  # depth is bounded at 32 by the database trigger
        seat["direct_reports"] = len(seat["reports"])
        for report in seat["reports"]:
            roll(report)
            seat["total_reports"] += 1 + report["total_reports"]

    for root in roots:
        roll(root)
    unseated = await tx.fetch_all(
        "SELECT m.user_id, u.full_name AS name, u.email, r.key AS role_key "
        "FROM memberships m JOIN users u ON u.id = m.user_id JOIN roles r ON r.org_id = m.org_id AND r.id = m.role_id "
        "WHERE m.org_id = app.current_org() AND m.status = 'active' AND (m.expires_at IS NULL OR m.expires_at > now()) "
        "AND r.key <> 'auditor' AND NOT EXISTS (SELECT 1 FROM positions ps WHERE ps.org_id = m.org_id "
        "   AND ps.holder_user_id = m.user_id AND ps.status = 'active') ORDER BY u.full_name")
    vacant = sum(1 for seat in by_id.values() if seat["vacant"])
    return {
        "roots": roots,
        "summary": {"positions": len(by_id), "filled": len(by_id) - vacant, "vacant": vacant,
                    "inactive_holders": sum(1 for s in by_id.values() if s["holder"] and not s["holder"]["active"])},
        "members_without_position": unseated,
    }


@router.get("/org/positions/{position_id}")
async def get_position(position_id: uuid.UUID, p: Principal = Depends(require("org.read")),
                       tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return _public(await _load(tx, p, position_id))


@router.post("/org/positions", status_code=201)
async def create_position(body: PositionIn, p: Principal = Depends(require("org.manage")),
                          tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    await tx.lock(STRUCTURE_LOCK)
    if body.node_id is not None:
        await _assert_node(tx, p, body.node_id)
    if body.reports_to_id is not None:
        await _assert_manager(tx, body.reports_to_id)
    if body.holder_user_id is not None:
        await assert_active_member(tx, body.holder_user_id, field="holder_user_id", what="The holder of a position")
    created = await tx.fetch_one(
        "INSERT INTO positions (org_id, node_id, title, reports_to_id, holder_user_id, approval_limit_minor) "
        "VALUES (app.current_org(), %(n)s, %(t)s, %(r)s, %(h)s, %(a)s) RETURNING id",
        {"n": body.node_id, "t": body.title, "r": body.reports_to_id, "h": body.holder_user_id,
         "a": body.approval_limit_minor})
    assert created is not None
    await tx.audit("org.position_created", "position", created["id"],
                   {"title": body.title, "reports_to_id": str(body.reports_to_id) if body.reports_to_id else None,
                    "holder_user_id": str(body.holder_user_id) if body.holder_user_id else None,
                    "approval_limit_minor": body.approval_limit_minor})
    await tx.emit("org.position_created", {"position_id": str(created["id"])})
    return _public(await _load(tx, p, created["id"]))


@router.patch("/org/positions/{position_id}")
async def update_position(position_id: uuid.UUID, body: PositionPatch,
                          p: Principal = Depends(require("org.manage")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Edit a seat. Pointing ``reports_to_id`` at the seat itself, or at anything that already
    reports to it, is refused by the database: 422 ``reporting_cycle``."""
    fields = body.model_fields_set
    if not fields:
        raise Invalid("Nothing to change.")
    await tx.lock(STRUCTURE_LOCK)
    position = await _load(tx, p, position_id, lock=True)
    if position["status"] != "active":
        raise Conflict("This position is archived.", code="position_archived")
    if "title" in fields and body.title is None:
        raise Invalid("A position needs a title.", details={"field": "title"})
    if "node_id" in fields and body.node_id is not None:
        await _assert_node(tx, p, body.node_id)
    if "reports_to_id" in fields and body.reports_to_id is not None and body.reports_to_id != position_id:
        await _assert_manager(tx, body.reports_to_id)
    sets = [f"{column} = %({column})s" for column in ("title", "node_id", "reports_to_id", "approval_limit_minor")
            if column in fields]
    await tx.execute(
        f"UPDATE positions SET {', '.join(sets)} WHERE org_id = app.current_org() AND id = %(id)s",  # noqa: S608
        {"id": position_id, "title": body.title, "node_id": body.node_id, "reports_to_id": body.reports_to_id,
         "approval_limit_minor": body.approval_limit_minor})
    detail: dict[str, Any] = {"fields": sorted(fields)}
    if "approval_limit_minor" in fields:
        detail["approval_limit_minor"] = body.approval_limit_minor
    if "reports_to_id" in fields:
        detail["reports_to_id"] = str(body.reports_to_id) if body.reports_to_id else None
    await tx.audit("org.position_updated", "position", position_id, detail)
    await tx.emit("org.position_updated", {"position_id": str(position_id), "fields": sorted(fields)})
    return _public(await _load(tx, p, position_id))


@router.put("/org/positions/{position_id}/holder")
async def assign_holder(position_id: uuid.UUID, body: HolderIn, p: Principal = Depends(require("org.manage")),
                        tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    await tx.lock(STRUCTURE_LOCK)
    position = await _load(tx, p, position_id, lock=True)
    if position["status"] != "active":
        raise Conflict("This position is archived.", code="position_archived")
    await assert_active_member(tx, body.user_id, field="user_id", what="The holder of a position")
    if position["holder_user_id"] != body.user_id:
        await tx.execute("UPDATE positions SET holder_user_id = %(u)s WHERE org_id = app.current_org() AND id = %(i)s",
                         {"u": body.user_id, "i": position_id})
        await tx.audit("org.position_assigned", "position", position_id,
                       {"holder_user_id": str(body.user_id),
                        "previous_holder_user_id": str(position["holder_user_id"]) if position["holder_user_id"] else None})
        await tx.emit("org.position_assigned", {"position_id": str(position_id), "user_id": str(body.user_id)})
    return _public(await _load(tx, p, position_id))


@router.delete("/org/positions/{position_id}/holder")
async def vacate_position(position_id: uuid.UUID, p: Principal = Depends(require("org.manage")),
                          tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Empty the seat. Approvals that name this position fall through to the escalation proxy
    (then the owners) until someone is assigned."""
    await tx.lock(STRUCTURE_LOCK)
    position = await _load(tx, p, position_id, lock=True)
    if position["holder_user_id"] is not None:
        await tx.execute("UPDATE positions SET holder_user_id = NULL WHERE org_id = app.current_org() AND id = %(i)s",
                         {"i": position_id})
        await tx.audit("org.position_vacated", "position", position_id,
                       {"previous_holder_user_id": str(position["holder_user_id"])})
        await tx.emit("org.position_vacated", {"position_id": str(position_id)})
    return _public(await _load(tx, p, position_id))


@router.delete("/org/positions/{position_id}", status_code=204)
async def archive_position(position_id: uuid.UUID, p: Principal = Depends(require("org.manage")),
                           tx: Tx = Depends(tenant_tx, scope="function")) -> None:
    """Positions are archived, not deleted: approval policies and history may still name them."""
    await tx.lock(STRUCTURE_LOCK)
    position = await _load(tx, p, position_id, lock=True)
    if position["status"] != "active":
        return
    reports = await tx.fetch_val(
        "SELECT count(*) FROM positions WHERE org_id = app.current_org() AND reports_to_id = %(i)s "
        "AND status = 'active'", {"i": position_id})
    if reports:
        raise Conflict(f"{reports} position(s) report to this one. Point them at another manager first.",
                       code="has_direct_reports", details={"positions": reports})
    await tx.execute("UPDATE positions SET status = 'archived', holder_user_id = NULL "
                     "WHERE org_id = app.current_org() AND id = %(i)s", {"i": position_id})
    await tx.audit("org.position_archived", "position", position_id, {"title": position["title"]})
    await tx.emit("org.position_archived", {"position_id": str(position_id)})
