"""Cost accounting: cost-centre P&L with roll-up, dimension profitability, standard-cost
variance and overhead allocation.

All figures are projections of ledger lines by their dimensions (cost centre, project, SKU,
job). Closing entries are excluded, exactly as in the P&L.

Rounding rules (documented once, applied everywhere in this file)
  * A split of a pool across targets uses ``koshai.core.money.allocate`` (largest remainder,
    ties to the earliest target): the parts always sum to the pool to the paisa.
  * ``standard cost × quantity`` is computed as ``standard_cost_minor × quantity_milli ÷ 1000``
    rounded half-up to the paisa, once per SKU/job for the whole period (not per line).
  * Variances are differences of those rounded totals, so price + volume = total exactly.
  * Quantities are taken as stored (signed): the kernel negates them on reversal entries.
"""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, StringConstraints, model_validator

from koshai.core.db import Tx
from koshai.core.deps import Principal
from koshai.core.errors import AppError, Conflict, Invalid, NotFound
from koshai.core.money import MAX_MINOR, allocate, round_half_up
from koshai.modules.accounting import common, runs
from koshai.modules.accounting.common import (
    INCOME_SECTIONS,
    PNL_SECTIONS,
    account_ref,
    bps,
    natural,
    section_of,
)
from koshai.modules.ledger import reports as ledger_reports
from koshai.modules.ledger import service as ledger
from koshai.modules.ledger.service import JournalBuilder

DimensionKind = Literal["project", "sku", "job"]
_DIMENSION_COLUMN = {"project": "project_id", "sku": "sku_id", "job": "job_id"}  # constants, never user input
MAX_JOURNAL_LINES = 2000


def _check_range(date_from: date, date_to: date) -> None:
    if date_from > date_to:
        raise Invalid("The start date is after the end date.")


# ---------------------------------------------------------------------------------------
# P&L shapes shared by the cost views
# ---------------------------------------------------------------------------------------


def empty_figures() -> dict[str, Any]:
    return {"sections": {key: 0 for key, _, _ in PNL_SECTIONS}, "income_minor": 0, "expense_minor": 0, "net_minor": 0}


def add_amount(figures: dict[str, Any], section: str, amount: int) -> None:
    figures["sections"][section] += amount
    if section in INCOME_SECTIONS:
        figures["income_minor"] += amount
        figures["net_minor"] += amount
    else:
        figures["expense_minor"] += amount
        figures["net_minor"] -= amount


def merge_figures(into: dict[str, Any], other: dict[str, Any]) -> None:
    for key, value in other["sections"].items():
        into["sections"][key] += value
    for key in ("income_minor", "expense_minor", "net_minor"):
        into[key] += other[key]


def statement_from_totals(accounts: dict[uuid.UUID, dict[str, Any]], totals: dict[uuid.UUID, int]) -> dict[str, Any]:
    """Account-level P&L (sections, lines, summary) from natural-direction totals per account."""
    buckets: dict[str, list[dict[str, Any]]] = {key: [] for key, _, _ in PNL_SECTIONS}
    for account_id, amount in totals.items():
        account = accounts[account_id]
        if amount == 0 or account["type"] not in ("income", "expense"):
            continue
        buckets[section_of(account)].append(account_ref(account, amount))
    sums: dict[str, int] = {}
    sections = []
    for key, label, _ in PNL_SECTIONS:
        lines = sorted(buckets[key], key=lambda r: r["code"])
        sums[key] = sum(line["amount_minor"] for line in lines)
        sections.append({"key": key, "label": label, "lines": lines, "total_minor": sums[key]})
    revenue = sums["revenue"]
    gross = revenue - sums["cogs"]
    ebitda = gross - sums["payroll"] - sums["opex"]
    ebit = ebitda - sums["depreciation"]
    net = ebit - sums["interest"] + sums["other_income"] - sums["other_expense"]
    return {"sections": sections,
            "summary": {"revenue_minor": revenue, "gross_profit_minor": gross, "ebitda_minor": ebitda,
                        "operating_profit_minor": ebit, "net_profit_minor": net,
                        "total_income_minor": revenue + sums["other_income"],
                        "total_expense_minor": revenue + sums["other_income"] - net}}


# ---------------------------------------------------------------------------------------
# Org tree
# ---------------------------------------------------------------------------------------


async def load_nodes(tx: Tx, entities: list[uuid.UUID] | None = None) -> dict[uuid.UUID, dict[str, Any]]:
    rows = await tx.fetch_all(
        "SELECT id, parent_id, entity_id, kind, code, name, status FROM org_nodes "
        "WHERE org_id = app.current_org() AND (%(e)s::uuid[] IS NULL OR entity_id = ANY (%(e)s)) ORDER BY code",
        {"e": entities})
    return {r["id"]: r for r in rows}


def children_of(nodes: dict[uuid.UUID, dict[str, Any]]) -> dict[uuid.UUID | None, list[uuid.UUID]]:
    out: dict[uuid.UUID | None, list[uuid.UUID]] = {}
    for node_id, node in nodes.items():
        parent = node["parent_id"] if node["parent_id"] in nodes else None
        out.setdefault(parent, []).append(node_id)
    return out


def subtree(nodes: dict[uuid.UUID, dict[str, Any]], root: uuid.UUID) -> list[uuid.UUID]:
    """``root`` and everything beneath it (the database forbids cycles and caps depth at 32)."""
    kids = children_of(nodes)
    out: list[uuid.UUID] = []
    stack = [root]
    while stack:
        node_id = stack.pop()
        out.append(node_id)
        stack.extend(kids.get(node_id, []))
    return out


# ---------------------------------------------------------------------------------------
# Cost-centre P&L with roll-up
# ---------------------------------------------------------------------------------------


async def cost_center_tree(tx: Tx, p: Principal, *, date_from: date, date_to: date,
                           entity_id: uuid.UUID | None) -> dict[str, Any]:
    """Every org node with its own (direct) figures and its roll-up including all descendants."""
    _check_range(date_from, date_to)
    entities = common.entity_filter(p, entity_id)
    accounts = await common.load_accounts(tx)
    nodes = await load_nodes(tx, entities)
    rows = await tx.fetch_all(
        "SELECT l.cost_center_id, l.account_id, sum(l.debit_minor)::bigint AS d, sum(l.credit_minor)::bigint AS c "
        "FROM ledger_lines l JOIN accounts a ON a.org_id = l.org_id AND a.id = l.account_id "
        "WHERE l.org_id = app.current_org() AND a.type IN ('income', 'expense') AND l.entry_type <> 'closing' "
        "AND l.entry_date BETWEEN %(f)s AND %(t)s AND (%(e)s::uuid[] IS NULL OR l.entity_id = ANY (%(e)s)) "
        "GROUP BY l.cost_center_id, l.account_id", {"f": date_from, "t": date_to, "e": entities})
    direct: dict[uuid.UUID | None, dict[str, Any]] = {}
    for row in rows:
        account = accounts[row["account_id"]]
        # A line tagged to a node the caller cannot see is still real money: it lands in "unassigned".
        key = row["cost_center_id"] if row["cost_center_id"] in nodes else None
        add_amount(direct.setdefault(key, empty_figures()), section_of(account),
                   natural(account["type"], int(row["d"]), int(row["c"])))

    kids = children_of(nodes)

    def build(node_id: uuid.UUID, depth: int) -> dict[str, Any]:
        node = nodes[node_id]
        own = direct.get(node_id, empty_figures())
        rollup = empty_figures()
        merge_figures(rollup, own)
        children = [build(child, depth + 1) for child in kids.get(node_id, [])]
        for child in children:
            merge_figures(rollup, child["rollup"])
        return {"id": node_id, "code": node["code"], "name": node["name"], "kind": node["kind"],
                "status": node["status"], "parent_id": node["parent_id"], "entity_id": node["entity_id"],
                "depth": depth, "direct": own, "rollup": rollup, "children": children}

    tree = [build(root, 0) for root in kids.get(None, [])]
    unassigned = direct.get(None, empty_figures())
    total = empty_figures()
    merge_figures(total, unassigned)
    for root in tree:
        merge_figures(total, root["rollup"])

    checks: dict[str, Any] = {"assigned_plus_unassigned_minor": total["net_minor"]}
    if entities is None or len(entities) == 1:
        pnl = await ledger_reports.profit_and_loss(tx, date_from=date_from, date_to=date_to,
                                                   entity_id=entities[0] if entities else None)
        checks["profit_and_loss_net_minor"] = pnl["summary"]["net_profit_minor"]
        checks["ties_to_profit_and_loss"] = pnl["summary"]["net_profit_minor"] == total["net_minor"]
    return {"date_from": date_from, "date_to": date_to, "entity_id": entity_id, "tree": tree,
            "unassigned": unassigned, "total": total, "checks": checks,
            "method": "direct = lines tagged to the node itself; rollup = direct + every descendant node"}


async def cost_center_statement(tx: Tx, p: Principal, node_id: uuid.UUID, *, date_from: date, date_to: date,
                                rollup: bool) -> dict[str, Any]:
    """Account-level P&L of one node — with ``rollup`` it includes every node beneath it."""
    _check_range(date_from, date_to)
    nodes = await load_nodes(tx, common.entity_filter(p, None))
    if node_id not in nodes:
        raise NotFound("Cost centre not found.")
    ids = subtree(nodes, node_id) if rollup else [node_id]
    accounts = await common.load_accounts(tx)
    rows = await tx.fetch_all(
        "SELECT l.cost_center_id, l.account_id, sum(l.debit_minor)::bigint AS d, sum(l.credit_minor)::bigint AS c "
        "FROM ledger_lines l JOIN accounts a ON a.org_id = l.org_id AND a.id = l.account_id "
        "WHERE l.org_id = app.current_org() AND a.type IN ('income', 'expense') AND l.entry_type <> 'closing' "
        "AND l.entry_date BETWEEN %(f)s AND %(t)s AND l.cost_center_id = ANY (%(ids)s) "
        "GROUP BY l.cost_center_id, l.account_id", {"f": date_from, "t": date_to, "ids": ids})
    totals: dict[uuid.UUID, int] = {}
    by_node: dict[uuid.UUID, dict[str, Any]] = {}
    for row in rows:
        account = accounts[row["account_id"]]
        amount = natural(account["type"], int(row["d"]), int(row["c"]))
        totals[row["account_id"]] = totals.get(row["account_id"], 0) + amount
        add_amount(by_node.setdefault(row["cost_center_id"], empty_figures()), section_of(account), amount)
    node = nodes[node_id]
    return {"cost_center": {"id": node_id, "code": node["code"], "name": node["name"], "kind": node["kind"],
                            "status": node["status"]},
            "date_from": date_from, "date_to": date_to, "rollup": rollup,
            "included": [{"id": i, "code": nodes[i]["code"], "name": nodes[i]["name"], "kind": nodes[i]["kind"],
                          **by_node.get(i, empty_figures())} for i in sorted(ids, key=lambda i: nodes[i]["code"])],
            **statement_from_totals(accounts, totals)}


# ---------------------------------------------------------------------------------------
# Project / SKU / job profitability
# ---------------------------------------------------------------------------------------


async def _dimension_values(tx: Tx, kind: str) -> dict[uuid.UUID, dict[str, Any]]:
    rows = await tx.fetch_all(
        "SELECT id, kind, code, name, standard_cost_minor, status FROM dimension_values "
        "WHERE org_id = app.current_org() AND kind = %(k)s ORDER BY code", {"k": kind})
    return {r["id"]: r for r in rows}


def _per_unit(amount: int, quantity_milli: int) -> int | None:
    if quantity_milli <= 0:
        return None
    return round_half_up(Decimal(amount) * 1000 / quantity_milli)


async def profitability(tx: Tx, p: Principal, *, dimension: DimensionKind, date_from: date, date_to: date,
                        entity_id: uuid.UUID | None) -> dict[str, Any]:
    """Revenue, direct cost and margin per project / SKU / job.

    revenue = income accounts in the Revenue section · direct cost = Cost-of-revenue (COGS) accounts ·
    gross margin = revenue − direct cost · contribution = gross margin + other income − other tagged expenses.
    """
    _check_range(date_from, date_to)
    entities = common.entity_filter(p, entity_id)
    column = _DIMENSION_COLUMN[dimension]
    accounts = await common.load_accounts(tx)
    values = await _dimension_values(tx, dimension)
    rows = await tx.fetch_all(
        f"SELECT l.{column} AS dim, l.account_id, sum(l.debit_minor)::bigint AS d, sum(l.credit_minor)::bigint AS c, "  # noqa: S608
        "       coalesce(sum(l.quantity_milli), 0)::bigint AS qty "
        "FROM ledger_lines l JOIN accounts a ON a.org_id = l.org_id AND a.id = l.account_id "
        "WHERE l.org_id = app.current_org() AND a.type IN ('income', 'expense') AND l.entry_type <> 'closing' "
        "AND l.entry_date BETWEEN %(f)s AND %(t)s AND (%(e)s::uuid[] IS NULL OR l.entity_id = ANY (%(e)s)) "
        f"GROUP BY l.{column}, l.account_id", {"f": date_from, "t": date_to, "e": entities})

    def blank() -> dict[str, int]:
        return {"revenue_minor": 0, "other_income_minor": 0, "direct_cost_minor": 0, "other_cost_minor": 0,
                "revenue_quantity_milli": 0, "cost_quantity_milli": 0}

    buckets: dict[uuid.UUID | None, dict[str, int]] = {}
    for row in rows:
        account = accounts[row["account_id"]]
        amount = natural(account["type"], int(row["d"]), int(row["c"]))
        section = section_of(account)
        bucket = buckets.setdefault(row["dim"] if row["dim"] in values else None, blank())
        if section == "revenue":
            bucket["revenue_minor"] += amount
            bucket["revenue_quantity_milli"] += int(row["qty"])
        elif section == "other_income":
            bucket["other_income_minor"] += amount
        elif section == "cogs":
            bucket["direct_cost_minor"] += amount
            bucket["cost_quantity_milli"] += int(row["qty"])
        else:
            bucket["other_cost_minor"] += amount

    def finish(bucket: dict[str, int]) -> dict[str, Any]:
        gross = bucket["revenue_minor"] - bucket["direct_cost_minor"]
        contribution = gross + bucket["other_income_minor"] - bucket["other_cost_minor"]
        return {**bucket, "gross_margin_minor": gross, "gross_margin_bps": bps(gross, bucket["revenue_minor"]),
                "contribution_minor": contribution, "contribution_bps": bps(contribution, bucket["revenue_minor"]),
                "revenue_per_unit_minor": _per_unit(bucket["revenue_minor"], bucket["revenue_quantity_milli"]),
                "direct_cost_per_unit_minor": _per_unit(bucket["direct_cost_minor"], bucket["cost_quantity_milli"])}

    items = [{"id": dim_id, "code": value["code"], "name": value["name"], "status": value["status"],
              **finish(buckets[dim_id])} for dim_id, value in values.items() if dim_id in buckets]
    assigned = blank()
    for item in items:
        for key in assigned:
            assigned[key] += item[key]
    unassigned = buckets.get(None, blank())
    total = {key: assigned[key] + unassigned[key] for key in assigned}
    return {"dimension": dimension, "date_from": date_from, "date_to": date_to, "entity_id": entity_id,
            "items": items, "total": len(items), "assigned": finish(assigned), "unassigned": finish(unassigned),
            "overall": finish(total),
            "method": {"revenue": "income accounts in the Revenue section, tagged with the dimension",
                       "direct_cost": "cost-of-revenue (COGS) accounts tagged with the dimension",
                       "gross_margin": "revenue − direct cost",
                       "contribution": "gross margin + other income − other expenses tagged with the dimension",
                       "margin_bps": "margin ÷ revenue in basis points, half-up; null when revenue is zero"}}


# ---------------------------------------------------------------------------------------
# Standard vs actual cost
# ---------------------------------------------------------------------------------------


class VolumePlanIn(BaseModel):
    dimension_id: uuid.UUID
    month: date
    planned_quantity_milli: int | None = Field(default=None, ge=0, le=10**15, description="Units × 1000; null clears the plan")


class VolumePlansIn(BaseModel):
    plans: list[VolumePlanIn] = Field(min_length=1, max_length=2000)


class DimensionPatch(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)] | None = None
    standard_cost_minor: int | None = Field(default=None, ge=0, le=MAX_MINOR)
    clear_standard_cost: bool = False
    status: Literal["active", "archived"] | None = None

    @model_validator(mode="after")
    def _one_way(self) -> DimensionPatch:
        if self.clear_standard_cost and self.standard_cost_minor is not None:
            raise ValueError("either set standard_cost_minor or clear it, not both")
        return self


async def update_dimension(tx: Tx, dimension_id: uuid.UUID, body: DimensionPatch) -> dict[str, Any]:
    changes = body.model_dump(exclude_unset=True, exclude={"clear_standard_cost"})
    if not changes and not body.clear_standard_cost:
        raise Invalid("Nothing to change.")
    before = await tx.fetch_one(
        "SELECT * FROM dimension_values WHERE org_id = app.current_org() AND id = %(i)s FOR UPDATE", {"i": dimension_id})
    if before is None:
        raise NotFound("Dimension value not found.")
    row = await tx.fetch_one(
        "UPDATE dimension_values SET name = coalesce(%(name)s, name), status = coalesce(%(status)s, status), "
        "standard_cost_minor = CASE WHEN %(clear)s THEN NULL ELSE coalesce(%(std)s, standard_cost_minor) END "
        "WHERE org_id = app.current_org() AND id = %(i)s RETURNING *",
        {"name": body.name, "status": body.status, "std": body.standard_cost_minor, "clear": body.clear_standard_cost,
         "i": dimension_id})
    assert row is not None
    await tx.audit("accounting.dimension_updated", "dimension_value", dimension_id,
                   {"kind": row["kind"], "code": row["code"], "changes": {**changes, "clear_standard_cost": body.clear_standard_cost},
                    "standard_cost_before": before["standard_cost_minor"], "standard_cost_after": row["standard_cost_minor"]})
    return row


async def upsert_volume_plans(tx: Tx, p: Principal, body: VolumePlansIn) -> dict[str, Any]:
    ids = {plan.dimension_id for plan in body.plans}
    known = await tx.fetch_all(
        "SELECT id, kind FROM dimension_values WHERE org_id = app.current_org() AND id = ANY (%(i)s)", {"i": list(ids)})
    kinds = {r["id"]: r["kind"] for r in known}
    seen: set[tuple[uuid.UUID, date]] = set()
    writes: list[VolumePlanIn] = []
    clears: list[VolumePlanIn] = []
    for index, plan in enumerate(body.plans):
        if kinds.get(plan.dimension_id) not in ("sku", "job"):
            raise Invalid("Planned volumes are kept for SKUs and jobs.", code="unknown_dimension", details={"plan": index})
        common.require_month(plan.month, f"plans[{index}].month")
        key = (plan.dimension_id, plan.month)
        if key in seen:
            raise Invalid("The same plan cell appears twice in this request.", code="duplicate_cell", details={"plan": index})
        seen.add(key)
        (clears if plan.planned_quantity_milli is None else writes).append(plan)
    written = cleared = 0
    if writes:
        written = await tx.execute(
            "INSERT INTO cost_volume_plans (org_id, dimension_id, month, planned_quantity_milli, updated_by) "
            "SELECT app.current_org(), t.d, t.m, t.q, %(u)s FROM unnest(%(d)s::uuid[], %(m)s::date[], %(q)s::bigint[]) AS t(d, m, q) "
            "ON CONFLICT (org_id, dimension_id, month) DO UPDATE SET planned_quantity_milli = EXCLUDED.planned_quantity_milli, "
            "updated_by = EXCLUDED.updated_by, updated_at = now()",
            {"d": [w.dimension_id for w in writes], "m": [w.month for w in writes],
             "q": [w.planned_quantity_milli for w in writes], "u": p.user_id})
    if clears:
        cleared = await tx.execute(
            "DELETE FROM cost_volume_plans v USING unnest(%(d)s::uuid[], %(m)s::date[]) AS t(d, m) "
            "WHERE v.org_id = app.current_org() AND v.dimension_id = t.d AND v.month = t.m",
            {"d": [c.dimension_id for c in clears], "m": [c.month for c in clears]})
    await tx.audit("accounting.volume_plan_updated", "cost_volume_plan", None,
                   {"written": written, "cleared": cleared, "dimensions": len(ids)})
    return {"written": written, "cleared": cleared}


async def list_volume_plans(tx: Tx, *, date_from: date, date_to: date, kind: str | None) -> dict[str, Any]:
    rows = await tx.fetch_all(
        "SELECT v.dimension_id, d.kind, d.code, d.name, v.month, v.planned_quantity_milli, v.updated_at "
        "FROM cost_volume_plans v JOIN dimension_values d ON d.org_id = v.org_id AND d.id = v.dimension_id "
        "WHERE v.org_id = app.current_org() AND v.month BETWEEN %(f)s AND %(t)s AND (%(k)s::text IS NULL OR d.kind = %(k)s) "
        "ORDER BY d.code, v.month", {"f": date_from, "t": date_to, "k": kind})
    return {"items": rows, "total": len(rows)}


def _variance_status(amount: int | None) -> str | None:
    if amount is None:
        return None
    return "on_standard" if amount == 0 else ("unfavourable" if amount > 0 else "favourable")


def variance_figures(*, standard_cost_minor: int | None, actual_cost_minor: int, actual_quantity_milli: int,
                     planned_quantity_milli: int | None) -> dict[str, Any]:
    """Price and volume variance for one SKU/job (pure; see the module docstring for rounding).

    price variance  = actual cost − standard cost × actual quantity     (did each unit cost more?)
    volume variance = standard cost × (actual quantity − planned quantity) (did we make more units?)
    total variance  = actual cost − standard cost × planned quantity = price + volume
    Positive = cost above standard = unfavourable.
    """
    out: dict[str, Any] = {
        "standard_cost_minor": standard_cost_minor, "actual_cost_minor": actual_cost_minor,
        "actual_quantity_milli": actual_quantity_milli, "planned_quantity_milli": planned_quantity_milli,
        "actual_unit_cost_minor": _per_unit(actual_cost_minor, actual_quantity_milli),
        "standard_cost_at_actual_minor": None, "standard_cost_at_plan_minor": None,
        "price_variance_minor": None, "price_variance_bps": None, "volume_variance_minor": None,
        "total_variance_minor": None,
    }
    if standard_cost_minor is None:
        out["reason"] = "no_standard_cost"
    else:
        flexed = round_half_up(Decimal(standard_cost_minor) * actual_quantity_milli / 1000)
        out["standard_cost_at_actual_minor"] = flexed
        out["price_variance_minor"] = actual_cost_minor - flexed
        out["price_variance_bps"] = bps(actual_cost_minor - flexed, flexed)
        out["reason"] = None
        if planned_quantity_milli is None:
            out["reason"] = "no_planned_quantity"
        else:
            planned = round_half_up(Decimal(standard_cost_minor) * planned_quantity_milli / 1000)
            out["standard_cost_at_plan_minor"] = planned
            out["volume_variance_minor"] = flexed - planned
            out["total_variance_minor"] = actual_cost_minor - planned
    out["price_status"] = _variance_status(out["price_variance_minor"])
    out["volume_status"] = _variance_status(out["volume_variance_minor"])
    out["total_status"] = _variance_status(out["total_variance_minor"])
    return out


async def cost_variance(tx: Tx, p: Principal, *, kind: Literal["sku", "job"], date_from: date, date_to: date,
                        entity_id: uuid.UUID | None, basis: Literal["direct", "all"]) -> dict[str, Any]:
    _check_range(date_from, date_to)
    entities = common.entity_filter(p, entity_id)
    column = _DIMENSION_COLUMN[kind]
    values = await _dimension_values(tx, kind)
    actual_rows = await tx.fetch_all(
        f"SELECT l.{column} AS dim, sum(l.debit_minor - l.credit_minor)::bigint AS cost, "  # noqa: S608
        "       coalesce(sum(l.quantity_milli), 0)::bigint AS qty, "
        "       count(*) FILTER (WHERE l.quantity_milli IS NULL) AS no_qty, count(*) AS line_count "
        "FROM ledger_lines l JOIN accounts a ON a.org_id = l.org_id AND a.id = l.account_id "
        f"WHERE l.org_id = app.current_org() AND l.{column} IS NOT NULL AND a.type = 'expense' "
        "AND (%(all)s OR a.subtype = 'cogs') AND l.entry_type <> 'closing' "
        "AND l.entry_date BETWEEN %(f)s AND %(t)s AND (%(e)s::uuid[] IS NULL OR l.entity_id = ANY (%(e)s)) "
        f"GROUP BY l.{column}", {"f": date_from, "t": date_to, "e": entities, "all": basis == "all"})
    plan_rows = await tx.fetch_all(
        "SELECT dimension_id, sum(planned_quantity_milli)::bigint AS qty FROM cost_volume_plans "
        "WHERE org_id = app.current_org() AND month BETWEEN %(f)s AND %(t)s GROUP BY dimension_id",
        {"f": common.month_start(date_from), "t": date_to})
    actuals = {r["dim"]: r for r in actual_rows}
    plans = {r["dimension_id"]: int(r["qty"]) for r in plan_rows}
    items: list[dict[str, Any]] = []
    totals = {"actual_cost_minor": 0, "standard_cost_at_actual_minor": 0, "price_variance_minor": 0,
              "volume_variance_minor": 0, "total_variance_minor": 0}
    for dim_id, value in values.items():
        actual = actuals.get(dim_id)
        if actual is None and dim_id not in plans:
            continue
        figures = variance_figures(
            standard_cost_minor=value["standard_cost_minor"],
            actual_cost_minor=int(actual["cost"]) if actual else 0,
            actual_quantity_milli=int(actual["qty"]) if actual else 0,
            planned_quantity_milli=plans.get(dim_id))
        items.append({"id": dim_id, "code": value["code"], "name": value["name"], "status": value["status"],
                      "lines": int(actual["line_count"]) if actual else 0,
                      "lines_without_quantity": int(actual["no_qty"]) if actual else 0, **figures})
        for key in totals:
            totals[key] += figures[key] or 0
    return {"kind": kind, "date_from": date_from, "date_to": date_to, "entity_id": entity_id, "basis": basis,
            "items": items, "total": len(items), "totals": totals,
            "method": {
                "actual_cost": ("expense lines on cost-of-revenue (COGS) accounts tagged with the SKU/job"
                                if basis == "direct" else "every expense line tagged with the SKU/job"),
                "quantity": "sum of quantity_milli on those lines, as stored (reversals carry negative quantities)",
                "planned_quantity": "sum of the monthly planned volumes of every month the date range touches",
                "price_variance": "actual cost − standard cost × actual quantity",
                "volume_variance": "standard cost × (actual quantity − planned quantity)",
                "total_variance": "actual cost − standard cost × planned quantity = price + volume",
                "rounding": "standard cost × quantity_milli ÷ 1000, half-up to the paisa, once per SKU/job",
                "sign": "positive = cost above standard = unfavourable"}}


# ---------------------------------------------------------------------------------------
# Overhead allocation
# ---------------------------------------------------------------------------------------


class AllocationTargetIn(BaseModel):
    cost_center_id: uuid.UUID
    weight: int = Field(default=1, ge=0, le=10**12)


class AllocationRuleIn(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
    description: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None
    entity_id: uuid.UUID | None = None
    pool_account: str | None = Field(default=None, description="Expense account id, system_key or code")
    pool_cost_center_id: uuid.UUID | None = None
    driver: Literal["weights", "equal", "headcount", "revenue"] = "weights"
    targets: list[AllocationTargetIn] = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def _shape(self) -> AllocationRuleIn:
        if self.pool_account is None and self.pool_cost_center_id is None:
            raise ValueError("an allocation needs a pool: an account, a cost centre, or both")
        ids = [t.cost_center_id for t in self.targets]
        if len(set(ids)) != len(ids):
            raise ValueError("a cost centre appears twice in the targets")
        if self.pool_cost_center_id in ids:
            raise ValueError("the pool cost centre cannot also be a target")
        if self.driver == "weights" and sum(t.weight for t in self.targets) <= 0:
            raise ValueError("fixed weights must not all be zero")
        return self


class AllocationRunIn(BaseModel):
    date_from: date
    date_to: date
    entry_date: date | None = Field(default=None, description="Defaults to date_to; must lie inside the range")


async def _validate_rule(tx: Tx, p: Principal, body: AllocationRuleIn) -> tuple[uuid.UUID, uuid.UUID | None]:
    entity = await common.require_entity(tx, p, body.entity_id)
    account_id: uuid.UUID | None = None
    if body.pool_account is not None:
        account_id = await ledger.account_id(tx, body.pool_account)
        account = (await common.load_accounts(tx))[account_id]
        if account["type"] != "expense":
            raise Invalid("Overhead pools are expense accounts.", code="pool_not_expense")
    nodes = await load_nodes(tx)
    wanted = [t.cost_center_id for t in body.targets] + ([body.pool_cost_center_id] if body.pool_cost_center_id else [])
    for node_id in wanted:
        node = nodes.get(node_id)
        if node is None:
            raise Invalid("Unknown cost centre.", code="unknown_cost_center", details={"cost_center_id": str(node_id)})
        if node["entity_id"] != entity["id"]:
            raise Invalid(f"Cost centre {node['code']} belongs to another entity.", code="cost_center_other_entity")
        if node_id != body.pool_cost_center_id and node["status"] != "active":
            raise Invalid(f"Cost centre {node['code']} is {node['status']} and cannot receive allocations.",
                          code="cost_center_unavailable")
    return entity["id"], account_id


async def _write_targets(tx: Tx, rule_id: uuid.UUID, targets: list[AllocationTargetIn]) -> None:
    await tx.execute("DELETE FROM allocation_rule_targets WHERE org_id = app.current_org() AND rule_id = %(r)s",
                     {"r": rule_id})
    await tx.execute(
        "INSERT INTO allocation_rule_targets (org_id, rule_id, cost_center_id, sort_order, weight) "
        "SELECT app.current_org(), %(r)s, t.c, t.o, t.w FROM unnest(%(c)s::uuid[], %(o)s::int[], %(w)s::bigint[]) AS t(c, o, w)",
        {"r": rule_id, "c": [t.cost_center_id for t in targets], "o": list(range(1, len(targets) + 1)),
         "w": [t.weight for t in targets]})


async def get_rule(tx: Tx, p: Principal, rule_id: uuid.UUID, *, for_update: bool = False) -> dict[str, Any]:
    rule = await tx.fetch_one(
        "SELECT r.*, a.code AS pool_account_code, a.name AS pool_account_name, n.code AS pool_cost_center_code, "
        "       n.name AS pool_cost_center_name "
        "FROM allocation_rules r LEFT JOIN accounts a ON a.org_id = r.org_id AND a.id = r.pool_account_id "
        "LEFT JOIN org_nodes n ON n.org_id = r.org_id AND n.id = r.pool_cost_center_id "
        "WHERE r.org_id = app.current_org() AND r.id = %(i)s" + (" FOR UPDATE OF r" if for_update else ""),
        {"i": rule_id})
    if rule is None or not p.can_see_entity(rule["entity_id"]):
        raise NotFound("Allocation rule not found.")
    rule["targets"] = await _targets(tx, rule_id)
    return rule


async def _targets(tx: Tx, rule_id: uuid.UUID) -> list[dict[str, Any]]:
    return await tx.fetch_all(
        "SELECT t.cost_center_id, n.code, n.name, n.kind, n.status, n.entity_id, t.weight, t.sort_order "
        "FROM allocation_rule_targets t JOIN org_nodes n ON n.org_id = t.org_id AND n.id = t.cost_center_id "
        "WHERE t.org_id = app.current_org() AND t.rule_id = %(r)s ORDER BY t.sort_order", {"r": rule_id})


async def list_rules(tx: Tx, p: Principal, *, include_archived: bool) -> dict[str, Any]:
    rows = await tx.fetch_all(
        "SELECT r.id FROM allocation_rules r WHERE r.org_id = app.current_org() AND (%(all)s OR r.status = 'active') "
        "AND (%(e)s::uuid[] IS NULL OR r.entity_id = ANY (%(e)s)) ORDER BY lower(r.name)",
        {"all": include_archived, "e": common.entity_filter(p, None)})
    items = [await get_rule(tx, p, row["id"]) for row in rows]
    return {"items": items, "total": len(items)}


async def create_rule(tx: Tx, p: Principal, body: AllocationRuleIn) -> dict[str, Any]:
    entity_id, account_id = await _validate_rule(tx, p, body)
    row = await tx.fetch_one(
        "INSERT INTO allocation_rules (org_id, entity_id, name, description, pool_account_id, pool_cost_center_id, "
        " driver, created_by) VALUES (app.current_org(), %(e)s, %(n)s, %(d)s, %(a)s, %(c)s, %(driver)s, %(u)s) RETURNING id",
        {"e": entity_id, "n": body.name, "d": body.description, "a": account_id, "c": body.pool_cost_center_id,
         "driver": body.driver, "u": p.user_id})
    assert row is not None
    await _write_targets(tx, row["id"], body.targets)
    await tx.audit("accounting.allocation_rule_created", "allocation_rule", row["id"],
                   {"name": body.name, "driver": body.driver, "targets": len(body.targets)})
    return await get_rule(tx, p, row["id"])


async def update_rule(tx: Tx, p: Principal, rule_id: uuid.UUID, body: AllocationRuleIn) -> dict[str, Any]:
    current = await get_rule(tx, p, rule_id, for_update=True)
    if current["status"] != "active":
        raise Conflict("This allocation rule is archived.", code="rule_archived")
    entity_id, account_id = await _validate_rule(tx, p, body)
    await tx.execute(
        "UPDATE allocation_rules SET entity_id = %(e)s, name = %(n)s, description = %(d)s, pool_account_id = %(a)s, "
        "pool_cost_center_id = %(c)s, driver = %(driver)s WHERE org_id = app.current_org() AND id = %(i)s",
        {"e": entity_id, "n": body.name, "d": body.description, "a": account_id, "c": body.pool_cost_center_id,
         "driver": body.driver, "i": rule_id})
    await _write_targets(tx, rule_id, body.targets)
    await tx.audit("accounting.allocation_rule_updated", "allocation_rule", rule_id,
                   {"name": body.name, "driver": body.driver, "targets": len(body.targets)})
    return await get_rule(tx, p, rule_id)


async def archive_rule(tx: Tx, p: Principal, rule_id: uuid.UUID) -> None:
    await get_rule(tx, p, rule_id, for_update=True)
    await tx.execute("UPDATE allocation_rules SET status = 'archived' WHERE org_id = app.current_org() AND id = %(i)s",
                     {"i": rule_id})
    await tx.audit("accounting.allocation_rule_archived", "allocation_rule", rule_id)


async def _driver_weights(tx: Tx, rule: dict[str, Any], targets: list[dict[str, Any]], *, date_from: date,
                          date_to: date) -> tuple[list[int], str]:
    driver = rule["driver"]
    if driver == "weights":
        return [int(t["weight"]) for t in targets], "fixed weights on the rule"
    if driver == "equal":
        return [1] * len(targets), "equal shares"
    nodes = await load_nodes(tx)
    trees = [subtree(nodes, t["cost_center_id"]) for t in targets]
    if driver == "headcount":
        rows = await tx.fetch_all(
            "SELECT node_id, count(*) AS n FROM positions WHERE org_id = app.current_org() AND status = 'active' "
            "AND holder_user_id IS NOT NULL AND node_id IS NOT NULL GROUP BY node_id")
        heads = {r["node_id"]: int(r["n"]) for r in rows}
        return ([sum(heads.get(n, 0) for n in tree) for tree in trees],
                "occupied active positions in the cost centre and the units beneath it, as of now")
    rows = await tx.fetch_all(
        "SELECT l.cost_center_id, sum(l.credit_minor - l.debit_minor)::bigint AS revenue "
        "FROM ledger_lines l JOIN accounts a ON a.org_id = l.org_id AND a.id = l.account_id "
        "WHERE l.org_id = app.current_org() AND l.entity_id = %(e)s AND a.type = 'income' AND a.subtype = 'revenue' "
        "AND l.entry_type <> 'closing' AND l.cost_center_id IS NOT NULL AND l.entry_date BETWEEN %(f)s AND %(t)s "
        "GROUP BY l.cost_center_id", {"e": rule["entity_id"], "f": date_from, "t": date_to})
    revenue = {r["cost_center_id"]: int(r["revenue"]) for r in rows}
    return ([max(0, sum(revenue.get(n, 0) for n in tree)) for tree in trees],
            "revenue tagged to the cost centre and the units beneath it in the allocation period (negative treated as zero)")


async def compute_allocation(tx: Tx, rule: dict[str, Any], *, date_from: date, date_to: date,
                             entry_date: date | None) -> dict[str, Any]:
    """The allocation journal a rule would post for a period — a pure read of the ledger.

    The pool is what is *still sitting* in it: expense lines in the period on the pool account
    (untagged, or tagged to the pool cost centre). After the journal posts, the pool for that
    period is zero, so running the same allocation again finds nothing to allocate.
    """
    _check_range(date_from, date_to)
    posting_date = entry_date or date_to
    if not date_from <= posting_date <= date_to:
        raise Invalid("The allocation must be dated inside the period it allocates.", code="entry_date_outside_period")
    if rule["status"] != "active":
        raise Conflict("This allocation rule is archived.", code="rule_archived")
    targets = rule["targets"]
    inactive = [t["code"] for t in targets if t["status"] != "active"]
    if inactive:
        raise Invalid("Target cost centre(s) are locked or archived: " + ", ".join(inactive) + ".",
                      code="cost_center_unavailable")
    accounts = await common.load_accounts(tx)
    pool_rows = await tx.fetch_all(
        "SELECT l.account_id, sum(l.debit_minor - l.credit_minor)::bigint AS net "
        "FROM ledger_lines l JOIN accounts a ON a.org_id = l.org_id AND a.id = l.account_id "
        "WHERE l.org_id = app.current_org() AND l.entity_id = %(e)s AND a.type = 'expense' AND l.entry_type <> 'closing' "
        "AND l.entry_date BETWEEN %(f)s AND %(t)s AND (%(a)s::uuid IS NULL OR l.account_id = %(a)s) "
        "AND l.cost_center_id IS NOT DISTINCT FROM %(c)s "
        "GROUP BY l.account_id HAVING sum(l.debit_minor - l.credit_minor) <> 0",
        {"e": rule["entity_id"], "f": date_from, "t": date_to, "a": rule["pool_account_id"],
         "c": rule["pool_cost_center_id"]})
    if not pool_rows:
        raise Invalid("There is nothing in this pool for the period — it may already have been allocated.",
                      code="nothing_to_allocate")
    weights, basis = await _driver_weights(tx, rule, targets, date_from=date_from, date_to=date_to)
    if sum(weights) <= 0:
        raise Invalid(f"The '{rule['driver']}' driver gives every target a weight of zero for this period.",
                      code="no_allocation_basis")

    jb = JournalBuilder(
        entry_date=posting_date, entity_id=rule["entity_id"], entry_type="adjustment", source_type="cost_allocation",
        narration=f"Overhead allocation · {rule['name']} · {date_from.isoformat()} to {date_to.isoformat()}",
        metadata={"allocation_rule_id": str(rule["id"]), "driver": rule["driver"],
                  "date_from": date_from.isoformat(), "date_to": date_to.isoformat()})
    per_account: list[dict[str, Any]] = []
    by_target = [0] * len(targets)
    pool_total = 0
    for row in sorted(pool_rows, key=lambda r: accounts[r["account_id"]]["code"]):
        account = accounts[row["account_id"]]
        net = int(row["net"])
        parts = allocate(net, weights)
        assert sum(parts) == net
        for index, part in enumerate(parts):
            jb.debit(account["id"], part, cost_center_id=targets[index]["cost_center_id"],
                     memo=f"Allocated from {rule['pool_cost_center_code'] or 'unassigned'}")
            by_target[index] += part
        jb.credit(account["id"], net, cost_center_id=rule["pool_cost_center_id"], memo=f"Allocated out · {rule['name']}"[:500])
        pool_total += net
        per_account.append({**account_ref(account, net), "parts_minor": parts})
    journal = jb.build()
    if len(journal.lines) > MAX_JOURNAL_LINES:
        raise Invalid("This allocation would need more than 2,000 journal lines. Narrow the pool or the period.",
                      code="allocation_too_large")
    proposal: dict[str, Any] = runs.jsonable({
        "rule": {"id": rule["id"], "name": rule["name"], "driver": rule["driver"], "entity_id": rule["entity_id"],
                 "pool_account_id": rule["pool_account_id"], "pool_cost_center_id": rule["pool_cost_center_id"]},
        "date_from": date_from, "date_to": date_to, "entry_date": posting_date,
        "pool_minor": pool_total, "driver_basis": basis,
        "targets": [{"cost_center_id": t["cost_center_id"], "code": t["code"], "name": t["name"],
                     "weight": weights[i], "share_bps": bps(weights[i], sum(weights)), "amount_minor": by_target[i]}
                    for i, t in enumerate(targets)],
        "accounts": per_account,
        "journal": journal.model_dump(mode="json"),
        "checks": {"parts_sum_to_pool": sum(by_target) == pool_total, "difference_minor": sum(by_target) - pool_total,
                   "journal_total_minor": journal.total_minor},
    })
    return proposal


async def preview_allocation(tx: Tx, p: Principal, rule_id: uuid.UUID, *, date_from: date, date_to: date,
                             entry_date: date | None) -> dict[str, Any]:
    rule = await get_rule(tx, p, rule_id)
    return await compute_allocation(tx, rule, date_from=date_from, date_to=date_to, entry_date=entry_date)


async def run_allocation(tx: Tx, p: Principal, rule_id: uuid.UUID, body: AllocationRunIn) -> dict[str, Any]:
    rule = await get_rule(tx, p, rule_id, for_update=True)
    proposal = await compute_allocation(tx, rule, date_from=body.date_from, date_to=body.date_to,
                                        entry_date=body.entry_date)
    return await runs.submit(
        tx, p, kind="cost_allocation", ref_id=rule["id"], entity_id=rule["entity_id"],
        title=f"Overhead allocation · {rule['name']} · {body.date_from.isoformat()} to {body.date_to.isoformat()}",
        entry_date=date.fromisoformat(proposal["entry_date"]), period_start=body.date_from, period_end=body.date_to,
        dedupe_key=f"cost_allocation:{rule['id']}:{body.date_from.isoformat()}:{body.date_to.isoformat()}",
        amount_minor=abs(proposal["checks"]["journal_total_minor"]),
        summary={"rule": rule["name"], "pool_minor": proposal["pool_minor"], "driver": rule["driver"],
                 "targets": [{"code": t["code"], "amount_minor": t["amount_minor"]} for t in proposal["targets"]]},
        payload={"proposal": proposal})


@runs.poster("cost_allocation")
async def _post_allocation(tx: Tx, run: dict[str, Any], request: dict[str, Any], actor: Principal | None) -> None:
    proposal = run["payload"]["proposal"]
    rule = await tx.fetch_one(
        "SELECT r.*, n.code AS pool_cost_center_code FROM allocation_rules r "
        "LEFT JOIN org_nodes n ON n.org_id = r.org_id AND n.id = r.pool_cost_center_id "
        "WHERE r.org_id = app.current_org() AND r.id = %(i)s FOR UPDATE OF r", {"i": run["ref_id"]})
    if rule is None:
        raise runs.books_changed()
    rule["targets"] = await _targets(tx, rule["id"])
    period = {"date_from": date.fromisoformat(proposal["date_from"]), "date_to": date.fromisoformat(proposal["date_to"]),
              "entry_date": date.fromisoformat(proposal["entry_date"])}
    try:
        fresh = await compute_allocation(tx, rule, **period)
    except AppError as exc:  # the pool was emptied, the rule archived, a target locked...
        raise runs.books_changed() from exc
    if fresh != proposal:
        raise runs.books_changed()
    journal = {**proposal["journal"], "source_id": str(run["id"]), "idempotency_key": f"cost_allocation:{run['id']}"}
    await runs.post_journal(tx, run, request, journal,
                            allow_soft_closed=bool(actor and actor.can("ledger.periods.manage")))
    # Post-condition, checked while this transaction holds the ledger's append lock: the pool is empty.
    try:
        await compute_allocation(tx, rule, **period)
    except Invalid as exc:
        if exc.code != "nothing_to_allocate":
            raise
    else:
        raise runs.books_changed()
