"""Helpers shared by the accounting tests."""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from typing import Any

from tests.helpers import Actor, World

TODAY = date.today()


def month_start(d: date, offset: int = 0) -> date:
    index = d.year * 12 + (d.month - 1) + offset
    return date(index // 12, index % 12 + 1, 1)


def month_end(d: date, offset: int = 0) -> date:
    return month_start(d, offset + 1) - timedelta(days=1)


async def accounts(actor: Actor) -> dict[str, str]:
    """system_key -> account id."""
    items = (await actor.ok("get", "/ledger/accounts"))["items"]
    return {a["system_key"]: a["id"] for a in items if a["system_key"]}


def default_entity(world: World, actor: Actor) -> uuid.UUID:
    return world.sql("SELECT id FROM entities WHERE org_id = %s AND is_default", (actor.org_id,))[0][0]


def add_entity(world: World, actor: Actor, name: str) -> uuid.UUID:
    return world.sql("INSERT INTO entities (org_id, name, legal_name, entity_type) VALUES (%s, %s, %s, 'pvt_ltd') "
                     "RETURNING id", (actor.org_id, name, name))[0][0]


def add_node(world: World, actor: Actor, code: str, *, kind: str = "cost_center", parent: uuid.UUID | None = None,
             entity: uuid.UUID | None = None, status: str = "active") -> uuid.UUID:
    """An org node (the org module owns the API for these; tests insert directly)."""
    return world.sql(
        "INSERT INTO org_nodes (org_id, entity_id, parent_id, kind, code, name, status) VALUES (%s, %s, %s, %s, %s, %s, %s) "
        "RETURNING id", (actor.org_id, entity or default_entity(world, actor), parent, kind, code, f"{code} unit", status))[0][0]


async def with_history(actor: Actor) -> dict[str, Any]:
    """Open the previous fiscal year too, so tests can back-date by months whatever today's date is."""
    await actor.ok("post", "/ledger/fiscal-years", {"any_date": (TODAY - timedelta(days=366)).isoformat()}, status=201)
    years = (await actor.ok("get", "/ledger/periods"))["items"]
    return {"current": next(y for y in years if y["start_date"] <= TODAY.isoformat() <= y["end_date"]),
            "previous": min(years, key=lambda y: y["start_date"])}


async def approve(approver: Actor, request_id: str, *, expect: int = 200) -> Any:
    detail = await approver.ok("get", f"/approvals/{request_id}")
    response = await approver.post(f"/approvals/{request_id}/decide", {"decision": "approve", "version": detail["version"]})
    assert response.status_code == expect, response.text
    return response.json()


def stale_mfa(world: World, actor: Actor) -> None:
    world.sql("UPDATE sessions SET step_up_at = NULL, mfa_verified_at = now() - interval '1 hour' WHERE user_id = %s",
              (actor.user_id,))


async def balance(actor: Actor, key: str, as_of: date | None = None, entity_id: Any = None) -> int:
    """Debit-minus-credit balance of an account (by system_key or code) from the trial balance."""
    path = f"/reports/trial-balance?as_of={(as_of or TODAY + timedelta(days=400)).isoformat()}"
    if entity_id:
        path += f"&entity_id={entity_id}"
    tb = await actor.ok("get", path)
    ids = await accounts(actor)
    for row in tb["rows"]:
        if row["account_id"] == ids.get(key) or row["code"] == key:
            return row["debit_minor"] - row["credit_minor"]
    return 0


def audit_actions(world: World, actor: Actor, prefix: str = "accounting.") -> list[str]:
    return [r[0] for r in world.sql("SELECT action FROM audit_log WHERE org_id = %s AND action LIKE %s ORDER BY seq",
                                    (actor.org_id, prefix + "%"))]
