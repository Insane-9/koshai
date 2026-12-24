"""Shared pieces of the copilot: the regulatory boundary, scope resolution, small helpers."""

from __future__ import annotations

import json
import uuid
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from koshai.core.db import J, Tx
from koshai.core.deps import Principal
from koshai.core.errors import Forbidden, NotFound
from koshai.core.money import format_inr

IST = ZoneInfo("Asia/Kolkata")

DISCLAIMER = (
    "Decision support, not a substitute for a practising Chartered Accountant. KoshAI does not audit, "
    "certify, issue UDINs or file returns; confirm before you act."
)
# Kept verbatim for clients that already show it.
ADVISORY_NOTICE = (
    "Advisory & decision support only. KoshAI does not issue statutory audit reports, tax audit "
    "certifications, or UDINs (reserved exclusively for practising Chartered Accountants under the "
    "Chartered Accountants Act, 1949)."
)

BADGES = ("verified_corpus", "unverified_or_stale", "general_principle", "no_grounding")


def today_ist() -> date:
    return datetime.now(IST).date()


def fiscal_label(fy_start: date) -> str:
    return f"FY {fy_start.year}-{(fy_start.year + 1) % 100:02d}"


def india_fy_start(on: date) -> date:
    """Start of the Indian financial/tax year (1 April) containing ``on``."""
    return date(on.year - (1 if on.month < 4 else 0), 4, 1)


def india_fy_end(fy_start: date) -> date:
    return date(fy_start.year + 1, 3, 31)


def inr(minor: int) -> str:
    return format_inr(int(minor))


async def table_exists(tx: Tx, name: str) -> bool:
    """Other modules' tables are optional for the copilot (it must degrade gracefully)."""
    return bool(await tx.fetch_val(
        "SELECT to_regclass(%(n)s) IS NOT NULL AND has_table_privilege(to_regclass(%(n)s), 'SELECT')",
        {"n": f"public.{name}"}))


async def resolve_entity(tx: Tx, p: Principal, requested: uuid.UUID | None) -> uuid.UUID | None:
    """Which entity's books this caller may be told about. ``None`` = the whole workspace.

    A member whose access is limited to some entities never receives workspace-wide figures:
    they get the entity they asked for, or their first one.
    """
    if requested is not None:
        if not p.can_see_entity(requested):
            raise Forbidden("You do not have access to that entity.")
        exists = await tx.fetch_val("SELECT 1 FROM entities WHERE org_id = app.current_org() AND id = %(i)s",
                                    {"i": requested})
        if not exists:
            raise NotFound("Entity not found.")
        return requested
    if p.entity_scope is None:
        return None
    if not p.entity_scope:
        raise Forbidden("You do not have access to any entity's books.")
    return sorted(p.entity_scope, key=str)[0]


async def entity_profile(tx: Tx, entity_id: uuid.UUID | None) -> dict[str, Any]:
    """Legal form and State of the entity in scope (the default entity for the whole workspace)."""
    row = await tx.fetch_one(
        "SELECT id, name, legal_name, entity_type, state_code, gstin, incorporated_on, books_start_date, "
        "       converted_from_entity_id FROM entities WHERE org_id = app.current_org() AND status = 'active' "
        "AND (%(e)s::uuid IS NULL OR id = %(e)s) ORDER BY (id = %(e)s::uuid) DESC NULLS LAST, is_default DESC, created_at "
        "LIMIT 1", {"e": entity_id})
    if row is None:
        return {"id": None, "name": None, "legal_name": None, "entity_type": None, "state_code": None, "gstin": None,
                "incorporated_on": None, "books_start_date": None, "converted_from_entity_id": None}
    return row


def JS(value: Any) -> Any:
    """``J`` for payloads holding UUIDs / dates (stored as their ISO strings)."""
    return J(json.loads(json.dumps(value, default=str)))


def clamp(limit: int, offset: int, *, cap: int = 200) -> dict[str, int]:
    return {"limit": max(1, min(limit, cap)), "offset": max(0, offset)}
