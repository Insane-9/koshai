"""Budgets: the grid (account × month × optional cost centre), copy-forward and budget vs actual.

Budgets exist for income and expense accounts only. A cell without a cost centre is an
organisation-level budget for that account.

Sign convention: budgets and actuals are both in the account's natural direction (income
credit-positive, expense debit-positive). ``variance = actual − budget``. More income than
budget is favourable; more expense than budget is unfavourable.
"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated, Any

from pydantic import BaseModel, Field, StringConstraints

from koshai.core.db import Tx
from koshai.core.deps import Principal
from koshai.core.errors import Invalid
from koshai.core.money import MAX_MINOR, percent_of
from koshai.modules.accounting import common
from koshai.modules.accounting.common import add_months, bps, month_end, month_range, natural, section_of
from koshai.modules.ledger import reports as ledger_reports
from koshai.modules.ledger import service as ledger

_CONFLICT_TARGET = "(org_id, account_id, (coalesce(cost_center_id, '00000000-0000-0000-0000-000000000000'::uuid)), month)"


class BudgetCellIn(BaseModel):
    account: str = Field(description="Account id, system_key or code")
    month: date
    cost_center_id: uuid.UUID | None = None
    amount_minor: int | None = Field(default=None, ge=-MAX_MINOR, le=MAX_MINOR,
                                     description="Paise in the account's natural direction; null clears the cell")
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None


class BudgetUpsertIn(BaseModel):
    cells: list[BudgetCellIn] = Field(min_length=1, max_length=5000)


class BudgetCopyIn(BaseModel):
    to_fy: date = Field(description="Any date inside the target fiscal year")
    from_fy: date | None = Field(default=None, description="Any date inside the source year; default: the year before")
    uplift_bps: int = Field(default=0, ge=-10_000, le=1_000_000, description="Percentage uplift in basis points (5% = 500)")
    overwrite: bool = False


async def fiscal_window(tx: Tx, on: date) -> dict[str, Any]:
    """Fiscal year containing ``on`` — derived from the workspace calendar, so years that have
    no periods yet (next year's budget) work too."""
    start = await ledger_reports.fiscal_year_start(tx, on)
    end = add_months(start, 12)
    last = month_end(add_months(start, 11))
    label = f"FY {start.year}" if start.month == 1 else f"FY {start.year}-{last.year % 100:02d}"
    return {"start_date": start, "end_date": last, "label": label, "months": month_range(start, add_months(end, -1))}


async def _cost_centers(tx: Tx) -> dict[uuid.UUID, dict[str, Any]]:
    rows = await tx.fetch_all(
        "SELECT id, code, name, kind, parent_id, entity_id, status FROM org_nodes WHERE org_id = app.current_org()")
    return {r["id"]: r for r in rows}


async def grid(tx: Tx, p: Principal, *, fy: date, cost_center_id: uuid.UUID | None, org_level_only: bool) -> dict[str, Any]:
    window = await fiscal_window(tx, fy)
    accounts = await common.load_accounts(tx)
    centers = await _cost_centers(tx)
    entities = common.entity_filter(p, None)
    rows = await tx.fetch_all(
        "SELECT b.account_id, b.cost_center_id, b.month, b.amount_minor, b.note, b.updated_at "
        "FROM budgets b LEFT JOIN org_nodes n ON n.org_id = b.org_id AND n.id = b.cost_center_id "
        "WHERE b.org_id = app.current_org() AND b.month BETWEEN %(f)s AND %(t)s "
        "AND (%(cc)s::uuid IS NULL OR b.cost_center_id = %(cc)s) AND (NOT %(org)s OR b.cost_center_id IS NULL) "
        "AND (%(e)s::uuid[] IS NULL OR b.cost_center_id IS NULL OR n.entity_id = ANY (%(e)s))",
        {"f": window["start_date"], "t": window["end_date"], "cc": cost_center_id, "org": org_level_only, "e": entities})
    lines: dict[tuple[uuid.UUID, uuid.UUID | None], dict[str, Any]] = {}
    totals = {k: {m.isoformat(): 0 for m in window["months"]} for k in ("income", "expense")}
    for row in rows:
        account = accounts[row["account_id"]]
        if account["type"] not in totals:
            continue
        key = (row["account_id"], row["cost_center_id"])
        line = lines.get(key)
        if line is None:
            center = centers.get(row["cost_center_id"]) if row["cost_center_id"] else None
            line = lines[key] = {
                "account_id": account["id"], "code": account["code"], "name": account["name"], "type": account["type"],
                "section": section_of(account), "cost_center_id": row["cost_center_id"],
                "cost_center_code": center["code"] if center else None, "cost_center_name": center["name"] if center else None,
                "cells": {}, "notes": {}, "total_minor": 0}
        month = row["month"].isoformat()
        line["cells"][month] = int(row["amount_minor"])
        if row["note"]:
            line["notes"][month] = row["note"]
        line["total_minor"] += int(row["amount_minor"])
        totals[account["type"]][month] += int(row["amount_minor"])
    ordered = sorted(lines.values(), key=lambda r: (r["code"], r["cost_center_code"] or ""))
    net = {m: totals["income"][m] - totals["expense"][m] for m in totals["income"]}
    return {"fiscal_year": {k: window[k] for k in ("label", "start_date", "end_date")}, "months": window["months"],
            "rows": ordered,
            "totals": {"income": totals["income"], "expense": totals["expense"], "net": net,
                       "income_total_minor": sum(totals["income"].values()),
                       "expense_total_minor": sum(totals["expense"].values()), "net_total_minor": sum(net.values())}}


_INSERT_CELLS = (
    "INSERT INTO budgets (org_id, account_id, cost_center_id, month, amount_minor, note, updated_by) "
    "SELECT app.current_org(), t.a, t.c, t.m, t.amt, t.n, %(u)s "
    "FROM unnest(%(a)s::uuid[], %(c)s::uuid[], %(m)s::date[], %(amt)s::bigint[], %(n)s::text[]) AS t(a, c, m, amt, n) "
    "ON CONFLICT " + _CONFLICT_TARGET + " ")
_OVERWRITE_CELLS = _INSERT_CELLS + ("DO UPDATE SET amount_minor = EXCLUDED.amount_minor, note = EXCLUDED.note, "
                                    "updated_by = EXCLUDED.updated_by, updated_at = now()")
_KEEP_CELLS = _INSERT_CELLS + "DO NOTHING"


async def _write_cells(tx: Tx, p: Principal, cells: list[tuple[uuid.UUID, uuid.UUID | None, date, int, str | None]],
                       *, overwrite: bool = True) -> int:
    if not cells:
        return 0
    return await tx.execute(
        _OVERWRITE_CELLS if overwrite else _KEEP_CELLS,
        {"a": [c[0] for c in cells], "c": [c[1] for c in cells], "m": [c[2] for c in cells],
         "amt": [c[3] for c in cells], "n": [c[4] for c in cells], "u": p.user_id})


async def upsert(tx: Tx, p: Principal, body: BudgetUpsertIn) -> dict[str, Any]:
    refs = await ledger.resolve_accounts(tx, {c.account for c in body.cells})
    accounts = await common.load_accounts(tx)
    centers = await _cost_centers(tx)
    seen: set[tuple[uuid.UUID, uuid.UUID | None, date]] = set()
    writes: list[tuple[uuid.UUID, uuid.UUID | None, date, int, str | None]] = []
    clears: list[tuple[uuid.UUID, uuid.UUID | None, date]] = []
    for index, cell in enumerate(body.cells):
        account = accounts[refs[cell.account]]
        if account["type"] not in ("income", "expense"):
            raise Invalid(f"Budgets are kept for income and expense accounts; {account['code']} {account['name']} "
                          f"is a {account['type']} account.", code="not_a_pnl_account", details={"cell": index})
        common.require_month(cell.month, f"cells[{index}].month")
        if cell.cost_center_id is not None:
            center = centers.get(cell.cost_center_id)
            if center is None:
                raise Invalid("Unknown cost centre.", code="unknown_cost_center", details={"cell": index})
            if not p.can_see_entity(center["entity_id"]):
                raise Invalid("Unknown cost centre.", code="unknown_cost_center", details={"cell": index})
        key = (account["id"], cell.cost_center_id, cell.month)
        if key in seen:
            raise Invalid("The same budget cell appears twice in this request.", code="duplicate_cell",
                          details={"cell": index})
        seen.add(key)
        if cell.amount_minor is None:
            clears.append(key)
        else:
            writes.append((*key, cell.amount_minor, cell.note))
    written = await _write_cells(tx, p, writes)
    cleared = 0
    if clears:
        cleared = await tx.execute(
            "DELETE FROM budgets b USING unnest(%(a)s::uuid[], %(c)s::uuid[], %(m)s::date[]) AS t(a, c, m) "
            "WHERE b.org_id = app.current_org() AND b.account_id = t.a AND b.month = t.m "
            "AND b.cost_center_id IS NOT DISTINCT FROM t.c",
            {"a": [c[0] for c in clears], "c": [c[1] for c in clears], "m": [c[2] for c in clears]})
    months = sorted({c[2] for c in writes} | {c[2] for c in clears})
    await tx.audit("accounting.budget_updated", "budget", None,
                   {"cells_written": written, "cells_cleared": cleared, "accounts": len({c[0] for c in seen}),
                    "from_month": months[0].isoformat(), "to_month": months[-1].isoformat(),
                    "total_minor": sum(c[3] for c in writes)})
    return {"written": written, "cleared": cleared}


async def copy_forward(tx: Tx, p: Principal, body: BudgetCopyIn) -> dict[str, Any]:
    """Copy a year's budget into another year, each cell uplifted by ``uplift_bps``.

    Rounding: every cell is uplifted on its own, half-up to the paisa
    (``amount + percent_of(amount, uplift_bps)``), so a copied year is reproducible cell by cell.
    """
    target = await fiscal_window(tx, body.to_fy)
    source = await fiscal_window(tx, body.from_fy or add_months(target["start_date"], -12))
    if source["start_date"] == target["start_date"]:
        raise Invalid("Source and target fiscal year are the same.", code="same_fiscal_year")
    shift = (target["start_date"].year - source["start_date"].year) * 12 + (target["start_date"].month - source["start_date"].month)
    rows = await tx.fetch_all(
        "SELECT b.account_id, b.cost_center_id, b.month, b.amount_minor, b.note, a.is_active, "
        "       (b.cost_center_id IS NULL OR n.status = 'active') AS center_active "
        "FROM budgets b JOIN accounts a ON a.org_id = b.org_id AND a.id = b.account_id "
        "LEFT JOIN org_nodes n ON n.org_id = b.org_id AND n.id = b.cost_center_id "
        "WHERE b.org_id = app.current_org() AND b.month BETWEEN %(f)s AND %(t)s ORDER BY b.month, b.account_id",
        {"f": source["start_date"], "t": source["end_date"]})
    if not rows:
        raise Invalid(f"{source['label']} has no budget to copy.", code="nothing_to_copy")
    cells: list[tuple[uuid.UUID, uuid.UUID | None, date, int, str | None]] = []
    skipped_inactive = 0
    for row in rows:
        if not row["is_active"] or not row["center_active"]:
            skipped_inactive += 1
            continue
        amount = int(row["amount_minor"])
        cells.append((row["account_id"], row["cost_center_id"], add_months(row["month"], shift),
                      amount + percent_of(amount, body.uplift_bps), row["note"]))
    written = await _write_cells(tx, p, cells, overwrite=body.overwrite)
    result = {"source": source["label"], "target": target["label"], "uplift_bps": body.uplift_bps,
              "source_cells": len(rows), "written": written, "skipped_existing": len(cells) - written,
              "skipped_inactive": skipped_inactive, "source_total_minor": sum(int(r["amount_minor"]) for r in rows),
              "target_total_minor": sum(c[3] for c in cells)}
    await tx.audit("accounting.budget_copied", "budget", None,
                   {**result, "overwrite": body.overwrite, "from_start": source["start_date"].isoformat(),
                    "to_start": target["start_date"].isoformat()})
    return result


# ---------------------------------------------------------------------------------------
# Budget vs actual
# ---------------------------------------------------------------------------------------


def variance_cell(kind: str, budget: int, actual: int) -> dict[str, Any]:
    """``kind``: 'income' | 'expense' | 'net'. Variance is actual − budget; its meaning depends on the kind."""
    variance = actual - budget
    if variance == 0:
        status = "on_budget"
    elif kind == "expense":
        status = "favourable" if variance < 0 else "unfavourable"
    else:
        status = "favourable" if variance > 0 else "unfavourable"
    return {"budget_minor": budget, "actual_minor": actual, "variance_minor": variance,
            "variance_bps": bps(variance, budget), "status": status}


async def budget_vs_actual(tx: Tx, p: Principal, *, month: date, group_by: str,
                           cost_center_id: uuid.UUID | None, entity_id: uuid.UUID | None) -> dict[str, Any]:
    common.require_month(month)
    window = await fiscal_window(tx, month)
    fy_start, through = window["start_date"], month_end(month)
    entities = common.entity_filter(p, entity_id)
    accounts = await common.load_accounts(tx)
    centers = await _cost_centers(tx)
    if cost_center_id is not None and cost_center_id not in centers:
        raise Invalid("Unknown cost centre.", code="unknown_cost_center")

    budget_rows = await tx.fetch_all(
        "SELECT b.account_id, b.cost_center_id, "
        "       coalesce(sum(b.amount_minor) FILTER (WHERE b.month = %(m)s), 0)::bigint AS month_minor, "
        "       sum(b.amount_minor)::bigint AS ytd_minor "
        "FROM budgets b LEFT JOIN org_nodes n ON n.org_id = b.org_id AND n.id = b.cost_center_id "
        "WHERE b.org_id = app.current_org() AND b.month BETWEEN %(f)s AND %(m)s "
        "AND (%(cc)s::uuid IS NULL OR b.cost_center_id = %(cc)s) "
        "AND (%(e)s::uuid[] IS NULL OR b.cost_center_id IS NULL OR n.entity_id = ANY (%(e)s)) "
        "GROUP BY b.account_id, b.cost_center_id",
        {"f": fy_start, "m": month, "cc": cost_center_id, "e": entities})
    actual_rows = await tx.fetch_all(
        "SELECT l.account_id, l.cost_center_id, "
        "       coalesce(sum(l.debit_minor) FILTER (WHERE l.entry_date >= %(m)s), 0)::bigint AS month_debit, "
        "       coalesce(sum(l.credit_minor) FILTER (WHERE l.entry_date >= %(m)s), 0)::bigint AS month_credit, "
        "       sum(l.debit_minor)::bigint AS ytd_debit, sum(l.credit_minor)::bigint AS ytd_credit "
        "FROM ledger_lines l JOIN accounts a ON a.org_id = l.org_id AND a.id = l.account_id "
        "WHERE l.org_id = app.current_org() AND a.type IN ('income', 'expense') AND l.entry_type <> 'closing' "
        "AND l.entry_date BETWEEN %(f)s AND %(t)s "
        "AND (%(cc)s::uuid IS NULL OR l.cost_center_id = %(cc)s) "
        "AND (%(e)s::uuid[] IS NULL OR l.entity_id = ANY (%(e)s)) "
        "GROUP BY l.account_id, l.cost_center_id",
        {"f": fy_start, "m": month, "t": through, "cc": cost_center_id, "e": entities})

    # figures[(account, cost centre)] = [budget month, budget ytd, actual month, actual ytd]
    figures: dict[tuple[uuid.UUID, uuid.UUID | None], list[int]] = {}
    for row in budget_rows:
        if accounts[row["account_id"]]["type"] not in ("income", "expense"):
            continue
        cell = figures.setdefault((row["account_id"], row["cost_center_id"]), [0, 0, 0, 0])
        cell[0] += int(row["month_minor"])
        cell[1] += int(row["ytd_minor"])
    for row in actual_rows:
        typ = accounts[row["account_id"]]["type"]
        cell = figures.setdefault((row["account_id"], row["cost_center_id"]), [0, 0, 0, 0])
        cell[2] += natural(typ, int(row["month_debit"]), int(row["month_credit"]))
        cell[3] += natural(typ, int(row["ytd_debit"]), int(row["ytd_credit"]))

    totals = {k: [0, 0, 0, 0] for k in ("income", "expense")}
    for (account_id, _), cell in figures.items():
        bucket = totals[accounts[account_id]["type"]]
        for i in range(4):
            bucket[i] += cell[i]
    net = [totals["income"][i] - totals["expense"][i] for i in range(4)]

    def pair(kind: str, cell: list[int]) -> dict[str, Any]:
        return {"month": variance_cell(kind, cell[0], cell[2]), "ytd": variance_cell(kind, cell[1], cell[3])}

    rows: list[dict[str, Any]] = []
    if group_by == "account":
        by_account: dict[uuid.UUID, list[int]] = {}
        for (account_id, _), cell in figures.items():
            acc = by_account.setdefault(account_id, [0, 0, 0, 0])
            for i in range(4):
                acc[i] += cell[i]
        for account_id, cell in by_account.items():
            if not any(cell):
                continue
            account = accounts[account_id]
            rows.append({"account_id": account_id, "code": account["code"], "name": account["name"],
                         "type": account["type"], "section": section_of(account), **pair(account["type"], cell)})
        rows.sort(key=lambda r: r["code"])
    else:
        by_center: dict[uuid.UUID | None, dict[str, list[int]]] = {}
        for (account_id, center_id), cell in figures.items():
            sides = by_center.setdefault(center_id, {"income": [0, 0, 0, 0], "expense": [0, 0, 0, 0]})
            side = sides[accounts[account_id]["type"]]
            for i in range(4):
                side[i] += cell[i]
        for center_id, sides in by_center.items():
            if not any(sides["income"]) and not any(sides["expense"]):
                continue
            center = centers.get(center_id) if center_id else None
            center_net = [sides["income"][i] - sides["expense"][i] for i in range(4)]
            rows.append({"cost_center_id": center_id, "code": center["code"] if center else None,
                         "name": center["name"] if center else "Organisation level / unassigned",
                         "kind": center["kind"] if center else None,
                         "income": pair("income", sides["income"]), "expense": pair("expense", sides["expense"]),
                         "net": pair("net", center_net)})
        rows.sort(key=lambda r: (r["code"] is None, r["code"] or ""))

    return {"fiscal_year": {k: window[k] for k in ("label", "start_date", "end_date")}, "month": month,
            "ytd_from": fy_start, "ytd_to": through, "group_by": group_by, "cost_center_id": cost_center_id,
            "rows": rows,
            "totals": {"income": pair("income", totals["income"]), "expense": pair("expense", totals["expense"]),
                       "net": pair("net", net)},
            "method": {"variance": "actual − budget, in paise",
                       "variance_bps": "variance ÷ |budget| in basis points, half-up; null when the budget is zero",
                       "favourable": "income and net: actual above budget; expense: actual below budget",
                       "actuals": "ledger lines on income and expense accounts, closing entries excluded"}}
