"""Management accounting: trend, burn, runway, forecast, scenarios, ratios, home dashboard.

Every number is integer arithmetic over ledger lines and is returned with the method that
produced it. Nothing here is estimated by a model, and the same ledger always yields the
same output (no timestamps, no randomness, stable ordering).

Definitions (cash basis, the way a founder reads a bank statement)
  cash in     money received from operating and investing activities in a month
  gross burn  money paid out for operating and investing activities in a month
  net burn    gross burn − cash in
  financing   equity and loan movements — shown, but never counted as burn or as income
  Cash movements are classified the same way as the cash-flow statement: each entry that
  touches a cash account is explained by its non-cash lines, grouped by the cash-flow
  category of their accounts and netted per entry (a receipt net of TDS is one inflow).

Averages
  The baseline window is the three most recent COMPLETE calendar months before the as-of
  month (fewer when the books are younger; the month-to-date figures when there is no
  complete month yet — flagged ``partial_month``). Averages are rounded half-up to the paisa.
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, StringConstraints, model_validator

from koshai.core.db import Tx
from koshai.core.deps import Principal
from koshai.core.errors import Invalid, NotFound
from koshai.core.money import MAX_MINOR, round_half_up
from koshai.modules.accounting import common
from koshai.modules.accounting.common import (
    EXPENSE_SECTIONS,
    SECTION_LABELS,
    account_ref,
    add_months,
    fmt_x100,
    month_end,
    month_range,
    month_start,
    natural,
    ratio,
    section_of,
    today_ist,
    x100,
)
from koshai.modules.approvals import engine as approvals
from koshai.modules.ledger import reports as ledger_reports
from koshai.modules.ledger.coa import NON_CURRENT_SUBTYPES, QUICK_ASSET_SUBTYPES

BASELINE_MONTHS = 3
DEBT_SUBTYPES = frozenset({"loan_long", "director_loan"})
CHAIN_FULL_VERIFY_LIMIT = 5000  # entries; above this the dashboard does the O(1) head check only


def _avg(total: int, n: int) -> int:
    return 0 if n == 0 else round_half_up(Decimal(total) / n)


# ---------------------------------------------------------------------------------------
# Monthly actuals (three grouped queries, any number of months)
# ---------------------------------------------------------------------------------------


def _blank_month(month: date) -> dict[str, Any]:
    return {"month": month, "revenue_minor": 0, "other_income_minor": 0,
            "expenses": {key: 0 for key in EXPENSE_SECTIONS}, "total_expense_minor": 0, "net_profit_minor": 0,
            "cash_in_minor": 0, "gross_burn_minor": 0, "net_burn_minor": 0,
            "financing_in_minor": 0, "financing_out_minor": 0, "net_cash_flow_minor": 0, "cash_closing_minor": 0,
            "is_partial": False}


async def monthly_actuals(tx: Tx, *, first: date, as_of: date, entities: list[uuid.UUID] | None) -> list[dict[str, Any]]:
    """One row per calendar month from ``first`` to the month of ``as_of`` (data through ``as_of``)."""
    months = month_range(first, as_of)
    series = {m: _blank_month(m) for m in months}
    accounts = await common.load_accounts(tx)
    params = {"f": months[0], "t": as_of, "e": entities}

    for row in await tx.fetch_all(
            "SELECT date_trunc('month', l.entry_date)::date AS month, l.account_id, "
            "       sum(l.debit_minor)::bigint AS d, sum(l.credit_minor)::bigint AS c "
            "FROM ledger_lines l JOIN accounts a ON a.org_id = l.org_id AND a.id = l.account_id "
            "WHERE l.org_id = app.current_org() AND a.type IN ('income', 'expense') AND l.entry_type <> 'closing' "
            "AND l.entry_date BETWEEN %(f)s AND %(t)s AND (%(e)s::uuid[] IS NULL OR l.entity_id = ANY (%(e)s)) "
            "GROUP BY 1, 2", params):
        account = accounts[row["account_id"]]
        amount = natural(account["type"], int(row["d"]), int(row["c"]))
        item = series[row["month"]]
        section = section_of(account)
        if section == "revenue":
            item["revenue_minor"] += amount
        elif section == "other_income":
            item["other_income_minor"] += amount
        else:
            item["expenses"][section] += amount

    for row in await tx.fetch_all(
            "WITH per_entry AS ("
            "  SELECT l.entry_id, l.entry_date, a.cash_flow_category AS category, "
            "         sum(l.credit_minor - l.debit_minor)::bigint AS net "
            "    FROM ledger_lines l JOIN accounts a ON a.org_id = l.org_id AND a.id = l.account_id "
            "   WHERE l.org_id = app.current_org() AND NOT a.is_cash "
            "     AND l.entry_date BETWEEN %(f)s AND %(t)s AND (%(e)s::uuid[] IS NULL OR l.entity_id = ANY (%(e)s)) "
            "     AND EXISTS (SELECT 1 FROM ledger_lines c JOIN accounts ca ON ca.org_id = c.org_id AND ca.id = c.account_id "
            "                  WHERE c.org_id = l.org_id AND c.entry_id = l.entry_id AND ca.is_cash) "
            "   GROUP BY l.entry_id, l.entry_date, a.cash_flow_category) "
            "SELECT date_trunc('month', entry_date)::date AS month, category, "
            "       coalesce(sum(net) FILTER (WHERE net > 0), 0)::bigint AS inflow, "
            "       coalesce(-sum(net) FILTER (WHERE net < 0), 0)::bigint AS outflow "
            "FROM per_entry GROUP BY 1, 2", params):
        item = series[row["month"]]
        inflow, outflow = int(row["inflow"]), int(row["outflow"])
        if row["category"] == "financing":
            item["financing_in_minor"] += inflow
            item["financing_out_minor"] += outflow
        else:
            item["cash_in_minor"] += inflow
            item["gross_burn_minor"] += outflow

    cash_rows = await tx.fetch_all(
        "SELECT CASE WHEN l.entry_date < %(f)s THEN NULL ELSE date_trunc('month', l.entry_date)::date END AS month, "
        "       sum(l.debit_minor - l.credit_minor)::bigint AS delta "
        "FROM ledger_lines l JOIN accounts a ON a.org_id = l.org_id AND a.id = l.account_id "
        "WHERE l.org_id = app.current_org() AND a.is_cash AND l.entry_date <= %(t)s "
        "AND (%(e)s::uuid[] IS NULL OR l.entity_id = ANY (%(e)s)) GROUP BY 1", params)
    deltas = {row["month"]: int(row["delta"]) for row in cash_rows}
    running = deltas.get(None, 0)

    for month in months:
        item = series[month]
        item["total_expense_minor"] = sum(item["expenses"].values())
        item["net_profit_minor"] = item["revenue_minor"] + item["other_income_minor"] - item["total_expense_minor"]
        item["net_burn_minor"] = item["gross_burn_minor"] - item["cash_in_minor"]
        item["net_cash_flow_minor"] = (item["cash_in_minor"] - item["gross_burn_minor"]
                                       + item["financing_in_minor"] - item["financing_out_minor"])
        running += deltas.get(month, 0)
        item["cash_closing_minor"] = running
        item["is_partial"] = month == month_start(as_of) and as_of < month_end(month)
    return [series[m] for m in months]


async def first_activity_month(tx: Tx, entities: list[uuid.UUID] | None) -> date | None:
    first = await tx.fetch_val(
        "SELECT min(entry_date) FROM journal_entries WHERE org_id = app.current_org() "
        "AND (%(e)s::uuid[] IS NULL OR entity_id = ANY (%(e)s))", {"e": entities})
    return month_start(first) if first else None


# ---------------------------------------------------------------------------------------
# Burn & runway
# ---------------------------------------------------------------------------------------


def baseline_window(series: list[dict[str, Any]], as_of: date, first_month: date | None) -> tuple[list[dict[str, Any]], bool]:
    """(window months, partial?) — the last three complete months, or the month to date."""
    current = month_start(as_of)
    if first_month is None:
        return [], False
    complete = [m for m in series if first_month <= m["month"] < current]
    if complete:
        return complete[-BASELINE_MONTHS:], False
    return [m for m in series if m["month"] == current], True


def runway_figure(cash: int, net_burn: int, *, recorded: bool = True) -> dict[str, Any]:
    """Months of cash left at the average net burn. ``None`` when the business is not burning cash.

    ``recorded`` is False for books without a single entry: no burn there means nothing is known, not that all is well.
    """
    formula = "cash and bank balance ÷ average monthly net burn"
    if not recorded:
        return {**ratio("runway", "Runway", "months", cash, net_burn, formula, undefined=True,
                        reason="nothing_recorded"), "status": "nothing_recorded"}
    if net_burn <= 0:
        return {**ratio("runway", "Runway", "months", cash, net_burn, formula, undefined=True,
                        reason="not_burning_cash"), "status": "not_burning_cash"}
    if cash <= 0:
        out = ratio("runway", "Runway", "months", 0, net_burn, formula)
        return {**out, "numerator_minor": cash, "status": "out_of_cash"}
    return {**ratio("runway", "Runway", "months", cash, net_burn, formula), "status": "burning"}


def burn_summary(series: list[dict[str, Any]], as_of: date, first_month: date | None, cash: int) -> dict[str, Any]:
    window, partial = baseline_window(series, as_of, first_month)
    n = len(window)
    gross = _avg(sum(m["gross_burn_minor"] for m in window), n)
    cash_in = _avg(sum(m["cash_in_minor"] for m in window), n)
    net = gross - cash_in
    runway = runway_figure(cash, net, recorded=first_month is not None)
    return {
        "as_of": as_of, "cash_minor": cash, "gross_burn_minor": gross, "cash_in_minor": cash_in, "net_burn_minor": net,
        "runway_months": runway["value"], "runway_months_x100": runway["value_x100"], "runway_status": runway["status"],
        "runway": runway,
        "window": [{"month": m["month"], "cash_in_minor": m["cash_in_minor"], "gross_burn_minor": m["gross_burn_minor"],
                    "net_burn_minor": m["net_burn_minor"], "financing_net_minor": m["financing_in_minor"] - m["financing_out_minor"]}
                   for m in window],
        "method": {
            "basis": "cash",
            "window_months": n, "partial_month": partial,
            "window_rule": "the three most recent complete calendar months before the as-of month; fewer when the "
                           "books are younger; the month to date when no complete month exists",
            "gross_burn": "average monthly cash paid out for operating and investing activities",
            "net_burn": "gross burn − average monthly cash received from operating and investing activities",
            "runway": "cash and bank balance as of the as-of date ÷ net burn, in months; null when net burn ≤ 0",
            "excluded": "financing cash flows (equity, loans) are neither burn nor income",
            "rounding": "averages half-up to the paisa; runway half-up to two decimals",
        },
    }


# ---------------------------------------------------------------------------------------
# Trend & burn endpoints
# ---------------------------------------------------------------------------------------


async def trend(tx: Tx, p: Principal, *, months: int, as_of: date | None, entity_id: uuid.UUID | None) -> dict[str, Any]:
    as_of = as_of or today_ist()
    entities = common.entity_filter(p, entity_id)
    series = await monthly_actuals(tx, first=add_months(as_of, -(months - 1)), as_of=as_of, entities=entities)
    totals = {"revenue_minor": sum(m["revenue_minor"] for m in series),
              "other_income_minor": sum(m["other_income_minor"] for m in series),
              "total_expense_minor": sum(m["total_expense_minor"] for m in series),
              "net_profit_minor": sum(m["net_profit_minor"] for m in series),
              "cash_in_minor": sum(m["cash_in_minor"] for m in series),
              "gross_burn_minor": sum(m["gross_burn_minor"] for m in series)}
    return {"as_of": as_of, "entity_id": entity_id, "months": series, "totals": totals,
            "sections": {key: SECTION_LABELS[key] for key in EXPENSE_SECTIONS}}


async def burn(tx: Tx, p: Principal, *, as_of: date | None, entity_id: uuid.UUID | None) -> dict[str, Any]:
    as_of = as_of or today_ist()
    entities = common.entity_filter(p, entity_id)
    series = await monthly_actuals(tx, first=add_months(as_of, -BASELINE_MONTHS), as_of=as_of, entities=entities)
    return burn_summary(series, as_of, await first_activity_month(tx, entities), series[-1]["cash_closing_minor"])


# ---------------------------------------------------------------------------------------
# Forecast items (known future changes)
# ---------------------------------------------------------------------------------------


class ForecastItemIn(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
    kind: Literal["revenue", "expense", "cash_in", "cash_out"]
    section: Literal["cogs", "payroll", "opex", "depreciation", "interest", "other_expense"] | None = None
    amount_minor: int = Field(gt=0, le=MAX_MINOR)
    recurrence: Literal["monthly", "once"] = "monthly"
    start_month: date
    end_month: date | None = None
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None

    @model_validator(mode="after")
    def _shape(self) -> ForecastItemIn:
        if self.kind == "expense" and self.section is None:
            self.section = "opex"
        if self.kind != "expense" and self.section is not None:
            raise ValueError("only expense items belong to a P&L section")
        if self.start_month.day != 1 or (self.end_month is not None and self.end_month.day != 1):
            raise ValueError("months must be the first day of a month (YYYY-MM-01)")
        if self.end_month is not None and self.end_month < self.start_month:
            raise ValueError("end_month is before start_month")
        if self.recurrence == "once":
            self.end_month = self.start_month
        return self


async def list_forecast_items(tx: Tx, *, include_archived: bool = False) -> dict[str, Any]:
    rows = await tx.fetch_all(
        "SELECT id, name, kind, section, amount_minor, recurrence, start_month, end_month, note, status, created_at, "
        "updated_at FROM forecast_items WHERE org_id = app.current_org() AND (%(all)s OR status = 'active') "
        "ORDER BY start_month, lower(name), id", {"all": include_archived})
    return {"items": rows, "total": len(rows)}


async def create_forecast_item(tx: Tx, p: Principal, body: ForecastItemIn) -> dict[str, Any]:
    row = await tx.fetch_one(
        "INSERT INTO forecast_items (org_id, name, kind, section, amount_minor, recurrence, start_month, end_month, note, created_by) "
        "VALUES (app.current_org(), %(name)s, %(kind)s, %(section)s, %(amount_minor)s, %(recurrence)s, %(start_month)s, "
        " %(end_month)s, %(note)s, %(u)s) RETURNING *", {**body.model_dump(), "u": p.user_id})
    assert row is not None
    await tx.audit("accounting.forecast_item_created", "forecast_item", row["id"],
                   {"name": body.name, "kind": body.kind, "amount_minor": body.amount_minor,
                    "start_month": body.start_month.isoformat()})
    return row


async def update_forecast_item(tx: Tx, item_id: uuid.UUID, body: ForecastItemIn) -> dict[str, Any]:
    row = await tx.fetch_one(
        "UPDATE forecast_items SET name = %(name)s, kind = %(kind)s, section = %(section)s, amount_minor = %(amount_minor)s, "
        "recurrence = %(recurrence)s, start_month = %(start_month)s, end_month = %(end_month)s, note = %(note)s "
        "WHERE org_id = app.current_org() AND id = %(i)s AND status = 'active' RETURNING *",
        {**body.model_dump(), "i": item_id})
    if row is None:
        raise NotFound("Forecast item not found.")
    await tx.audit("accounting.forecast_item_updated", "forecast_item", item_id,
                   {"name": body.name, "kind": body.kind, "amount_minor": body.amount_minor})
    return row


async def archive_forecast_item(tx: Tx, item_id: uuid.UUID) -> None:
    changed = await tx.execute(
        "UPDATE forecast_items SET status = 'archived' WHERE org_id = app.current_org() AND id = %(i)s AND status = 'active'",
        {"i": item_id})
    if not changed:
        raise NotFound("Forecast item not found.")
    await tx.audit("accounting.forecast_item_archived", "forecast_item", item_id)


def _item_applies(item: dict[str, Any], month: date) -> bool:
    if month < item["start_month"]:
        return False
    return item["end_month"] is None or month <= item["end_month"]


# ---------------------------------------------------------------------------------------
# Forecast & scenario
# ---------------------------------------------------------------------------------------


class Scenario(BaseModel):
    extra_monthly_cost_minor: int = Field(default=0, ge=-MAX_MINOR, le=MAX_MINOR)
    extra_monthly_revenue_minor: int = Field(default=0, ge=-MAX_MINOR, le=MAX_MINOR)
    one_off_cash_minor: int = Field(default=0, ge=-MAX_MINOR, le=MAX_MINOR)

    @property
    def is_empty(self) -> bool:
        return not (self.extra_monthly_cost_minor or self.extra_monthly_revenue_minor or self.one_off_cash_minor)


def _grow(amount: int, growth_bps: int) -> int:
    return round_half_up(Decimal(amount) * (10_000 + growth_bps) / 10_000)


def project(*, opening_cash: int, first_month: date, horizon: int, baseline: dict[str, Any],
            items: list[dict[str, Any]], revenue_growth_bps: int, scenario: Scenario | None) -> dict[str, Any]:
    """Roll the baseline forward month by month (pure). Returns the months and when cash runs out."""
    revenue = baseline["revenue_minor"]
    cash_in = baseline["cash_in_minor"]
    cash = opening_cash
    out: list[dict[str, Any]] = []
    cash_out_month: date | None = None
    for index in range(horizon):
        month = add_months(first_month, index)
        revenue = _grow(revenue, revenue_growth_bps)
        cash_in = _grow(cash_in, revenue_growth_bps)
        expenses = dict(baseline["expenses"])
        item_revenue = item_cash_in = item_cash_out = item_expense = 0
        applied: list[str] = []
        for item in items:
            if not _item_applies(item, month):
                continue
            applied.append(str(item["id"]))
            amount = int(item["amount_minor"])
            if item["kind"] == "revenue":
                item_revenue += amount
            elif item["kind"] == "expense":
                expenses[item["section"]] += amount
                item_expense += amount
            elif item["kind"] == "cash_in":
                item_cash_in += amount
            else:
                item_cash_out += amount
        month_revenue = revenue + item_revenue
        inflow = cash_in + item_revenue + item_cash_in
        outflow = baseline["gross_burn_minor"] + item_expense + item_cash_out
        if scenario is not None:
            month_revenue += scenario.extra_monthly_revenue_minor
            inflow += scenario.extra_monthly_revenue_minor
            expenses["opex"] += scenario.extra_monthly_cost_minor
            outflow += scenario.extra_monthly_cost_minor
            if index == 0:
                inflow += scenario.one_off_cash_minor
        total_expense = sum(expenses.values())
        opening = cash
        cash = opening + inflow - outflow
        if cash < 0 and cash_out_month is None:
            cash_out_month = month
        out.append({"month": month, "revenue_minor": month_revenue, "other_income_minor": baseline["other_income_minor"],
                    "expenses": expenses, "total_expense_minor": total_expense,
                    "net_profit_minor": month_revenue + baseline["other_income_minor"] - total_expense,
                    "cash_in_minor": inflow, "cash_out_minor": outflow, "net_cash_flow_minor": inflow - outflow,
                    "opening_cash_minor": opening, "closing_cash_minor": cash, "items_applied": applied})
    return {"months": out, "cash_out_month": cash_out_month,
            "months_until_cash_out": None if cash_out_month is None
            else next(i for i, m in enumerate(out) if m["month"] == cash_out_month),
            "closing_cash_minor": cash}


async def _forecast_inputs(tx: Tx, p: Principal, *, as_of: date, entity_id: uuid.UUID | None) -> dict[str, Any]:
    entities = common.entity_filter(p, entity_id)
    series = await monthly_actuals(tx, first=add_months(as_of, -BASELINE_MONTHS), as_of=as_of, entities=entities)
    first_month = await first_activity_month(tx, entities)
    window, partial = baseline_window(series, as_of, first_month)
    n = len(window)
    baseline: dict[str, Any] = {
        "revenue_minor": _avg(sum(m["revenue_minor"] for m in window), n),
        "other_income_minor": _avg(sum(m["other_income_minor"] for m in window), n),
        "expenses": {key: _avg(sum(m["expenses"][key] for m in window), n) for key in EXPENSE_SECTIONS},
        "cash_in_minor": _avg(sum(m["cash_in_minor"] for m in window), n),
        "gross_burn_minor": _avg(sum(m["gross_burn_minor"] for m in window), n),
    }
    baseline["total_expense_minor"] = sum(baseline["expenses"].values())
    baseline["net_burn_minor"] = baseline["gross_burn_minor"] - baseline["cash_in_minor"]
    current = month_start(as_of)
    if partial or not window:
        anchor, start = as_of, add_months(current, 1)
        opening_cash = series[-1]["cash_closing_minor"]
    else:
        anchor, start = current - timedelta(days=1), current
        opening_cash = series[-2]["cash_closing_minor"] if len(series) >= 2 else 0
    return {"entities": entities, "series": series, "window": window, "partial": partial, "baseline": baseline,
            "anchor": anchor, "start": start, "opening_cash": opening_cash, "cash_now": series[-1]["cash_closing_minor"],
            "first_month": first_month}


def _assumptions(inputs: dict[str, Any], items: list[dict[str, Any]], revenue_growth_bps: int) -> dict[str, Any]:
    return {
        "method": "trailing average of actuals, plus the known future items on file",
        "baseline_window": [{"month": m["month"], "revenue_minor": m["revenue_minor"],
                             "other_income_minor": m["other_income_minor"], "expenses": m["expenses"],
                             "cash_in_minor": m["cash_in_minor"], "gross_burn_minor": m["gross_burn_minor"]}
                            for m in inputs["window"]],
        "baseline_window_months": len(inputs["window"]), "partial_month": inputs["partial"],
        "insufficient_history": inputs["partial"] or not inputs["window"],
        "baseline": inputs["baseline"],
        "anchor_date": inputs["anchor"], "opening_cash_minor": inputs["opening_cash"],
        "revenue_growth_bps": revenue_growth_bps,
        "known_items": [{"id": i["id"], "name": i["name"], "kind": i["kind"], "section": i["section"],
                         "amount_minor": int(i["amount_minor"]), "recurrence": i["recurrence"],
                         "start_month": i["start_month"], "end_month": i["end_month"]} for i in items],
        "rules": [
            "Each P&L section repeats its average over the baseline window; revenue then compounds monthly by revenue_growth_bps.",
            "Cash received and cash paid repeat their baseline-window averages (operating and investing only); "
            "cash received grows with revenue.",
            "Known items are added on top: revenue items raise revenue and cash in; expense items raise their "
            "section and cash out; cash_in / cash_out items move cash only.",
            "Financing (equity, loans) is never forecast — add a cash_in item for a committed round.",
            "The forecast starts the day after the anchor date and rolls cash forward from the balance on that date.",
            "All amounts are rounded half-up to the paisa at each step.",
        ],
    }


async def _active_items(tx: Tx) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = (await list_forecast_items(tx))["items"]
    return items


async def forecast(tx: Tx, p: Principal, *, months: int, as_of: date | None, entity_id: uuid.UUID | None,
                   revenue_growth_bps: int) -> dict[str, Any]:
    as_of = as_of or today_ist()
    inputs = await _forecast_inputs(tx, p, as_of=as_of, entity_id=entity_id)
    items = await _active_items(tx)
    projection = project(opening_cash=inputs["opening_cash"], first_month=inputs["start"], horizon=months,
                         baseline=inputs["baseline"], items=items, revenue_growth_bps=revenue_growth_bps, scenario=None)
    totals = {"revenue_minor": sum(m["revenue_minor"] for m in projection["months"]),
              "total_expense_minor": sum(m["total_expense_minor"] for m in projection["months"]),
              "net_profit_minor": sum(m["net_profit_minor"] for m in projection["months"]),
              "net_cash_flow_minor": sum(m["net_cash_flow_minor"] for m in projection["months"])}
    return {"as_of": as_of, "entity_id": entity_id, "horizon_months": months, "months": projection["months"],
            "totals": totals, "cash_out_month": projection["cash_out_month"],
            "months_until_cash_out": projection["months_until_cash_out"],
            "closing_cash_minor": projection["closing_cash_minor"],
            "assumptions": _assumptions(inputs, items, revenue_growth_bps)}


async def scenario(tx: Tx, p: Principal, *, change: Scenario, months: int, as_of: date | None,
                   entity_id: uuid.UUID | None, revenue_growth_bps: int) -> dict[str, Any]:
    """What a change in monthly cost / revenue or a one-off cash event does to burn and runway."""
    as_of = as_of or today_ist()
    inputs = await _forecast_inputs(tx, p, as_of=as_of, entity_id=entity_id)
    items = await _active_items(tx)
    cash, net_burn = inputs["cash_now"], inputs["baseline"]["net_burn_minor"]
    recorded = inputs["first_month"] is not None
    base_runway = runway_figure(cash, net_burn, recorded=recorded)
    new_cash = cash + change.one_off_cash_minor
    new_burn = net_burn + change.extra_monthly_cost_minor - change.extra_monthly_revenue_minor
    new_runway = runway_figure(new_cash, new_burn, recorded=recorded or new_cash != cash or new_burn != net_burn)
    delta = None
    if base_runway["value_x100"] is not None and new_runway["value_x100"] is not None:
        delta = new_runway["value_x100"] - base_runway["value_x100"]

    def run(with_change: Scenario | None) -> dict[str, Any]:
        result = project(opening_cash=inputs["opening_cash"], first_month=inputs["start"], horizon=months,
                         baseline=inputs["baseline"], items=items, revenue_growth_bps=revenue_growth_bps,
                         scenario=with_change)
        return {"cash_out_month": result["cash_out_month"], "months_until_cash_out": result["months_until_cash_out"],
                "closing_cash_minor": result["closing_cash_minor"],
                "cash_by_month": [{"month": m["month"], "closing_cash_minor": m["closing_cash_minor"]}
                                  for m in result["months"]]}

    return {
        "as_of": as_of, "entity_id": entity_id, "change": change.model_dump(),
        "baseline": {"cash_minor": cash, "net_burn_minor": net_burn, "gross_burn_minor": inputs["baseline"]["gross_burn_minor"],
                     "runway_months": base_runway["value"], "runway_status": base_runway["status"],
                     "runway": base_runway, "projection": run(None)},
        "scenario": {"cash_minor": new_cash, "net_burn_minor": new_burn,
                     "gross_burn_minor": inputs["baseline"]["gross_burn_minor"] + change.extra_monthly_cost_minor,
                     "runway_months": new_runway["value"], "runway_status": new_runway["status"],
                     "runway": new_runway, "projection": run(change)},
        "impact": {"runway_months_delta": fmt_x100(delta), "runway_months_delta_x100": delta,
                   "net_burn_delta_minor": new_burn - net_burn, "cash_delta_minor": change.one_off_cash_minor},
        "method": {
            "runway": "(cash + one-off cash) ÷ (average net burn + extra monthly cost − extra monthly revenue)",
            "one_off_cash": "applied immediately to the cash balance, and to the first projected month",
            "extra_monthly_cost": "added to cash out (and to operating expenses) every projected month",
            "extra_monthly_revenue": "added to cash in (and to revenue) every projected month",
            "null_runway": "runway is null when the business is not burning cash",
        },
        "assumptions": _assumptions(inputs, items, revenue_growth_bps),
    }


# ---------------------------------------------------------------------------------------
# Ratios
# ---------------------------------------------------------------------------------------


async def _balances(tx: Tx, as_of: date, entities: list[uuid.UUID] | None) -> dict[uuid.UUID, tuple[int, int]]:
    rows = await tx.fetch_all(
        "SELECT l.account_id, sum(l.debit_minor)::bigint AS d, sum(l.credit_minor)::bigint AS c FROM ledger_lines l "
        "WHERE l.org_id = app.current_org() AND l.entry_date <= %(t)s "
        "AND (%(e)s::uuid[] IS NULL OR l.entity_id = ANY (%(e)s)) GROUP BY l.account_id", {"t": as_of, "e": entities})
    return {r["account_id"]: (int(r["d"]), int(r["c"])) for r in rows}


async def _period_totals(tx: Tx, date_from: date, date_to: date, entities: list[uuid.UUID] | None,
                         accounts: dict[uuid.UUID, dict[str, Any]]) -> dict[uuid.UUID, int]:
    rows = await tx.fetch_all(
        "SELECT l.account_id, sum(l.debit_minor)::bigint AS d, sum(l.credit_minor)::bigint AS c "
        "FROM ledger_lines l JOIN accounts a ON a.org_id = l.org_id AND a.id = l.account_id "
        "WHERE l.org_id = app.current_org() AND a.type IN ('income', 'expense') AND l.entry_type <> 'closing' "
        "AND l.entry_date BETWEEN %(f)s AND %(t)s AND (%(e)s::uuid[] IS NULL OR l.entity_id = ANY (%(e)s)) "
        "GROUP BY l.account_id", {"f": date_from, "t": date_to, "e": entities})
    return {r["account_id"]: natural(accounts[r["account_id"]]["type"], int(r["d"]), int(r["c"])) for r in rows}


def _part(label: str, lines: list[dict[str, Any]], sign: int = 1) -> dict[str, Any]:
    lines = sorted((line for line in lines if line["amount_minor"] != 0), key=lambda r: r["code"])
    return {"label": label, "sign": sign, "amount_minor": sum(line["amount_minor"] for line in lines), "accounts": lines}


def _total(parts: list[dict[str, Any]]) -> int:
    return sum(part["sign"] * part["amount_minor"] for part in parts)


async def ratios(tx: Tx, p: Principal, *, as_of: date | None, date_from: date | None, entity_id: uuid.UUID | None) -> dict[str, Any]:
    as_of = as_of or today_ist()
    entities = common.entity_filter(p, entity_id)
    accounts = await common.load_accounts(tx)
    period_from = date_from or await ledger_reports.fiscal_year_start(tx, as_of)
    if period_from > as_of:
        raise Invalid("The start date is after the as-of date.")
    days = (as_of - period_from).days + 1

    balances = await _balances(tx, as_of, entities)
    groups: dict[str, list[dict[str, Any]]] = {k: [] for k in (
        "current_assets", "quick_assets", "current_liabilities", "debt", "equity", "receivables", "payables", "cash")}
    earnings = 0
    for account_id, (debit, credit) in balances.items():
        account = accounts[account_id]
        amount = natural(account["type"], debit, credit)
        line = account_ref(account, amount)
        typ, subtype = account["type"], account["subtype"]
        if typ in ("income", "expense"):
            earnings += amount if typ == "income" else -amount
        elif typ == "asset":
            if subtype not in NON_CURRENT_SUBTYPES:
                groups["current_assets"].append(line)
            if subtype in QUICK_ASSET_SUBTYPES:
                groups["quick_assets"].append(line)
            if subtype == "receivable":
                groups["receivables"].append(line)
            if account["is_cash"]:
                groups["cash"].append(line)
        elif typ == "liability":
            if subtype not in NON_CURRENT_SUBTYPES:
                groups["current_liabilities"].append(line)
            if subtype in DEBT_SUBTYPES:
                groups["debt"].append(line)
            if subtype == "payable":
                groups["payables"].append(line)
        else:
            groups["equity"].append(line)
    if earnings:
        groups["equity"].append({"account_id": None, "code": "—", "name": "Current period earnings", "amount_minor": earnings})

    totals = await _period_totals(tx, period_from, as_of, entities, accounts)
    by_section: dict[str, list[dict[str, Any]]] = {key: [] for key in SECTION_LABELS}
    for account_id, amount in totals.items():
        by_section[section_of(accounts[account_id])].append(account_ref(accounts[account_id], amount))

    def sec(key: str, sign: int = 1) -> dict[str, Any]:
        return _part(SECTION_LABELS[key], by_section[key], sign)

    revenue = [sec("revenue")]
    gross = [sec("revenue"), sec("cogs", -1)]
    ebitda = [*gross, sec("payroll", -1), sec("opex", -1)]
    net = [*ebitda, sec("depreciation", -1), sec("interest", -1), sec("other_income"), sec("other_expense", -1)]
    purchases = [sec("cogs"), sec("opex")]
    current_assets = [_part("Current assets", groups["current_assets"])]
    quick_assets = [_part("Cash, bank and receivables", groups["quick_assets"])]
    current_liabilities = [_part("Current liabilities", groups["current_liabilities"])]
    debt = [_part("Borrowings", groups["debt"])]
    equity = [_part("Equity including current earnings", groups["equity"])]
    receivables = [_part("Trade receivables", groups["receivables"])]
    payables = [_part("Trade payables", groups["payables"])]

    def build(key: str, label: str, unit: str, num: list[dict[str, Any]], den: list[dict[str, Any]], formula: str,
              factor: int = 1) -> dict[str, Any]:
        return ratio(key, label, unit, _total(num), _total(den), formula, factor=factor,
                     components={"numerator": num, "denominator": den})

    # Burn-based ratios share the dashboard's definitions.
    series = await monthly_actuals(tx, first=add_months(as_of, -2 * BASELINE_MONTHS), as_of=as_of, entities=entities)
    first_month = await first_activity_month(tx, entities)
    cash = _total([_part("Cash and bank", groups["cash"])])
    burn_info = burn_summary(series, as_of, first_month, cash)
    window, partial = baseline_window(series, as_of, first_month)
    previous: list[dict[str, Any]] = []
    if window and not partial and first_month is not None:
        earliest = min(m["month"] for m in window)
        previous = [m for m in series if first_month <= m["month"] < earliest][-len(window):]
    window_revenue = sum(m["revenue_minor"] for m in window)
    previous_revenue = sum(m["revenue_minor"] for m in previous)
    net_burn_total = sum(m["net_burn_minor"] for m in window)
    net_new_revenue = window_revenue - previous_revenue
    burn_formula = ("net cash burn over the baseline window ÷ (revenue in that window − revenue in the equally long "
                    "window before it)")
    burn_components = {"numerator": [{"label": "Net burn in window", "sign": 1, "amount_minor": net_burn_total,
                                      "months": sorted(m["month"].isoformat() for m in window)}],
                       "denominator": [{"label": "Revenue in window", "sign": 1, "amount_minor": window_revenue},
                                       {"label": "Revenue in previous window", "sign": -1, "amount_minor": previous_revenue,
                                        "months": sorted(m["month"].isoformat() for m in previous)}]}
    if not previous or len(previous) < len(window):
        burn_multiple = ratio("burn_multiple", "Burn multiple", "x", net_burn_total, net_new_revenue, burn_formula,
                              components=burn_components, undefined=True, reason="insufficient_history")
    elif net_new_revenue <= 0:
        burn_multiple = ratio("burn_multiple", "Burn multiple", "x", net_burn_total, net_new_revenue, burn_formula,
                              components=burn_components, undefined=True,
                              reason="denominator_is_zero" if net_new_revenue == 0 else "revenue_did_not_grow")
    else:
        burn_multiple = ratio("burn_multiple", "Burn multiple", "x", net_burn_total, net_new_revenue, burn_formula,
                              components=burn_components)

    runway = {**burn_info["runway"], "components": {
        "numerator": [_part("Cash and bank", groups["cash"])],
        "denominator": [{"label": "Average monthly net burn", "sign": 1, "amount_minor": burn_info["net_burn_minor"],
                         "window": burn_info["window"]}]}}

    items = [
        build("current_ratio", "Current ratio", "x", current_assets, current_liabilities,
              "current assets ÷ current liabilities"),
        build("quick_ratio", "Quick ratio", "x", quick_assets, current_liabilities,
              "(cash + bank + trade receivables) ÷ current liabilities"),
        build("debt_to_equity", "Debt to equity", "x", debt, equity,
              "borrowings (loans, director loans) ÷ total equity including current earnings"),
        build("gross_margin", "Gross margin", "percent", gross, revenue, "(revenue − cost of revenue) ÷ revenue × 100", 100),
        build("ebitda_margin", "EBITDA margin", "percent", ebitda, revenue,
              "(revenue − cost of revenue − people − operating expenses) ÷ revenue × 100", 100),
        build("net_margin", "Net margin", "percent", net, revenue, "net profit ÷ revenue × 100", 100),
        burn_multiple,
        runway,
        build("dso", "Days sales outstanding", "days", receivables, revenue,
              f"trade receivables ÷ revenue for the period × {days} days", days),
        build("dpo", "Days payables outstanding", "days", payables, purchases,
              f"trade payables ÷ (cost of revenue + operating expenses) for the period × {days} days", days),
    ]
    return {"as_of": as_of, "period": {"date_from": period_from, "date_to": as_of, "days": days}, "entity_id": entity_id,
            "ratios": items, "by_key": {item["key"]: item["value"] for item in items},
            "note": "A dash means the ratio cannot be worked out from these figures; the card says why."}


# ---------------------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------------------


async def chain_status(tx: Tx) -> dict[str, Any]:
    """Tamper check for the home screen: full verification for small ledgers, O(1) head check beyond that
    (GET /ledger/verify always does the full, twice-over verification)."""
    head = await tx.fetch_one(
        "SELECT (SELECT count(*) FROM journal_entries e WHERE e.org_id = app.current_org()) AS entries, "
        "       (SELECT coalesce(max(e.seq), 0) FROM journal_entries e WHERE e.org_id = app.current_org()) AS max_seq, "
        "       coalesce((SELECT h.seq FROM chain_heads h WHERE h.org_id = app.current_org() AND h.chain = 'ledger'), 0) AS head_seq, "
        "       coalesce((SELECT h.hash = e.entry_hash FROM chain_heads h JOIN journal_entries e "
        "                   ON e.org_id = h.org_id AND e.seq = h.seq "
        "                  WHERE h.org_id = app.current_org() AND h.chain = 'ledger'), "
        "                (SELECT count(*) = 0 FROM journal_entries e WHERE e.org_id = app.current_org())) AS head_matches")
    assert head is not None
    entries, max_seq, head_seq = int(head["entries"]), int(head["max_seq"]), int(head["head_seq"])
    structural = entries == max_seq == head_seq and bool(head["head_matches"])
    if entries > CHAIN_FULL_VERIFY_LIMIT:
        return {"ok": structural, "mode": "head", "entries": entries, "checked": 0, "first_bad_seq": None,
                "note": "Large ledger: head and sequence check only. Run the full verification from the Trust Console."}
    full = await tx.fetch_one("SELECT * FROM app.verify_ledger_chain()")
    assert full is not None
    return {"ok": bool(full["ok"]) and structural, "mode": "full", "entries": entries, "checked": int(full["checked"]),
            "first_bad_seq": full["first_bad_seq"], "note": None}


async def dashboard(tx: Tx, p: Principal, *, as_of: date | None, entity_id: uuid.UUID | None, top: int) -> dict[str, Any]:
    as_of = as_of or today_ist()
    entities = common.entity_filter(p, entity_id)
    accounts = await common.load_accounts(tx)
    fy_start = await ledger_reports.fiscal_year_start(tx, as_of)
    current = month_start(as_of)

    series = await monthly_actuals(tx, first=min(add_months(as_of, -11), fy_start), as_of=as_of, entities=entities)
    trend_months = [m for m in series if m["month"] >= add_months(as_of, -11)]

    def window_totals(first: date) -> dict[str, int]:
        months = [m for m in series if m["month"] >= first]
        revenue = sum(m["revenue_minor"] for m in months)
        other = sum(m["other_income_minor"] for m in months)
        expense = sum(m["total_expense_minor"] for m in months)
        return {"revenue_minor": revenue, "other_income_minor": other, "income_minor": revenue + other,
                "expense_minor": expense, "net_profit_minor": revenue + other - expense}

    balances = await _balances(tx, as_of, entities)
    cash_lines, receivable_lines, payable_lines = [], [], []
    for account_id, (debit, credit) in balances.items():
        account = accounts[account_id]
        line = account_ref(account, natural(account["type"], debit, credit))
        if account["is_cash"]:
            cash_lines.append(line)
        elif account["type"] == "asset" and account["subtype"] == "receivable":
            receivable_lines.append(line)
        elif account["type"] == "liability" and account["subtype"] == "payable":
            payable_lines.append(line)
    cash = _part("Cash and bank", cash_lines)
    receivables = _part("Trade receivables", receivable_lines)
    payables = _part("Trade payables", payable_lines)

    expense_rows = await tx.fetch_all(
        "SELECT l.account_id, sum(l.debit_minor - l.credit_minor)::bigint AS fytd, "
        "       coalesce(sum(l.debit_minor - l.credit_minor) FILTER (WHERE l.entry_date >= %(m)s), 0)::bigint AS mtd "
        "FROM ledger_lines l JOIN accounts a ON a.org_id = l.org_id AND a.id = l.account_id "
        "WHERE l.org_id = app.current_org() AND a.type = 'expense' AND l.entry_type <> 'closing' "
        "AND l.entry_date BETWEEN %(f)s AND %(t)s AND (%(e)s::uuid[] IS NULL OR l.entity_id = ANY (%(e)s)) "
        "GROUP BY l.account_id HAVING sum(l.debit_minor - l.credit_minor) <> 0",
        {"f": fy_start, "t": as_of, "m": current, "e": entities})
    fytd = window_totals(fy_start)
    top_expenses = sorted(
        ({"account_id": r["account_id"], "code": accounts[r["account_id"]]["code"], "name": accounts[r["account_id"]]["name"],
          "section": section_of(accounts[r["account_id"]]), "fytd_minor": int(r["fytd"]), "mtd_minor": int(r["mtd"]),
          "share_of_expense_bps": common.bps(int(r["fytd"]), fytd["expense_minor"])} for r in expense_rows),
        key=lambda r: (-r["fytd_minor"], r["code"]))[:top]

    pending_for_you = len(await approvals.inbox(tx, p)) if p.can("approvals.read") else 0
    counts = await tx.fetch_one(
        "SELECT (SELECT count(*) FROM journal_proposals jp WHERE jp.org_id = app.current_org() AND jp.status = 'pending') AS journals, "
        "       (SELECT count(*) FROM accounting_runs r WHERE r.org_id = app.current_org() AND r.status = 'pending') AS runs")
    assert counts is not None
    burn_info = burn_summary(series, as_of, await first_activity_month(tx, entities), cash["amount_minor"])
    ledger_cash = series[-1]["cash_closing_minor"]
    return {
        "as_of": as_of, "entity_id": entity_id,
        "base_currency": await tx.fetch_val("SELECT base_currency FROM organizations WHERE id = app.current_org()"),
        "fiscal_year": {"start_date": fy_start},
        "cash": {"total_minor": cash["amount_minor"], "accounts": cash["accounts"]},
        "month_to_date": {"from": current, **window_totals(current)},
        "fiscal_year_to_date": {"from": fy_start, **fytd},
        "burn": {k: burn_info[k] for k in ("gross_burn_minor", "cash_in_minor", "net_burn_minor", "window", "method")},
        "runway": {"months": burn_info["runway_months"], "months_x100": burn_info["runway_months_x100"],
                   "status": burn_info["runway_status"]},
        "trend": trend_months,
        "top_expenses": top_expenses,
        "receivables": {"total_minor": receivables["amount_minor"], "accounts": receivables["accounts"]},
        "payables": {"total_minor": payables["amount_minor"], "accounts": payables["accounts"]},
        "approvals": {"pending_for_you": pending_for_you},
        "proposals": {"unposted": int(counts["journals"]) + int(counts["runs"]), "journals": int(counts["journals"]),
                      "accounting_runs": int(counts["runs"])},
        "chain": await chain_status(tx),
        "checks": {"cash_matches_ledger": cash["amount_minor"] == ledger_cash,
                   "cash_difference_minor": cash["amount_minor"] - ledger_cash},
    }


__all__ = ["burn", "dashboard", "forecast", "monthly_actuals", "ratios", "scenario", "trend", "x100"]
