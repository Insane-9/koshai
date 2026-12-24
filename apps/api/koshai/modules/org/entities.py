"""Legal entities: the companies, firms and proprietorships whose books live in this workspace.

* PAN is envelope-encrypted with the tenant key (``pan_enc``); lists show only the last four
  characters. Revealing the full number needs a fresh authenticator code and is audited.
  (A GSTIN is a public registration number printed on every invoice and, by its statutory
  format, contains the registrant's PAN. It is stored as given; it is kept out of audit
  details and events so those never carry a PAN indirectly.)
* Conversion (sole proprietorship -> private limited, firm -> LLP ...) never rewrites history:
  a *successor* entity is created with ``converted_from_entity_id`` and ``books_start_date``.
  Entries before that date stay in the predecessor's books, entries from it go to the successor.
* Entities are archived, never deleted, and only once nothing can still post to them.
"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, StringConstraints

from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.deps import Principal, container, require, tenant_tx
from koshai.core.errors import Conflict, Invalid, NotFound
from koshai.modules.org import validators
from koshai.modules.org.common import (
    STRUCTURE_LOCK,
    Name,
    StateCode,
    notify,
    require_step_up,
    require_unscoped,
)

router = APIRouter(tags=["org"])

EntityType = Literal["sole_prop", "partnership", "llp", "opc", "pvt_ltd", "public_ltd", "huf", "trust", "other"]
Identifier = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]
PAN_FIELD = "entities.pan"

_COLUMNS = (
    "e.id, e.name, e.legal_name, e.entity_type, e.state_code, e.gstin, e.pan_last4, e.cin, e.incorporated_on, "
    "e.parent_entity_id, e.converted_from_entity_id, e.books_start_date, e.is_default, e.status, "
    "e.created_at, e.updated_at, "
    "(SELECT s.id FROM entities s WHERE s.org_id = e.org_id AND s.converted_from_entity_id = e.id "
    "   AND s.status = 'active' LIMIT 1) AS successor_entity_id, "
    "EXISTS (SELECT 1 FROM journal_entries j WHERE j.org_id = e.org_id AND j.entity_id = e.id) AS has_postings"
)


class EntityIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Name
    legal_name: Name | None = None
    entity_type: EntityType = "pvt_ltd"
    state_code: StateCode | None = None
    gstin: Identifier | None = None
    pan: Identifier | None = None
    cin: Identifier | None = None
    incorporated_on: date | None = None
    parent_entity_id: uuid.UUID | None = None
    books_start_date: date | None = None


class EntityPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Name | None = None
    legal_name: Name | None = None
    entity_type: EntityType | None = None
    state_code: StateCode | None = None
    gstin: Identifier | None = None
    pan: Identifier | None = None
    cin: Identifier | None = None
    incorporated_on: date | None = None
    parent_entity_id: uuid.UUID | None = None
    books_start_date: date | None = None


class ConvertIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Name
    legal_name: Name | None = None
    entity_type: EntityType
    books_start_date: date
    incorporated_on: date | None = None
    state_code: StateCode | None = None
    gstin: Identifier | None = None
    pan: Identifier | None = None
    cin: Identifier | None = None
    make_default: bool = True
    move_org_structure: bool = True


def _upper(code: str | None) -> str | None:
    return code.upper() if code else None


def _public(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    last4 = out.pop("pan_last4", None)
    out["has_pan"] = last4 is not None
    out["pan_masked"] = f"••••••{last4}" if last4 else None
    out["gstin_state_code"] = validators.gstin_state(out["gstin"]) if out.get("gstin") else None
    return out


async def _load(tx: Tx, p: Principal, entity_id: uuid.UUID, *, lock: bool = False) -> dict[str, Any]:
    row = await tx.fetch_one(
        f"SELECT {_COLUMNS} FROM entities e WHERE e.org_id = app.current_org() AND e.id = %(i)s"  # noqa: S608
        + (" FOR UPDATE OF e" if lock else ""), {"i": entity_id})
    if row is None or not p.can_see_entity(entity_id):
        raise NotFound("Entity not found.")
    return row


async def _assert_parent(tx: Tx, entity_id: uuid.UUID | None, parent_id: uuid.UUID) -> None:
    """The parent must be a live entity of this workspace, and never the entity itself or one of
    its own subsidiaries (a group structure is a tree)."""
    chain = await tx.fetch_all(
        "WITH RECURSIVE up AS ("
        "  SELECT e.id, e.parent_entity_id, e.status, 0 AS depth FROM entities e "
        "   WHERE e.org_id = app.current_org() AND e.id = %(p)s "
        "  UNION ALL "
        "  SELECT e.id, e.parent_entity_id, e.status, up.depth + 1 FROM up "
        "    JOIN entities e ON e.org_id = app.current_org() AND e.id = up.parent_entity_id WHERE up.depth < 32) "
        "SELECT id, status, depth FROM up ORDER BY depth", {"p": parent_id})
    if not chain or chain[0]["status"] != "active":
        raise Invalid("The parent entity does not exist or is archived.", code="invalid_parent_entity",
                      details={"field": "parent_entity_id"})
    if entity_id is not None and any(link["id"] == entity_id for link in chain):
        raise Invalid("An entity cannot be its own parent, directly or through its subsidiaries.",
                      code="entity_cycle", details={"field": "parent_entity_id"})


async def _assert_gstin_free(tx: Tx, gstin: str, *, except_id: uuid.UUID | None = None) -> None:
    taken = await tx.fetch_val(
        "SELECT name FROM entities WHERE org_id = app.current_org() AND gstin = %(g)s AND status = 'active' "
        "AND id IS DISTINCT FROM %(x)s LIMIT 1", {"g": gstin, "x": except_id})
    if taken:
        raise Conflict(f"That GSTIN is already registered to “{taken}”.", code="gstin_in_use",
                       details={"field": "gstin"})


def _normalise(entity_type: str, *, gstin: str | None, pan: str | None, cin: str | None,
               known_pan: str | None = None) -> tuple[str | None, str | None, str | None]:
    """Validate the identifiers together. ``known_pan`` is the stored PAN when only the GSTIN changes."""
    gstin_ok = validators.validate_gstin(gstin) if gstin else None
    pan_ok = validators.validate_pan(pan, entity_type=entity_type) if pan else None
    cin_ok = validators.validate_cin(cin) if cin else None
    reference_pan = pan_ok or known_pan
    if gstin_ok and reference_pan:
        validators.assert_gstin_embeds_pan(gstin_ok, reference_pan)
    return gstin_ok, pan_ok, cin_ok


@router.get("/org/entities")
async def list_entities(include_archived: bool = False, p: Principal = Depends(require("org.read")),
                        tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    rows = await tx.fetch_all(
        f"SELECT {_COLUMNS} FROM entities e WHERE e.org_id = app.current_org() "  # noqa: S608
        "AND (%(all)s OR e.status = 'active') AND (%(scope)s::uuid[] IS NULL OR e.id = ANY (%(scope)s)) "
        "ORDER BY e.is_default DESC, e.status, e.created_at",
        {"all": include_archived, "scope": list(p.entity_scope) if p.entity_scope is not None else None})
    return {"items": [_public(r) for r in rows], "total": len(rows)}


@router.get("/org/entities/{entity_id}")
async def get_entity(entity_id: uuid.UUID, p: Principal = Depends(require("org.read")),
                     tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return _public(await _load(tx, p, entity_id))


@router.post("/org/entities", status_code=201)
async def create_entity(body: EntityIn, p: Principal = Depends(require("org.manage")),
                        tx: Tx = Depends(tenant_tx, scope="function"), c: Container = Depends(container)) -> dict[str, Any]:
    require_unscoped(p, "Adding a legal entity")
    await tx.lock(STRUCTURE_LOCK)
    gstin, pan, cin = _normalise(body.entity_type, gstin=body.gstin, pan=body.pan, cin=body.cin)
    if gstin:
        await _assert_gstin_free(tx, gstin)
    if body.parent_entity_id is not None:
        await _assert_parent(tx, None, body.parent_entity_id)
    pan_enc = (await c.keyring.cipher(tx)).encrypt(PAN_FIELD, pan) if pan else None
    created = await tx.fetch_one(
        "INSERT INTO entities (org_id, name, legal_name, entity_type, state_code, gstin, pan_enc, pan_last4, cin, "
        " incorporated_on, parent_entity_id, books_start_date) "
        "VALUES (app.current_org(), %(name)s, %(legal)s, %(type)s, %(state)s, %(gstin)s, %(pan_enc)s, %(last4)s, "
        " %(cin)s, %(inc)s, %(parent)s, %(books)s) RETURNING id",
        {"name": body.name, "legal": body.legal_name or body.name, "type": body.entity_type,
         "state": _upper(body.state_code) or (validators.gstin_state(gstin) if gstin else None), "gstin": gstin,
         "pan_enc": pan_enc, "last4": pan[-4:] if pan else None, "cin": cin, "inc": body.incorporated_on,
         "parent": body.parent_entity_id, "books": body.books_start_date})
    assert created is not None
    await tx.audit("org.entity_created", "entity", created["id"],
                   {"name": body.name, "entity_type": body.entity_type, "gstin_set": gstin is not None,
                    "pan_set": pan is not None})
    await tx.emit("org.entity_created", {"entity_id": str(created["id"]), "entity_type": body.entity_type})
    return _public(await _load(tx, p, created["id"]))


@router.patch("/org/entities/{entity_id}")
async def update_entity(entity_id: uuid.UUID, body: EntityPatch, p: Principal = Depends(require("org.manage")),
                        tx: Tx = Depends(tenant_tx, scope="function"), c: Container = Depends(container)) -> dict[str, Any]:
    fields = body.model_fields_set
    if not fields:
        raise Invalid("Nothing to change.")
    await tx.lock(STRUCTURE_LOCK)
    current = await _load(tx, p, entity_id, lock=True)
    if current["status"] != "active":
        raise Conflict("This entity is archived. Restore it before editing.", code="entity_archived")
    for required in ("name", "entity_type"):
        if required in fields and getattr(body, required) is None:
            raise Invalid(f"'{required}' cannot be empty.", details={"field": required})

    entity_type = body.entity_type or current["entity_type"]
    if entity_type != current["entity_type"] and current["has_postings"]:
        raise Conflict(
            "This entity already has ledger entries, so its legal form cannot simply be edited. "
            "Use conversion: it creates a successor entity and keeps the two sets of books apart.",
            code="entity_has_postings", details={"hint": f"POST /org/entities/{entity_id}/convert"})
    if "pan" in fields:
        require_step_up(c, p, "Confirm with your authenticator app to change a PAN.")

    cipher = None
    stored_pan: str | None = None
    touches_pair = bool({"gstin", "pan", "entity_type"} & fields)
    if touches_pair and current["pan_last4"] and "pan" not in fields:
        cipher = await c.keyring.cipher(tx)
        stored_pan = cipher.decrypt(PAN_FIELD, await tx.fetch_val(
            "SELECT pan_enc FROM entities WHERE org_id = app.current_org() AND id = %(i)s", {"i": entity_id}))
    effective_gstin = body.gstin if "gstin" in fields else current["gstin"]
    gstin, pan, cin = _normalise(entity_type, gstin=effective_gstin, pan=body.pan if "pan" in fields else None,
                                 cin=body.cin if "cin" in fields else None, known_pan=stored_pan)
    if stored_pan and entity_type != current["entity_type"]:
        validators.validate_pan(stored_pan, entity_type=entity_type)
    if gstin and gstin != current["gstin"]:
        await _assert_gstin_free(tx, gstin, except_id=entity_id)
    if "parent_entity_id" in fields and body.parent_entity_id is not None:
        await _assert_parent(tx, entity_id, body.parent_entity_id)
    if "books_start_date" in fields and body.books_start_date is not None:
        earlier = await tx.fetch_val(
            "SELECT count(*) FROM journal_entries WHERE org_id = app.current_org() AND entity_id = %(i)s "
            "AND entry_date < %(d)s", {"i": entity_id, "d": body.books_start_date})
        if earlier:
            raise Conflict(f"{earlier} ledger entries are dated before that day. The books cannot start after them.",
                           code="entries_before_books_start", details={"entries": earlier})

    sets: list[str] = []
    params: dict[str, Any] = {"i": entity_id}
    plain = {"name": body.name, "legal_name": body.legal_name, "entity_type": body.entity_type,
             "state_code": _upper(body.state_code), "incorporated_on": body.incorporated_on,
             "parent_entity_id": body.parent_entity_id, "books_start_date": body.books_start_date}
    for column, value in plain.items():
        if column in fields:
            sets.append(f"{column} = %({column})s")
            params[column] = value
    if "gstin" in fields:
        sets.append("gstin = %(gstin)s")
        params["gstin"] = gstin
        if gstin and "state_code" not in fields and current["state_code"] is None:
            sets.append("state_code = %(derived_state)s")
            params["derived_state"] = validators.gstin_state(gstin)
    if "cin" in fields:
        sets.append("cin = %(cin)s")
        params["cin"] = cin
    if "pan" in fields:
        cipher = cipher or await c.keyring.cipher(tx)
        sets.append("pan_enc = %(pan_enc)s, pan_last4 = %(last4)s")
        params["pan_enc"] = cipher.encrypt(PAN_FIELD, pan) if pan else None
        params["last4"] = pan[-4:] if pan else None
    await tx.execute(
        f"UPDATE entities SET {', '.join(sets)} WHERE org_id = app.current_org() AND id = %(i)s",  # noqa: S608
        params)

    detail: dict[str, Any] = {"fields": sorted(fields)}
    if "pan" in fields:
        detail["pan_set"] = pan is not None
    await tx.audit("org.entity_updated", "entity", entity_id, detail)
    await tx.emit("org.entity_updated", {"entity_id": str(entity_id), "fields": sorted(fields)})
    return _public(await _load(tx, p, entity_id))


@router.post("/org/entities/{entity_id}/pan/reveal")
async def reveal_pan(entity_id: uuid.UUID, response: Response,
                     p: Principal = Depends(require("org.manage", step_up=True)),
                     tx: Tx = Depends(tenant_tx, scope="function"), c: Container = Depends(container)) -> dict[str, Any]:
    """Decrypt and return the PAN. Needs a fresh authenticator code; every reveal is audited."""
    await _load(tx, p, entity_id)
    blob = await tx.fetch_val("SELECT pan_enc FROM entities WHERE org_id = app.current_org() AND id = %(i)s",
                              {"i": entity_id})
    if blob is None:
        raise NotFound("No PAN is on file for this entity.", code="pan_not_set")
    pan = (await c.keyring.cipher(tx)).decrypt(PAN_FIELD, blob)
    await tx.audit("org.entity_pan_revealed", "entity", entity_id, {})
    response.headers["Cache-Control"] = "no-store"
    return {"entity_id": entity_id, "pan": pan}


@router.post("/org/entities/{entity_id}/make-default")
async def make_default(entity_id: uuid.UUID, p: Principal = Depends(require("org.manage", step_up=True)),
                       tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """New entries that do not name an entity are booked to the default one."""
    require_unscoped(p, "Changing the default entity")
    await tx.lock(STRUCTURE_LOCK)
    entity = await _load(tx, p, entity_id, lock=True)
    if entity["status"] != "active":
        raise Conflict("An archived entity cannot be the default.", code="entity_archived")
    if not entity["is_default"]:
        await _switch_default(tx, entity_id)
        await tx.audit("org.entity_default_changed", "entity", entity_id, {"name": entity["name"]})
        await tx.emit("org.entity_default_changed", {"entity_id": str(entity_id)})
    return _public(await _load(tx, p, entity_id))


async def _switch_default(tx: Tx, entity_id: uuid.UUID) -> None:
    await tx.execute("UPDATE entities SET is_default = false WHERE org_id = app.current_org() AND is_default "
                     "AND id <> %(i)s", {"i": entity_id})
    await tx.execute("UPDATE entities SET is_default = true WHERE org_id = app.current_org() AND id = %(i)s",
                     {"i": entity_id})


@router.post("/org/entities/{entity_id}/convert", status_code=201)
async def convert_entity(entity_id: uuid.UUID, body: ConvertIn,
                         p: Principal = Depends(require("org.manage", step_up=True)),
                         tx: Tx = Depends(tenant_tx, scope="function"), c: Container = Depends(container)) -> dict[str, Any]:
    """Change of legal form. Creates the successor entity; the predecessor keeps its own books
    up to the day before ``books_start_date`` and is never rewritten."""
    require_unscoped(p, "Converting an entity")
    await tx.lock(STRUCTURE_LOCK)
    source = await _load(tx, p, entity_id, lock=True)
    if source["status"] != "active":
        raise Conflict("An archived entity cannot be converted.", code="entity_archived")
    if source["successor_entity_id"] is not None:
        raise Conflict("This entity has already been converted.", code="already_converted",
                       details={"successor_entity_id": str(source["successor_entity_id"])})
    if body.entity_type == source["entity_type"]:
        raise Invalid("A conversion changes the legal form. Pick a different entity type.",
                      details={"field": "entity_type"})
    if source["books_start_date"] is not None and body.books_start_date <= source["books_start_date"]:
        raise Invalid("The successor's books must start after the predecessor's.",
                      details={"field": "books_start_date"})
    later = await tx.fetch_val(
        "SELECT count(*) FROM journal_entries WHERE org_id = app.current_org() AND entity_id = %(i)s "
        "AND entry_date >= %(d)s", {"i": entity_id, "d": body.books_start_date})
    if later:
        raise Conflict(
            f"{later} ledger entries in “{source['name']}” are dated on or after {body.books_start_date.isoformat()}. "
            "Reverse them or choose a later start date, so each set of books covers its own period only.",
            code="entries_after_books_start", details={"entries": later})

    gstin, pan, cin = _normalise(body.entity_type, gstin=body.gstin, pan=body.pan, cin=body.cin)
    if gstin:
        await _assert_gstin_free(tx, gstin)
    pan_enc = (await c.keyring.cipher(tx)).encrypt(PAN_FIELD, pan) if pan else None
    successor = await tx.fetch_one(
        "INSERT INTO entities (org_id, name, legal_name, entity_type, state_code, gstin, pan_enc, pan_last4, cin, "
        " incorporated_on, parent_entity_id, converted_from_entity_id, books_start_date) "
        "VALUES (app.current_org(), %(name)s, %(legal)s, %(type)s, %(state)s, %(gstin)s, %(pan_enc)s, %(last4)s, "
        " %(cin)s, %(inc)s, %(parent)s, %(src)s, %(books)s) RETURNING id",
        {"name": body.name, "legal": body.legal_name or body.name, "type": body.entity_type,
         "state": (_upper(body.state_code) or (validators.gstin_state(gstin) if gstin else None)
                   or source["state_code"]),
         "gstin": gstin, "pan_enc": pan_enc, "last4": pan[-4:] if pan else None, "cin": cin,
         "inc": body.incorporated_on, "parent": source["parent_entity_id"], "src": entity_id,
         "books": body.books_start_date})
    assert successor is not None
    new_id: uuid.UUID = successor["id"]

    moved = 0
    if body.move_org_structure:
        # Departments and cost centres carry on under the new legal form; their history stays
        # attributable because every ledger line also records the entity it was booked in.
        moved = await tx.execute("UPDATE org_nodes SET entity_id = %(n)s WHERE org_id = app.current_org() "
                                 "AND entity_id = %(o)s", {"n": new_id, "o": entity_id})
    if body.make_default:
        await _switch_default(tx, new_id)
    # People restricted to the predecessor keep working: the same business, under its new form.
    rescoped = await tx.execute(
        "UPDATE memberships SET entity_scope = array_append(entity_scope, %(n)s) WHERE org_id = app.current_org() "
        "AND entity_scope IS NOT NULL AND %(o)s = ANY (entity_scope) AND NOT (%(n)s = ANY (entity_scope))",
        {"n": new_id, "o": entity_id})
    # Approval policies are NOT rewritten here (that takes its own permission and step-up); the ones
    # that still name only the predecessor are pointed out so nobody is surprised by a routing change.
    policies = await tx.fetch_all(
        "SELECT id, name FROM approval_policies WHERE org_id = app.current_org() AND active "
        "AND conditions->'entity_ids' ? %(o)s AND NOT (conditions->'entity_ids' ? %(n)s) ORDER BY priority, name",
        {"o": str(entity_id), "n": str(new_id)})
    if policies:
        await notify(tx, kind="org.policies_need_review", severity="warning", audience_permission="org.policies.manage",
                     title="Approval policies still point at the old entity", link="/settings/approvals",
                     body=(f"“{source['name']}” was converted to “{body.name}”. {len(policies)} approval "
                           "policy(ies) apply only to the old entity; add the new one so routing stays as intended."))

    await tx.audit("org.entity_converted", "entity", entity_id,
                   {"successor_entity_id": str(new_id), "from_type": source["entity_type"],
                    "to_type": body.entity_type, "books_start_date": body.books_start_date.isoformat(),
                    "org_nodes_moved": moved, "made_default": body.make_default, "members_rescoped": rescoped,
                    "policies_to_review": [str(pol["id"]) for pol in policies]})
    await tx.emit("org.entity_converted",
                  {"predecessor_entity_id": str(entity_id), "successor_entity_id": str(new_id),
                   "books_start_date": body.books_start_date.isoformat()})
    return {"predecessor": _public(await _load(tx, p, entity_id)),
            "successor": _public(await _load(tx, p, new_id)), "org_nodes_moved": moved,
            "members_rescoped": rescoped, "policies_to_review": policies}


@router.post("/org/entities/{entity_id}/archive")
async def archive_entity(entity_id: uuid.UUID, p: Principal = Depends(require("org.manage", step_up=True)),
                         tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    require_unscoped(p, "Archiving an entity")
    await tx.lock(STRUCTURE_LOCK)
    entity = await _load(tx, p, entity_id, lock=True)
    if entity["status"] == "archived":
        return _public(entity)
    if entity["is_default"]:
        raise Conflict("The default entity cannot be archived. Make another entity the default first.",
                       code="default_entity")
    blockers = await tx.fetch_one(
        "SELECT "
        " (SELECT count(*) FROM journal_entries j JOIN fiscal_periods fp ON fp.org_id = j.org_id AND fp.id = j.period_id "
        "   WHERE j.org_id = app.current_org() AND j.entity_id = %(i)s AND fp.status <> 'locked') AS open_postings, "
        " (SELECT count(*) FROM approval_requests r WHERE r.org_id = app.current_org() AND r.entity_id = %(i)s "
        "    AND r.status = 'pending') AS pending_approvals, "
        " (SELECT count(*) FROM org_nodes n WHERE n.org_id = app.current_org() AND n.entity_id = %(i)s "
        "    AND n.status <> 'archived') AS live_nodes, "
        " (SELECT count(*) FROM entities s WHERE s.org_id = app.current_org() AND s.parent_entity_id = %(i)s "
        "    AND s.status = 'active') AS subsidiaries", {"i": entity_id})
    assert blockers is not None
    if blockers["open_postings"]:
        raise Conflict(
            f"This entity has {blockers['open_postings']} ledger entries in periods that are not locked yet. "
            "Close and lock those periods first.", code="entity_has_open_postings",
            details={"entries": blockers["open_postings"]})
    if blockers["pending_approvals"]:
        raise Conflict("Requests for this entity are still awaiting approval.", code="entity_has_pending_approvals",
                       details={"requests": blockers["pending_approvals"]})
    if blockers["live_nodes"]:
        raise Conflict("Archive or move this entity's departments and cost centres first.",
                       code="entity_has_org_nodes", details={"nodes": blockers["live_nodes"]})
    if blockers["subsidiaries"]:
        raise Conflict("This entity is the parent of other live entities.", code="entity_has_subsidiaries",
                       details={"entities": blockers["subsidiaries"]})
    await tx.execute("UPDATE entities SET status = 'archived' WHERE org_id = app.current_org() AND id = %(i)s",
                     {"i": entity_id})
    await tx.audit("org.entity_archived", "entity", entity_id, {"name": entity["name"]})
    await tx.emit("org.entity_archived", {"entity_id": str(entity_id)})
    return _public(await _load(tx, p, entity_id))


@router.post("/org/entities/{entity_id}/restore")
async def restore_entity(entity_id: uuid.UUID, p: Principal = Depends(require("org.manage")),
                         tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    require_unscoped(p, "Restoring an entity")
    await tx.lock(STRUCTURE_LOCK)
    entity = await _load(tx, p, entity_id, lock=True)
    if entity["status"] == "active":
        return _public(entity)
    if entity["gstin"]:
        await _assert_gstin_free(tx, entity["gstin"], except_id=entity_id)
    if entity["converted_from_entity_id"] is not None and await tx.fetch_val(
            "SELECT 1 FROM entities WHERE org_id = app.current_org() AND converted_from_entity_id = %(s)s "
            "AND status = 'active' AND id <> %(i)s", {"s": entity["converted_from_entity_id"], "i": entity_id}):
        raise Conflict("The entity this one was converted from already has another live successor.",
                       code="already_converted")
    await tx.execute("UPDATE entities SET status = 'active' WHERE org_id = app.current_org() AND id = %(i)s",
                     {"i": entity_id})
    await tx.audit("org.entity_restored", "entity", entity_id, {"name": entity["name"]})
    await tx.emit("org.entity_restored", {"entity_id": str(entity_id)})
    return _public(await _load(tx, p, entity_id))
