"""In-app notifications.

A notification is addressed either to one person (``user_id``) or to everyone who holds a
permission (``audience_permission``) — "whoever can approve", "whoever manages the chart of
accounts". Broadcast rows are shared, so their read state is kept per reader in
``notification_reads``; a person only sees broadcasts sent since they joined.

The notifications tables are invisible to the read-only auditor database role, so external
auditors simply have an empty inbox.
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends

from koshai.core.db import Tx
from koshai.core.deps import Principal, require, tenant_tx
from koshai.core.errors import NotFound
from koshai.modules.org.common import effective_permissions, split_total

router = APIRouter(tags=["notifications"])

# Rows this person may see. Parameters: me, perms (catalogue permissions they hold).
_VISIBLE = (
    "FROM notifications n "
    "LEFT JOIN notification_reads nr ON nr.org_id = n.org_id AND nr.notification_id = n.id AND nr.user_id = %(me)s "
    "WHERE n.org_id = app.current_org() AND ("
    "  n.user_id = %(me)s "
    "  OR (n.user_id IS NULL AND (n.audience_permission IS NULL OR n.audience_permission = ANY (%(perms)s)) "
    "      AND n.created_at >= coalesce((SELECT m.created_at FROM memberships m "
    "                                     WHERE m.org_id = n.org_id AND m.user_id = %(me)s), n.created_at))) "
)
_READ_AT = "coalesce(n.read_at, nr.read_at)"


def _params(p: Principal) -> dict[str, Any]:
    return {"me": p.user_id, "perms": effective_permissions(p)}


async def _unread(tx: Tx, p: Principal) -> int:
    return int(await tx.fetch_val(
        f"SELECT count(*) {_VISIBLE} AND {_READ_AT} IS NULL", _params(p)) or 0)


@router.get("/notifications")
async def list_notifications(unread_only: bool = False, limit: int = 50, offset: int = 0,
                             p: Principal = Depends(require()), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    if p.is_auditor:
        return {"items": [], "total": 0, "unread": 0}
    rows = await tx.fetch_all(
        f"SELECT n.id, n.kind, n.severity, n.title, n.body, n.link, n.created_at, {_READ_AT} AS read_at, "
        f"       (n.user_id IS NULL) AS broadcast, n.audience_permission, count(*) OVER () AS total {_VISIBLE} "
        f"AND (NOT %(unread)s OR {_READ_AT} IS NULL) ORDER BY n.created_at DESC, n.id LIMIT %(l)s OFFSET %(o)s",
        {**_params(p), "unread": unread_only, "l": max(1, min(limit, 200)), "o": max(0, offset)})
    items, total = split_total(rows)
    return {"items": items, "total": total, "unread": await _unread(tx, p)}


@router.get("/notifications/unread-count")
async def unread_count(p: Principal = Depends(require()), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, int]:
    return {"unread": 0 if p.is_auditor else await _unread(tx, p)}


@router.post("/notifications/read-all")
async def mark_all_read(p: Principal = Depends(require(allow_frozen=True)),
                        tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, int]:
    """Mark everything currently visible to me as read (my own rows, and my copy of broadcasts)."""
    direct = await tx.execute(
        "UPDATE notifications SET read_at = now() WHERE org_id = app.current_org() AND user_id = %(me)s "
        "AND read_at IS NULL", {"me": p.user_id})
    broadcast = await tx.execute(
        f"INSERT INTO notification_reads (org_id, notification_id, user_id) "
        f"SELECT n.org_id, n.id, %(me)s {_VISIBLE} AND n.user_id IS NULL AND nr.read_at IS NULL "
        "ON CONFLICT DO NOTHING", _params(p))
    return {"marked": direct + broadcast, "unread": 0}


@router.post("/notifications/{notification_id}/read")
async def mark_read(notification_id: uuid.UUID, p: Principal = Depends(require(allow_frozen=True)),
                    tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    row = await tx.fetch_one(
        f"SELECT n.id, n.user_id, {_READ_AT} AS read_at {_VISIBLE} AND n.id = %(i)s",
        {**_params(p), "i": notification_id})
    if row is None:
        raise NotFound("Notification not found.")
    if row["read_at"] is None:
        if row["user_id"] is not None:
            await tx.execute("UPDATE notifications SET read_at = now() WHERE org_id = app.current_org() "
                             "AND id = %(i)s AND user_id = %(me)s", {"i": notification_id, "me": p.user_id})
        else:
            await tx.execute(
                "INSERT INTO notification_reads (org_id, notification_id, user_id) "
                "VALUES (app.current_org(), %(i)s, %(me)s) ON CONFLICT DO NOTHING",
                {"i": notification_id, "me": p.user_id})
    return {"id": notification_id, "read": True, "unread": await _unread(tx, p)}
