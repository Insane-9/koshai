"""Shared building blocks for the accounting module.

Everything here is deterministic integer arithmetic. Percentages are basis points
(``*_bps``, 12.34% = 1234), ratios are returned as a two-decimal string plus the same
value × 100 as an integer, and a zero denominator yields ``None`` — never 0, never
infinity. No float touches a figure.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from koshai.core.db import Tx
from koshai.core.deps import Principal
from koshai.core.errors import Forbidden, Invalid, NotFound
from koshai.core.money import round_half_up
from koshai.modules.ledger import reports as ledger_reports

IST = ZoneInfo("Asia/Kolkata")
DEBIT_NORMAL = ledger_reports.DEBIT_NORMAL

# P&L sections exactly as the statutory P&L groups them (single source: ledger.reports).
PNL_SECTIONS: list[tuple[str, str, tuple[str, ...]]] = list(ledger_reports._PNL_SECTIONS)
SECTION_LABELS: dict[str, str] = {key: label for key, label, _ in PNL_SECTIONS}
_SUBTYPE_TO_SECTION: dict[str, str] = {sub: key for key, _, subs in PNL_SECTIONS for sub in subs}
INCOME_SECTIONS = ("revenue", "other_income")
EXPENSE_SECTIONS = ("cogs", "payroll", "opex", "depreciation", "interest", "other_expense")


# --- dates -----------------------------------------------------------------------------


def today_ist() -> date:
    """The business date. KoshAI books in Indian Standard Time, like the ledger kernel."""
    return datetime.now(IST).date()


def month_start(d: date) -> date:
    return d.replace(day=1)


def add_months(d: date, n: int) -> date:
    """First day of the month ``n`` months after (or before) the month containing ``d``."""
    index = d.year * 12 + (d.month - 1) + n
    return date(index // 12, index % 12 + 1, 1)


def month_end(d: date) -> date:
    return add_months(d, 1) - timedelta(days=1)


def month_range(first: date, last: date) -> list[date]:
    """Month starts from the month of ``first`` to the month of ``last``, inclusive."""
    out: list[date] = []
    cursor, stop = month_start(first), month_start(last)
    while cursor <= stop:
        out.append(cursor)
        cursor = add_months(cursor, 1)
    return out


def require_month(d: date, field: str = "month") -> date:
    if d.day != 1:
        raise Invalid(f"{field} must be the first day of a month (YYYY-MM-01).", code="invalid_month")
    return d


# --- signs, sections, ratios -----------------------------------------------------------


def natural(account_type: str, debit: int, credit: int) -> int:
    """Balance in the account's natural direction (assets/expenses debit-positive)."""
    return debit - credit if account_type in DEBIT_NORMAL else credit - debit


def section_of(account: dict[str, Any]) -> str:
    """P&L section key of an income/expense account (same fallback as the P&L statement)."""
    fallback = "revenue" if account["type"] == "income" else "opex"
    return _SUBTYPE_TO_SECTION.get(account["subtype"], fallback)


def bps(numerator: int, denominator: int) -> int | None:
    """numerator / |denominator| in basis points, half-up. ``None`` when the denominator is zero."""
    if denominator == 0:
        return None
    return round_half_up(Decimal(numerator) * 10_000 / abs(denominator))


def x100(numerator: int, denominator: int, factor: int = 1) -> int | None:
    """(numerator × factor / denominator) × 100 as an integer, half-up. ``None`` for a zero denominator."""
    if denominator == 0:
        return None
    return round_half_up(Decimal(numerator) * factor * 100 / denominator)


def fmt_x100(value: int | None) -> str | None:
    if value is None:
        return None
    sign = "-" if value < 0 else ""
    whole, frac = divmod(abs(value), 100)
    return f"{sign}{whole}.{frac:02d}"


def ratio(key: str, label: str, unit: str, numerator: int, denominator: int, formula: str, *,
          factor: int = 1, components: dict[str, Any] | None = None, reason: str | None = None,
          undefined: bool = False) -> dict[str, Any]:
    """One explainable ratio. ``unit``: 'x' (multiple) | 'percent' | 'days' | 'months'."""
    value = None if undefined or denominator < 0 else x100(numerator, denominator, factor)  # two negatives would read as healthy
    if value is None and reason is None:
        reason = "denominator_is_negative" if denominator < 0 else "denominator_is_zero"
    return {"key": key, "label": label, "unit": unit, "value": fmt_x100(value), "value_x100": value,
            "numerator_minor": numerator, "denominator_minor": denominator, "formula": formula,
            "components": components or {}, "reason": None if value is not None else reason}


# --- reference data --------------------------------------------------------------------


async def load_accounts(tx: Tx) -> dict[uuid.UUID, dict[str, Any]]:
    rows = await tx.fetch_all(
        "SELECT id, code, name, type, subtype, is_cash, is_active, is_postable, system_key, cash_flow_category, currency "
        "FROM accounts WHERE org_id = app.current_org()")
    return {r["id"]: r for r in rows}


def account_ref(account: dict[str, Any], amount_minor: int) -> dict[str, Any]:
    return {"account_id": account["id"], "code": account["code"], "name": account["name"], "amount_minor": amount_minor}


async def fiscal_year_containing(tx: Tx, on: date) -> dict[str, Any]:
    row = await tx.fetch_one(
        "SELECT id, label, start_date, end_date, status, closing_entry_id, closed_at FROM fiscal_years "
        "WHERE org_id = app.current_org() AND %(d)s BETWEEN start_date AND end_date", {"d": on})
    if row is None:
        raise NotFound(f"No fiscal year covers {on.isoformat()}. Create it first.", code="no_fiscal_year")
    return row


async def fiscal_year_by_id(tx: Tx, fy_id: uuid.UUID) -> dict[str, Any]:
    row = await tx.fetch_one(
        "SELECT id, label, start_date, end_date, status, closing_entry_id, closed_at FROM fiscal_years "
        "WHERE org_id = app.current_org() AND id = %(i)s", {"i": fy_id})
    if row is None:
        raise NotFound("Fiscal year not found.")
    return row


# --- entity scope (ABAC) ---------------------------------------------------------------


def entity_filter(p: Principal, entity_id: uuid.UUID | None) -> list[uuid.UUID] | None:
    """The entity ids a report may read: ``None`` = every entity.

    A member whose access is limited to some entities never sees the others — asking for one
    outside the scope is refused, and asking for "all" silently means "all of mine".
    """
    if entity_id is not None:
        if not p.can_see_entity(entity_id):
            raise Forbidden("That entity is outside your access.", code="entity_out_of_scope")
        return [entity_id]
    return None if p.entity_scope is None else list(p.entity_scope)


def require_all_entities(p: Principal, what: str) -> None:
    if p.entity_scope is not None:
        raise Forbidden(f"{what} covers every entity; your access is limited to some of them.",
                        code="entity_out_of_scope")


async def require_entity(tx: Tx, p: Principal, entity_id: uuid.UUID | None) -> dict[str, Any]:
    """An active entity the caller may act on (the default entity when omitted)."""
    row = await tx.fetch_one(
        "SELECT id, name, status, books_start_date, is_default FROM entities WHERE org_id = app.current_org() "
        "AND (%(e)s::uuid IS NULL OR id = %(e)s) AND status = 'active' ORDER BY is_default DESC, created_at LIMIT 1",
        {"e": entity_id})
    if row is None:
        raise NotFound("Entity not found.") if entity_id else Invalid("This workspace has no active legal entity.")
    if not p.can_see_entity(row["id"]):
        raise Forbidden("That entity is outside your access.", code="entity_out_of_scope")
    return row
