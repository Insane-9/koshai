"""Small helpers shared by the audit routers and jobs."""

from __future__ import annotations

import csv
import io
import uuid
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated, Any
from zoneinfo import ZoneInfo

from pydantic import StringConstraints

from koshai.core.db import Tx

IST = ZoneInfo("Asia/Kolkata")

Note = Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=2000)]
OptionalNote = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]

# Cells that a spreadsheet would evaluate as a formula (CSV injection). They are prefixed with
# an apostrophe so Excel / Sheets show the text instead of running it.
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r", "\n")
BOM = "\ufeff"  # lets Excel open UTF-8 (₹, Indic narration) correctly

DEFAULT_MASS_EXPORT_ROWS = 10_000  # overridable per workspace: organizations.settings.mass_export_row_threshold


def today_ist() -> date:
    return datetime.now(IST).date()


def ist_day_start(day: date) -> datetime:
    """Midnight IST at the start of ``day``, as an aware UTC datetime."""
    return datetime.combine(day, time.min, tzinfo=IST).astimezone(UTC)


def ist_day_end(day: date) -> datetime:
    """The first instant after ``day`` in IST (exclusive upper bound)."""
    return ist_day_start(day + timedelta(days=1))


def safe_cell(value: Any) -> str:
    """Text for one CSV cell, neutralised against spreadsheet formula injection."""
    if value is None:
        return ""
    text = str(value)
    if text.startswith(_FORMULA_PREFIXES):
        return "'" + text
    return text


def render_csv(header: list[str], rows: list[list[Any]]) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n", quoting=csv.QUOTE_MINIMAL)
    writer.writerow(header)
    for row in rows:
        writer.writerow([safe_cell(cell) for cell in row])
    return (BOM + buffer.getvalue()).encode("utf-8")


def split_total(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """Pop the ``count(*) OVER ()`` column that list queries carry."""
    total = int(rows[0]["total"]) if rows else 0
    for row in rows:
        row.pop("total", None)
    return rows, total


def page(limit: int, offset: int, *, cap: int = 200) -> dict[str, int]:
    return {"l": max(1, min(limit, cap)), "o": max(0, offset)}


async def table_exists(tx: Tx, table: str) -> bool:
    """Other modules ship their own tables and may not be installed: probe, never assume."""
    return bool(await tx.fetch_val("SELECT to_regclass(%(n)s) IS NOT NULL", {"n": f"public.{table}"}))


async def has_columns(tx: Tx, table: str, columns: tuple[str, ...]) -> bool:
    """True when ``table`` exists, is readable by the current role and has every column."""
    found = await tx.fetch_all(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = %(t)s AND column_name = ANY (%(c)s)",
        {"t": table, "c": list(columns)})
    return {r["column_name"] for r in found} == set(columns)


async def owners(tx: Tx) -> list[dict[str, Any]]:
    return await tx.fetch_all(
        "SELECT m.user_id, u.email, u.full_name FROM memberships m "
        "JOIN roles r ON r.org_id = m.org_id AND r.id = m.role_id JOIN users u ON u.id = m.user_id "
        "WHERE m.org_id = app.current_org() AND m.status = 'active' AND r.key = 'owner' "
        "AND (m.expires_at IS NULL OR m.expires_at > now()) ORDER BY m.created_at")


async def notify(tx: Tx, *, kind: str, title: str, body: str | None = None, link: str | None = None,
                 user_id: uuid.UUID | None = None, audience_permission: str | None = None,
                 severity: str = "info") -> None:
    await tx.execute(
        "INSERT INTO notifications (org_id, user_id, audience_permission, kind, severity, title, body, link) "
        "VALUES (app.current_org(), %(u)s, %(a)s, %(k)s, %(s)s, %(t)s, %(b)s, %(l)s)",
        {"u": user_id, "a": None if user_id else audience_permission, "k": kind, "s": severity,
         "t": title[:200], "b": (body or "")[:2000] or None, "l": link})


async def notify_owners(tx: Tx, *, kind: str, title: str, body: str | None = None, link: str | None = None,
                        severity: str = "info") -> list[dict[str, Any]]:
    """One addressed notification per owner. Returns the owners so callers can also email them."""
    people = await owners(tx)
    for person in people:
        await notify(tx, kind=kind, title=title, body=body, link=link, user_id=person["user_id"], severity=severity)
    return people


async def mass_export_threshold(tx: Tx) -> int:
    value = await tx.fetch_val(
        "SELECT settings->>'mass_export_row_threshold' FROM organizations WHERE id = app.current_org()")
    try:
        parsed = int(value) if value is not None else 0
    except (TypeError, ValueError):
        parsed = 0
    return parsed if parsed > 0 else DEFAULT_MASS_EXPORT_ROWS
