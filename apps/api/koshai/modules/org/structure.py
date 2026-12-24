"""The org tree: business units -> departments -> cost centres -> teams, per legal entity.

Restructuring is non-destructive. Units are moved, locked or archived — never deleted — so
ledger lines and approval history that reference them stay explainable. Cycles and runaway
depth are refused by the database (``KX020`` -> 422 ``org_cycle``).
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, StringConstraints

from koshai.core.db import Tx
from koshai.core.deps import Principal, require, tenant_tx
from koshai.core.errors import Conflict, Invalid, NotFound
from koshai.modules.org.common import STRUCTURE_LOCK, Title, split_total

router = APIRouter(tags=["org"])

NodeKind = Literal["business_unit", "department", "cost_center", "team"]
NodeCode = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,31}$")]

# A unit may sit under a unit of the same or a broader kind, never under a narrower one.
_RANK: dict[str, int] = {"business_unit": 0, "department": 1, "cost_center": 2, "team": 3}

_COLUMNS = (
    "n.id, n.entity_id, n.parent_id, n.kind, n.code, n.name, n.status, n.owner_user_id, "
    "ou.full_name AS owner_name, n.created_at, n.updated_at"
)


class NodeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entity_id: uuid.UUID | None = None  # defaults to the parent's entity, else the default entity
    parent_id: uuid.UUID | None = None
    kind: NodeKind
    code: NodeCode
    name: Title
    owner_user_id: uuid.UUID | None = None


class NodePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: NodeKind | None = None
    code: NodeCode | None = None
    name: Title | None = None
    owner_user_id: uuid.UUID | None = None


class MoveIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    parent_id: uuid.UUID | None = None  # null = top level of its entity


async def _load(tx: Tx, p: Principal, node_id: uuid.UUID, *, lock: bool = False) -> dict[str, Any]:
    row = await tx.fetch_one(
        f"SELECT {_COLUMNS} FROM org_nodes n LEFT JOIN users ou ON ou.id = n.owner_user_id "  # noqa: S608
        "WHERE n.org_id = app.current_org() AND n.id = %(i)s" + (" FOR UPDATE OF n" if lock else ""),
        {"i": node_id})
    if row is None or not p.can_see_entity(row["entity_id"]):
        raise NotFound("Org unit not found.")
    return row


async def assert_active_member(tx: Tx, user_id: uuid.UUID, *, field: str, what: str) -> None:
    ok = await tx.fetch_val(
        "SELECT 1 FROM memberships WHERE org_id = app.current_org() AND user_id = %(u)s AND status = 'active' "
        "AND (expires_at IS NULL OR expires_at > now())", {"u": user_id})
    if not ok:
        raise Invalid(f"{what} must be an active member of this workspace.", code="not_an_active_member",
                      details={"field": field})


def _assert_nesting(kind: str, parent: dict[str, Any] | None) -> None:
    if parent is not None and _RANK[kind] < _RANK[parent["kind"]]:
        raise Invalid(
            f"A {kind.replace('_', ' ')} cannot sit beneath a {parent['kind'].replace('_', ' ')}. "
            "The order is business unit, department, cost centre, team.", code="invalid_nesting",
            details={"field": "parent_id"})


async def _assert_code_free(tx: Tx, code: str, *, except_id: uuid.UUID | None = None) -> None:
    if await tx.fetch_val("SELECT 1 FROM org_nodes WHERE org_id = app.current_org() AND code = %(c)s "
                          "AND id IS DISTINCT FROM %(x)s", {"c": code, "x": except_id}):
        raise Conflict(f"The code “{code}” is already used by another unit.", code="code_in_use",
                       details={"field": "code"})


@router.get("/org/nodes")
async def list_nodes(entity_id: uuid.UUID | None = None, kind: NodeKind | None = None,
                     status: Literal["active", "locked", "archived"] | None = None, include_archived: bool = False,
                     limit: int = 200, offset: int = 0,
                     p: Principal = Depends(require("org.read")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Flat list, for pickers (e.g. "which cost centre?")."""
    rows = await tx.fetch_all(
        f"SELECT {_COLUMNS}, count(*) OVER () AS total "  # noqa: S608
        "FROM org_nodes n LEFT JOIN users ou ON ou.id = n.owner_user_id "
        "WHERE n.org_id = app.current_org() "
        "AND (%(entity)s::uuid IS NULL OR n.entity_id = %(entity)s) "
        "AND (%(kind)s::text IS NULL OR n.kind = %(kind)s) "
        "AND (%(status)s::text IS NULL OR n.status = %(status)s) "
        "AND (%(status)s::text IS NOT NULL OR %(all)s OR n.status <> 'archived') "
        "AND (%(scope)s::uuid[] IS NULL OR n.entity_id = ANY (%(scope)s)) "
        "ORDER BY n.code LIMIT %(l)s OFFSET %(o)s",
        {"entity": entity_id, "kind": kind, "status": status, "all": include_archived,
         "scope": list(p.entity_scope) if p.entity_scope is not None else None,
         "l": max(1, min(limit, 500)), "o": max(0, offset)})
    items, total = split_total(rows)
    return {"items": items, "total": total}


@router.get("/org/tree")
async def org_tree(entity_id: uuid.UUID | None = None, include_archived: bool = False,
                   p: Principal = Depends(require("org.read")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Nested org tree per entity, with roll-ups for every unit: direct children, all descendants,
    seats (positions) in the subtree and how many of them are vacant."""
    scope = list(p.entity_scope) if p.entity_scope is not None else None
    entities = await tx.fetch_all(
        "SELECT id, name, entity_type, is_default, status FROM entities WHERE org_id = app.current_org() "
        "AND status = 'active' AND (%(e)s::uuid IS NULL OR id = %(e)s) "
        "AND (%(scope)s::uuid[] IS NULL OR id = ANY (%(scope)s)) ORDER BY is_default DESC, created_at",
        {"e": entity_id, "scope": scope})
    if entity_id is not None and not entities:
        raise NotFound("Entity not found.")
    nodes = await tx.fetch_all(
        f"SELECT {_COLUMNS}, "  # noqa: S608
        " (SELECT count(*) FROM positions ps WHERE ps.org_id = n.org_id AND ps.node_id = n.id "
        "     AND ps.status = 'active') AS own_positions, "
        " (SELECT count(*) FROM positions ps WHERE ps.org_id = n.org_id AND ps.node_id = n.id "
        "     AND ps.status = 'active' AND ps.holder_user_id IS NULL) AS own_vacant "
        "FROM org_nodes n LEFT JOIN users ou ON ou.id = n.owner_user_id "
        "WHERE n.org_id = app.current_org() AND n.entity_id = ANY (%(ids)s) "
        "AND (%(all)s OR n.status <> 'archived') ORDER BY n.code",
        {"ids": [e["id"] for e in entities], "all": include_archived})

    by_id: dict[uuid.UUID, dict[str, Any]] = {}
    for row in nodes:
        by_id[row["id"]] = {
            "id": row["id"], "entity_id": row["entity_id"], "parent_id": row["parent_id"], "kind": row["kind"],
            "code": row["code"], "name": row["name"], "status": row["status"],
            "owner": ({"user_id": row["owner_user_id"], "name": row["owner_name"]}
                      if row["owner_user_id"] else None),
            "children": [],
            "rollup": {"children": 0, "descendants": 0, "positions": int(row["own_positions"]),
                       "vacant_positions": int(row["own_vacant"])},
        }
    roots: dict[uuid.UUID, list[dict[str, Any]]] = {e["id"]: [] for e in entities}
    for node in by_id.values():
        parent = by_id.get(node["parent_id"]) if node["parent_id"] else None
        if parent is not None:
            parent["children"].append(node)
        else:
            # Top level — or a live unit whose archived parent is hidden: show it rather than lose it.
            roots[node["entity_id"]].append(node)

    def roll(node: dict[str, Any]) -> None:
        # Depth is bounded at 32 by the database trigger, so recursion is safe.
        node["rollup"]["children"] = len(node["children"])
        for child in node["children"]:
            roll(child)
            node["rollup"]["descendants"] += 1 + child["rollup"]["descendants"]
            node["rollup"]["positions"] += child["rollup"]["positions"]
            node["rollup"]["vacant_positions"] += child["rollup"]["vacant_positions"]

    out: list[dict[str, Any]] = []
    for entity in entities:
        tops = roots[entity["id"]]
        for top in tops:
            roll(top)
        out.append({
            **entity, "nodes": tops,
            "rollup": {"children": len(tops),
                       "descendants": sum(1 + t["rollup"]["descendants"] for t in tops),
                       "positions": sum(t["rollup"]["positions"] for t in tops),
                       "vacant_positions": sum(t["rollup"]["vacant_positions"] for t in tops)},
        })
    unattached = await tx.fetch_one(
        "SELECT count(*) AS positions, count(*) FILTER (WHERE holder_user_id IS NULL) AS vacant "
        "FROM positions WHERE org_id = app.current_org() AND status = 'active' AND node_id IS NULL")
    assert unattached is not None
    return {"entities": out, "total_nodes": len(by_id),
            "unattached_positions": {"positions": unattached["positions"], "vacant_positions": unattached["vacant"]}}


@router.get("/org/nodes/{node_id}")
async def get_node(node_id: uuid.UUID, p: Principal = Depends(require("org.read")),
                   tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await _load(tx, p, node_id)


@router.post("/org/nodes", status_code=201)
async def create_node(body: NodeIn, p: Principal = Depends(require("org.manage")),
                      tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    await tx.lock(STRUCTURE_LOCK)
    parent: dict[str, Any] | None = None
    if body.parent_id is not None:
        try:
            parent = await _load(tx, p, body.parent_id)
        except NotFound:
            raise Invalid("The parent unit does not exist.", code="invalid_parent",
                          details={"field": "parent_id"}) from None
        if parent["status"] == "archived":
            raise Invalid("The parent unit is archived.", code="invalid_parent", details={"field": "parent_id"})
        if body.entity_id is not None and body.entity_id != parent["entity_id"]:
            raise Invalid("A unit belongs to the same legal entity as its parent.", code="entity_mismatch",
                          details={"field": "entity_id"})
    entity_id = body.entity_id or (parent["entity_id"] if parent else None)
    if entity_id is None:
        entity_id = await tx.fetch_val(
            "SELECT id FROM entities WHERE org_id = app.current_org() AND status = 'active' "
            "AND (%(scope)s::uuid[] IS NULL OR id = ANY (%(scope)s)) ORDER BY is_default DESC, created_at LIMIT 1",
            {"scope": list(p.entity_scope) if p.entity_scope is not None else None})
    entity_ok = entity_id is not None and p.can_see_entity(entity_id) and await tx.fetch_val(
        "SELECT 1 FROM entities WHERE org_id = app.current_org() AND id = %(e)s AND status = 'active'",
        {"e": entity_id})
    if not entity_ok:
        raise Invalid("Pick a live legal entity for this unit.", code="invalid_entity", details={"field": "entity_id"})
    _assert_nesting(body.kind, parent)
    await _assert_code_free(tx, body.code)
    if body.owner_user_id is not None:
        await assert_active_member(tx, body.owner_user_id, field="owner_user_id", what="The owner of a unit")
    created = await tx.fetch_one(
        "INSERT INTO org_nodes (org_id, entity_id, parent_id, kind, code, name, owner_user_id) "
        "VALUES (app.current_org(), %(e)s, %(p)s, %(k)s, %(c)s, %(n)s, %(o)s) RETURNING id",
        {"e": entity_id, "p": body.parent_id, "k": body.kind, "c": body.code, "n": body.name,
         "o": body.owner_user_id})
    assert created is not None
    await tx.audit("org.node_created", "org_node", created["id"],
                   {"kind": body.kind, "code": body.code, "name": body.name,
                    "parent_id": str(body.parent_id) if body.parent_id else None})
    await tx.emit("org.node_created", {"node_id": str(created["id"]), "kind": body.kind, "code": body.code})
    return await _load(tx, p, created["id"])


@router.patch("/org/nodes/{node_id}")
async def update_node(node_id: uuid.UUID, body: NodePatch, p: Principal = Depends(require("org.manage")),
                      tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    fields = body.model_fields_set
    if not fields:
        raise Invalid("Nothing to change.")
    await tx.lock(STRUCTURE_LOCK)
    node = await _load(tx, p, node_id, lock=True)
    if node["status"] == "archived":
        raise Conflict("This unit is archived. Restore it before editing.", code="node_archived")
    for required in ("kind", "code", "name"):
        if required in fields and getattr(body, required) is None:
            raise Invalid(f"'{required}' cannot be empty.", details={"field": required})
    if "kind" in fields and body.kind != node["kind"]:
        assert body.kind is not None
        parent = await _load(tx, p, node["parent_id"]) if node["parent_id"] else None
        _assert_nesting(body.kind, parent)
        broader = await tx.fetch_val(
            "SELECT count(*) FROM org_nodes WHERE org_id = app.current_org() AND parent_id = %(i)s "
            "AND status <> 'archived' AND kind = ANY (%(kinds)s)",
            {"i": node_id, "kinds": [k for k, rank in _RANK.items() if rank < _RANK[body.kind]]})
        if broader:
            raise Invalid("Units beneath this one are of a broader kind than the one you picked.",
                          code="invalid_nesting", details={"field": "kind"})
    if "code" in fields and body.code != node["code"]:
        assert body.code is not None
        await _assert_code_free(tx, body.code, except_id=node_id)
    if "owner_user_id" in fields and body.owner_user_id is not None:
        await assert_active_member(tx, body.owner_user_id, field="owner_user_id", what="The owner of a unit")
    sets = [f"{column} = %({column})s" for column in ("kind", "code", "name", "owner_user_id") if column in fields]
    await tx.execute(
        f"UPDATE org_nodes SET {', '.join(sets)} WHERE org_id = app.current_org() AND id = %(id)s",  # noqa: S608
        {"id": node_id, "kind": body.kind, "code": body.code, "name": body.name, "owner_user_id": body.owner_user_id})
    await tx.audit("org.node_updated", "org_node", node_id, {"fields": sorted(fields)})
    await tx.emit("org.node_updated", {"node_id": str(node_id), "fields": sorted(fields)})
    return await _load(tx, p, node_id)


@router.post("/org/nodes/{node_id}/move")
async def move_node(node_id: uuid.UUID, body: MoveIn, p: Principal = Depends(require("org.manage")),
                    tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Re-parent a unit (and everything beneath it). Moving a unit under itself or one of its own
    descendants is refused by the database: 422 ``org_cycle``."""
    await tx.lock(STRUCTURE_LOCK)
    node = await _load(tx, p, node_id, lock=True)
    if node["status"] == "archived":
        raise Conflict("This unit is archived. Restore it before moving it.", code="node_archived")
    parent: dict[str, Any] | None = None
    if body.parent_id is not None:
        try:
            parent = await _load(tx, p, body.parent_id)
        except NotFound:
            raise Invalid("The destination unit does not exist.", code="invalid_parent",
                          details={"field": "parent_id"}) from None
        if parent["status"] == "archived":
            raise Invalid("The destination unit is archived.", code="invalid_parent", details={"field": "parent_id"})
        if parent["entity_id"] != node["entity_id"]:
            raise Invalid("A unit can only be moved within its own legal entity.", code="entity_mismatch",
                          details={"field": "parent_id"})
    if body.parent_id != node["parent_id"]:
        # The cycle trigger raises KX020, which the API reports as 422 org_cycle. It runs before the
        # nesting check so that "under its own descendant" is always named for what it is.
        await tx.execute("UPDATE org_nodes SET parent_id = %(p)s WHERE org_id = app.current_org() AND id = %(i)s",
                         {"p": body.parent_id, "i": node_id})
        _assert_nesting(node["kind"], parent)
        await tx.audit("org.node_moved", "org_node", node_id,
                       {"from": str(node["parent_id"]) if node["parent_id"] else None,
                        "to": str(body.parent_id) if body.parent_id else None})
        await tx.emit("org.node_moved", {"node_id": str(node_id),
                                         "parent_id": str(body.parent_id) if body.parent_id else None})
    return await _load(tx, p, node_id)


async def _set_status(tx: Tx, p: Principal, node_id: uuid.UUID, target: str) -> dict[str, Any]:
    await tx.lock(STRUCTURE_LOCK)
    node = await _load(tx, p, node_id, lock=True)
    current = node["status"]
    if current == target:
        return node
    if target == "locked" and current != "active":
        raise Conflict("Only an active unit can be locked.", code="invalid_status_change")
    if target == "active" and current == "archived":
        parent_archived = node["parent_id"] and await tx.fetch_val(
            "SELECT status = 'archived' FROM org_nodes WHERE org_id = app.current_org() AND id = %(i)s",
            {"i": node["parent_id"]})
        if parent_archived:
            raise Conflict("Restore the unit above this one first, or move this unit elsewhere.",
                           code="parent_archived")
        if not await tx.fetch_val("SELECT 1 FROM entities WHERE org_id = app.current_org() AND id = %(e)s "
                                  "AND status = 'active'", {"e": node["entity_id"]}):
            raise Conflict("This unit's legal entity is archived.", code="entity_archived")
    if target == "archived":
        children = await tx.fetch_val(
            "SELECT count(*) FROM org_nodes WHERE org_id = app.current_org() AND parent_id = %(i)s "
            "AND status <> 'archived'", {"i": node_id})
        if children:
            raise Conflict(f"{children} unit(s) beneath this one are still in use. Archive or move them first.",
                           code="has_active_children", details={"children": children})
        seats = await tx.fetch_val(
            "SELECT count(*) FROM positions WHERE org_id = app.current_org() AND node_id = %(i)s "
            "AND status = 'active'", {"i": node_id})
        if seats:
            raise Conflict(f"{seats} position(s) still belong to this unit. Move or archive them first.",
                           code="has_active_positions", details={"positions": seats})
    await tx.execute("UPDATE org_nodes SET status = %(s)s WHERE org_id = app.current_org() AND id = %(i)s",
                     {"s": target, "i": node_id})
    action = {("active", "locked"): "locked", ("locked", "active"): "unlocked",
              ("archived", "active"): "restored"}.get((current, target), "archived")
    await tx.audit(f"org.node_{action}", "org_node", node_id, {"code": node["code"], "from": current, "to": target})
    await tx.emit(f"org.node_{action}", {"node_id": str(node_id), "code": node["code"], "status": target})
    return await _load(tx, p, node_id)


@router.post("/org/nodes/{node_id}/lock")
async def lock_node(node_id: uuid.UUID, p: Principal = Depends(require("org.manage")),
                    tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Stop new postings to a cost centre without hiding it. The ledger books anything that still
    arrives as unassigned and alerts finance."""
    return await _set_status(tx, p, node_id, "locked")


@router.post("/org/nodes/{node_id}/unlock")
async def unlock_node(node_id: uuid.UUID, p: Principal = Depends(require("org.manage")),
                      tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    node = await _load(tx, p, node_id)
    if node["status"] == "archived":
        raise Conflict("This unit is archived, not locked. Restore it instead.", code="invalid_status_change")
    return await _set_status(tx, p, node_id, "active")


@router.post("/org/nodes/{node_id}/archive")
async def archive_node(node_id: uuid.UUID, p: Principal = Depends(require("org.manage")),
                       tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await _set_status(tx, p, node_id, "archived")


@router.post("/org/nodes/{node_id}/restore")
async def restore_node(node_id: uuid.UUID, p: Principal = Depends(require("org.manage")),
                       tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    node = await _load(tx, p, node_id)
    if node["status"] == "locked":
        raise Conflict("This unit is locked, not archived. Unlock it instead.", code="invalid_status_change")
    return await _set_status(tx, p, node_id, "active")
