"""Small helpers shared by the org routers: field types, authority checks, mode tracking."""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from typing import Annotated, Any

from pydantic import StringConstraints

from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.deps import Principal
from koshai.core.errors import Forbidden, StepUpRequired
from koshai.core.permissions import PERMISSIONS, has_permission

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
Note = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]
StateCode = Annotated[str, StringConstraints(strip_whitespace=True, to_upper=True, pattern=r"^[A-Za-z]{2}$")]

# Serialises every membership / role mutation of one workspace, so checks such as "is this the
# last owner?" are made against a state nobody else is changing underneath us.
MEMBERS_LOCK = "org.members"
STRUCTURE_LOCK = "org.structure"

# Permissions that let a person take part in dual control (see app.controlling_member_count()).
APPROVAL_PERMISSIONS = frozenset({"*", "approvals.decide", "approvals.*"})
# Permissions that administer the workspace itself; granting them is treated as sensitive.
ADMIN_PERMISSIONS = frozenset({"*", "org.*", "trust.*", "org.members.manage", "org.roles.manage",
                               "org.policies.manage", "trust.manage"})


def missing_permissions(granted: Iterable[str], needed: Iterable[str]) -> list[str]:
    """Which of ``needed`` are NOT covered by ``granted`` (wildcards honoured on the granted side)."""
    held = frozenset(granted)
    return sorted(perm for perm in set(needed) if not has_permission(held, perm))


def effective_permissions(p: Principal) -> list[str]:
    """The catalogue permissions this principal actually holds (wildcards expanded)."""
    return [perm for perm in PERMISSIONS if p.can(perm)]


def grants_approval(permissions: Iterable[str]) -> bool:
    return bool(APPROVAL_PERMISSIONS.intersection(permissions))


def is_privileged(permissions: Iterable[str]) -> bool:
    return bool(ADMIN_PERMISSIONS.intersection(permissions))


def require_human(p: Principal, what: str = "This action") -> None:
    """Membership and role administration is never available to machine credentials."""
    if p.api_key_id is not None or p.session_id is None:
        raise Forbidden(f"{what} needs an interactive, signed-in session.", code="interactive_session_required")


def require_unscoped(p: Principal, what: str = "This action") -> None:
    """Workspace-wide changes are not available to members restricted to particular entities."""
    if p.entity_scope is not None:
        raise Forbidden(f"{what} is not available to members restricted to specific entities.",
                        code="entity_scope_restricted")


def require_step_up(c: Container, p: Principal, message: str) -> None:
    """Conditional step-up, for routes where only some inputs are sensitive."""
    if not p.has_fresh_step_up(c.settings.step_up_minutes):
        raise StepUpRequired(message)


def clean_header(value: str) -> str:
    """Make free text safe for an email subject line (no CR/LF, bounded length)."""
    return " ".join(value.split())[:150]


def like_pattern(term: str) -> str:
    """Escape LIKE wildcards in user input and wrap it for a substring match."""
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def split_total(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """Pop the ``count(*) OVER ()`` column that list queries carry."""
    total = int(rows[0]["total"]) if rows else 0
    for row in rows:
        row.pop("total", None)
    return rows, total


async def controlling_count(tx: Tx) -> int:
    return int(await tx.fetch_val("SELECT app.controlling_member_count()") or 0)


def mode_of(controlling: int) -> str:
    return "solo" if controlling <= 1 else "team"


async def record_mode_change(tx: Tx, before: int, *, cause: str) -> str | None:
    """Call after a membership or role change. If the workspace crossed between solo and team,
    say so in the audit trail, tell the people who run it, and emit ``org.mode_changed``."""
    after = await controlling_count(tx)
    old, new = mode_of(before), mode_of(after)
    if old == new:
        return None
    await tx.audit("org.mode_changed", "organization", tx.ctx.org_id,
                   {"from": old, "to": new, "controlling_members": after, "cause": cause})
    await tx.emit("org.mode_changed", {"from": old, "to": new, "controlling_members": after, "cause": cause})
    if new == "team":
        title = "Dual control is now on"
        body = ("A second approver joined, so nothing posts on one person's say-so any more: every item "
                "needs a different person to approve it.")
    else:
        title = "Back to solo mode"
        body = ("Only one person can approve now, so their own submissions are self-approved and marked "
                "as such in the audit trail.")
    await notify(tx, kind="org.mode_changed", title=title, body=body, link="/settings/team",
                 audience_permission="org.manage", severity="info" if new == "team" else "warning")
    return new


async def notify(tx: Tx, *, kind: str, title: str, body: str | None = None, link: str | None = None,
                 user_id: uuid.UUID | None = None, audience_permission: str | None = None,
                 severity: str = "info") -> None:
    await tx.execute(
        "INSERT INTO notifications (org_id, user_id, audience_permission, kind, severity, title, body, link) "
        "VALUES (app.current_org(), %(u)s, %(a)s, %(k)s, %(s)s, %(t)s, %(b)s, %(l)s)",
        {"u": user_id, "a": audience_permission, "k": kind, "s": severity, "t": title[:200], "b": body, "l": link},
    )
