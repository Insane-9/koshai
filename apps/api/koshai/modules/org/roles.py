"""Roles: the seven system roles shipped with the product, plus the workspace's own.

* System roles are immutable here; they follow the permission catalogue in code.
* A custom role is a plain list of catalogue permissions — never ``*``, never a wildcard — and
  nobody can put into a role (or edit a role that already holds) a permission they lack
  themselves. That closes the classic escalation path "create a stronger role, assign it to a
  friend".
* Permissions are read from the database on every request, so an edit takes effect on each
  member's next call. No sign-out needed.
"""

from __future__ import annotations

import re
import uuid
from typing import Annotated, Any

import psycopg
from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.deps import Principal, container, require, tenant_tx
from koshai.core.errors import Conflict, Forbidden, Invalid
from koshai.core.permissions import PERMISSIONS, SYSTEM_ROLES
from koshai.modules.org import service
from koshai.modules.org.common import (
    MEMBERS_LOCK,
    controlling_count,
    grants_approval,
    missing_permissions,
    record_mode_change,
    require_human,
)

router = APIRouter(tags=["roles"])

RoleKey = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[a-z][a-z0-9_]{1,40}$")]
RoleName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=80)]
MAX_CUSTOM_ROLES = 100
_SYSTEM_ORDER = {role["key"]: index for index, role in enumerate(SYSTEM_ROLES)}
_MODULE_LABELS = {
    "org": "Workspace & organisation", "approvals": "Approvals", "ledger": "Ledger & reports",
    "capture": "Capture", "commerce": "Payables, receivables & cards", "payroll": "Payroll & people",
    "copilot": "Personal CA copilot", "mail": "Email intelligence", "connectors": "Connectors",
    "audit": "Audit", "trust": "Trust & security", "platform": "Workflows & plugins",
}

_LIST_SQL = (
    "SELECT r.id, r.key, r.name, r.description, r.is_system, r.created_at, "
    "       coalesce((SELECT array_agg(rp.permission ORDER BY rp.permission) FROM role_permissions rp "
    "                  WHERE rp.role_id = r.id), '{}') AS permissions, "
    "       (SELECT count(*) FROM memberships m WHERE m.org_id = r.org_id AND m.role_id = r.id "
    "          AND m.status IN ('active', 'suspended', 'invited')) AS member_count "
    "FROM roles r WHERE r.org_id = app.current_org() AND r.archived_at IS NULL "
)


class RoleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: RoleName
    key: RoleKey | None = None  # derived from the name when omitted
    description: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None
    permissions: list[str] = Field(min_length=1, max_length=len(PERMISSIONS))


class RolePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: RoleName | None = None
    description: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None
    permissions: list[str] | None = Field(default=None, min_length=1, max_length=len(PERMISSIONS))


def _decorate(role: dict[str, Any], p: Principal) -> dict[str, Any]:
    beyond = missing_permissions(p.permissions, role["permissions"])
    role["grants_approval"] = grants_approval(role["permissions"])
    # What the caller could do with this role, so the UI can disable instead of failing.
    role["editable"] = not role["is_system"] and not beyond and p.can("org.roles.manage")
    role["assignable"] = (not beyond and p.can("org.members.manage")
                          and (role["key"] != service.OWNER_ROLE_KEY or p.role_key == service.OWNER_ROLE_KEY))
    return role


def _checked_permissions(p: Principal, permissions: list[str]) -> list[str]:
    wanted = sorted(set(permissions))
    unknown = [perm for perm in wanted if perm not in PERMISSIONS]  # also rejects '*' and 'module.*'
    if unknown:
        raise Invalid("A custom role can only hold permissions from the catalogue (no wildcards).",
                      code="unknown_permission", details={"unknown": unknown, "field": "permissions"})
    beyond = missing_permissions(p.permissions, wanted)
    if beyond:
        raise Forbidden("You cannot put permissions you do not hold yourself into a role.",
                        code="privilege_escalation", details={"permissions": beyond})
    return wanted


def _slug(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    if not slug or not slug[0].isalpha():
        slug = f"role_{slug}".rstrip("_")
    return slug[:38] if len(slug) >= 2 else "custom_role"


@router.get("/org/permissions")
async def permission_catalogue(p: Principal = Depends(require("org.read"))) -> dict[str, Any]:
    """Every permission a role can hold, grouped by module. ``held`` = the caller has it and may
    therefore put it into a custom role."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for key, description in PERMISSIONS.items():
        groups.setdefault(key.split(".", 1)[0], []).append(
            {"key": key, "description": description, "held": p.can(key)})
    return {"modules": [{"module": module, "label": _MODULE_LABELS.get(module, module.title()),
                         "permissions": perms} for module, perms in groups.items()],
            "total": len(PERMISSIONS)}


@router.get("/org/roles")
async def list_roles(p: Principal = Depends(require("org.read")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    rows = await tx.fetch_all(_LIST_SQL)
    rows.sort(key=lambda r: (not r["is_system"], _SYSTEM_ORDER.get(r["key"], 99) if r["is_system"] else 0,
                             r["name"].lower()))
    return {"items": [_decorate(r, p) for r in rows], "total": len(rows)}


@router.get("/org/roles/{role_id}")
async def get_role(role_id: uuid.UUID, p: Principal = Depends(require("org.read")),
                   tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    await service.role_by_id(tx, role_id)
    row = await tx.fetch_one(_LIST_SQL + "AND r.id = %(i)s", {"i": role_id})
    assert row is not None
    return _decorate(row, p)


@router.post("/org/roles", status_code=201)
async def create_role(body: RoleIn, p: Principal = Depends(require("org.roles.manage", step_up=True)),
                      tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    require_human(p, "Editing roles")
    permissions = _checked_permissions(p, body.permissions)
    await tx.lock(MEMBERS_LOCK)
    await service.assert_actor_current(tx, p)
    custom = int(await tx.fetch_val("SELECT count(*) FROM roles WHERE org_id = app.current_org() AND NOT is_system "
                                    "AND archived_at IS NULL") or 0)
    if custom >= MAX_CUSTOM_ROLES:
        raise Conflict(f"A workspace can have at most {MAX_CUSTOM_ROLES} custom roles.", code="role_limit")
    key = body.key or _slug(body.name)
    taken = {r["key"] for r in await tx.fetch_all("SELECT key FROM roles WHERE org_id = app.current_org()")}
    if body.key is not None and key in taken:
        raise Conflict(f"A role with the key '{key}' already exists.", code="role_key_in_use", details={"field": "key"})
    suffix = 2
    base = key
    while key in taken:
        key = f"{base}_{suffix}"
        suffix += 1
    created = await tx.fetch_one(
        "INSERT INTO roles (org_id, key, name, description, is_system) "
        "VALUES (app.current_org(), %(k)s, %(n)s, %(d)s, false) RETURNING id",
        {"k": key, "n": body.name, "d": body.description})
    assert created is not None
    await tx.execute(
        "INSERT INTO role_permissions (org_id, role_id, permission) "
        "SELECT app.current_org(), %(r)s, perm FROM unnest(%(p)s::text[]) AS perm",
        {"r": created["id"], "p": permissions})
    await tx.audit("org.role_created", "role", created["id"], {"key": key, "name": body.name, "permissions": permissions})
    await tx.emit("org.role_created", {"role_id": str(created["id"]), "key": key})
    row = await tx.fetch_one(_LIST_SQL + "AND r.id = %(i)s", {"i": created["id"]})
    assert row is not None
    return _decorate(row, p)


@router.patch("/org/roles/{role_id}")
async def update_role(role_id: uuid.UUID, body: RolePatch,
                      p: Principal = Depends(require("org.roles.manage", step_up=True)),
                      tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Rename a custom role or replace its permissions. Members feel the change on their next request."""
    fields = body.model_fields_set
    if not fields:
        raise Invalid("Nothing to change.")
    require_human(p, "Editing roles")
    await tx.lock(MEMBERS_LOCK)
    await service.assert_actor_current(tx, p)
    role = await service.role_by_id(tx, role_id, lock=True)
    if role["is_system"]:
        raise Forbidden("System roles cannot be edited. Create a custom role instead.", code="system_role_immutable")
    beyond = missing_permissions(p.permissions, role["permissions"])
    if beyond:
        raise Forbidden("This role already holds permissions you do not have, so you cannot edit it.",
                        code="insufficient_authority", details={"permissions": beyond})
    if "name" in fields:
        if body.name is None:
            raise Invalid("A role needs a name.", details={"field": "name"})
        await tx.execute("UPDATE roles SET name = %(n)s WHERE org_id = app.current_org() AND id = %(i)s",
                         {"n": body.name, "i": role_id})
    if "description" in fields:
        await tx.execute("UPDATE roles SET description = %(d)s WHERE org_id = app.current_org() AND id = %(i)s",
                         {"d": body.description, "i": role_id})

    detail: dict[str, Any] = {"key": role["key"], "fields": sorted(fields)}
    if "permissions" in fields:
        if body.permissions is None:
            raise Invalid("A role needs at least one permission.", details={"field": "permissions"})
        permissions = _checked_permissions(p, body.permissions)
        before = await controlling_count(tx)
        added = sorted(set(permissions) - set(role["permissions"]))
        removed = sorted(set(role["permissions"]) - set(permissions))
        await tx.execute("DELETE FROM role_permissions WHERE org_id = app.current_org() AND role_id = %(r)s "
                         "AND NOT (permission = ANY (%(p)s))", {"r": role_id, "p": permissions})
        await tx.execute(
            "INSERT INTO role_permissions (org_id, role_id, permission) "
            "SELECT app.current_org(), %(r)s, perm FROM unnest(%(p)s::text[]) AS perm ON CONFLICT DO NOTHING",
            {"r": role_id, "p": permissions})
        rerouted = 0
        if grants_approval(role["permissions"]) and not grants_approval(permissions):
            # Its holders can no longer approve: hand over whatever was waiting on them.
            holders = await tx.fetch_all(
                "SELECT user_id FROM memberships WHERE org_id = app.current_org() AND role_id = %(r)s "
                "AND status = 'active'", {"r": role_id})
            for holder in holders:
                rerouted += await service.after_authority_change(tx, holder["user_id"], permissions)
        detail.update({"added": added, "removed": removed, "approvals_rerouted": rerouted})
        await record_mode_change(tx, before, cause="role_permissions_changed")
    await tx.audit("org.role_updated", "role", role_id, detail)
    await tx.emit("org.role_updated", {"role_id": str(role_id), "key": role["key"], "fields": sorted(fields)})
    row = await tx.fetch_one(_LIST_SQL + "AND r.id = %(i)s", {"i": role_id})
    assert row is not None
    return _decorate(row, p)


@router.delete("/org/roles/{role_id}", status_code=204)
async def delete_role(role_id: uuid.UUID, c: Container = Depends(container),
                      p: Principal = Depends(require("org.roles.manage", step_up=True)),
                      tx: Tx = Depends(tenant_tx, scope="function")) -> None:
    """Delete a custom role nobody holds. If history still points at it (an old invitation, a
    removed member) it is retired instead: it disappears, grants nothing, and its key is freed."""
    require_human(p, "Editing roles")
    assert p.org_id is not None
    await tx.lock(MEMBERS_LOCK)
    await service.assert_actor_current(tx, p)
    role = await service.role_by_id(tx, role_id, lock=True)
    if role["is_system"]:
        raise Forbidden("System roles cannot be deleted.", code="system_role_immutable")
    beyond = missing_permissions(p.permissions, role["permissions"])
    if beyond:
        raise Forbidden("This role holds permissions you do not have, so you cannot delete it.",
                        code="insufficient_authority", details={"permissions": beyond})
    holders = int(await tx.fetch_val(
        "SELECT count(*) FROM memberships WHERE org_id = app.current_org() AND role_id = %(r)s "
        "AND status IN ('active', 'suspended', 'invited')", {"r": role_id}) or 0)
    if holders:
        raise Conflict(f"{holders} member(s) still hold this role. Move them to another role first.",
                       code="role_in_use", details={"members": holders})
    pending = await service.pending_invitations_for_role(c, p.org_id, role_id)
    if pending:
        raise Conflict(f"{pending} pending invitation(s) offer this role. Withdraw them first.",
                       code="role_in_use", details={"invitations": pending})
    retired = False
    try:
        async with tx.conn.transaction():  # savepoint: a foreign-key refusal must not poison the request
            await tx.execute("DELETE FROM roles WHERE org_id = app.current_org() AND id = %(r)s", {"r": role_id})
    except psycopg.errors.ForeignKeyViolation:
        retired = True
        tombstone = f"x{uuid.uuid4().hex[:11]}_{role['key']}"[:41]
        await tx.execute("DELETE FROM role_permissions WHERE org_id = app.current_org() AND role_id = %(r)s",
                         {"r": role_id})
        await tx.execute("UPDATE roles SET archived_at = now(), key = %(k)s WHERE org_id = app.current_org() "
                         "AND id = %(r)s", {"k": tombstone, "r": role_id})
    await tx.audit("org.role_deleted", "role", role_id,
                   {"key": role["key"], "name": role["name"], "retired_only": retired})
    await tx.emit("org.role_deleted", {"role_id": str(role_id), "key": role["key"]})
