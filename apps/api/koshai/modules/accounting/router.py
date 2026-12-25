"""Accounting endpoints: budgets, cost accounting, FP&A, close, FX, consolidation, exports.

Reads need ``ledger.read`` (auditors included). Writes that end in a journal never post
directly: they create an accounting run and submit it to the approval engine — a solo
workspace sees it posted in the same response, a team sees it waiting for a second person.
"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel

from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.deps import Principal, container, require, tenant_tx
from koshai.core.errors import Invalid
from koshai.core.money import MAX_MINOR
from koshai.modules.accounting import (
    budgets,
    cash_plan,
    close,
    common,
    consolidation,
    costing,
    exports,
    fpa,
    fx,
    runs,
)

router = APIRouter(tags=["accounting"])

Read = Depends(require("ledger.read"))
Months = Annotated[int, Query(ge=1, le=36)]
Bps = Annotated[int, Query(ge=-5_000, le=10_000)]
Money = Annotated[int, Query(ge=-MAX_MINOR, le=MAX_MINOR)]
CurrencyCode = Annotated[str, Query(pattern=r"^[A-Z]{3}$")]
OptionalCurrency = Annotated[str | None, Query(pattern=r"^[A-Z]{3}$")]
EntityIds = Annotated[list[uuid.UUID] | None, Query()]


def _csv_headers(name: str, recorded: dict[str, Any]) -> dict[str, str]:
    return {"Content-Disposition": f'attachment; filename="{name}"', "X-Export-Rows": str(recorded["rows"]),
            "X-Content-Type-Options": "nosniff"}


# =======================================================================================
# Budgets
# =======================================================================================


@router.get("/budgets")
async def get_budget_grid(fy: date | None = None, cost_center_id: uuid.UUID | None = None, org_level_only: bool = False,
                          p: Principal = Read, tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Budget grid for the fiscal year containing ``fy`` (default: the current year)."""
    return await budgets.grid(tx, p, fy=fy or common.today_ist(), cost_center_id=cost_center_id,
                              org_level_only=org_level_only)


@router.put("/budgets")
async def put_budget_cells(body: budgets.BudgetUpsertIn, p: Principal = Depends(require("ledger.budgets.manage")),
                           tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Bulk upsert of budget cells; ``amount_minor: null`` clears a cell."""
    return await budgets.upsert(tx, p, body)


@router.post("/budgets/copy")
async def copy_budget(body: budgets.BudgetCopyIn, p: Principal = Depends(require("ledger.budgets.manage")),
                      tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Copy a year's budget into another year with a percentage uplift (basis points)."""
    return await budgets.copy_forward(tx, p, body)


@router.get("/reports/budget-vs-actual")
async def budget_vs_actual(month: date | None = None, group_by: Literal["account", "cost_center"] = "account",
                           cost_center_id: uuid.UUID | None = None, entity_id: uuid.UUID | None = None,
                           p: Principal = Read, tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await budgets.budget_vs_actual(tx, p, month=month or common.month_start(common.today_ist()),
                                          group_by=group_by, cost_center_id=cost_center_id, entity_id=entity_id)


# =======================================================================================
# Cost accounting
# =======================================================================================


@router.get("/reports/cost-centers")
async def cost_center_tree(date_from: date, date_to: date, entity_id: uuid.UUID | None = None,
                           p: Principal = Read, tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Cost-centre P&L for the whole org tree: direct figures and roll-up per node."""
    return await costing.cost_center_tree(tx, p, date_from=date_from, date_to=date_to, entity_id=entity_id)


@router.get("/reports/cost-centers/{node_id}")
async def cost_center_statement(node_id: uuid.UUID, date_from: date, date_to: date, rollup: bool = True,
                                p: Principal = Read, tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await costing.cost_center_statement(tx, p, node_id, date_from=date_from, date_to=date_to, rollup=rollup)


@router.get("/reports/profitability")
async def profitability(dimension: costing.DimensionKind, date_from: date, date_to: date,
                        entity_id: uuid.UUID | None = None, p: Principal = Read,
                        tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Revenue, direct cost and margin per project, SKU or job."""
    return await costing.profitability(tx, p, dimension=dimension, date_from=date_from, date_to=date_to,
                                       entity_id=entity_id)


@router.get("/reports/cost-variance")
async def cost_variance(kind: Literal["sku", "job"], date_from: date, date_to: date,
                        entity_id: uuid.UUID | None = None, basis: Literal["direct", "all"] = "direct",
                        p: Principal = Read, tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Standard vs actual cost: price and volume variance per SKU or job."""
    return await costing.cost_variance(tx, p, kind=kind, date_from=date_from, date_to=date_to, entity_id=entity_id,
                                       basis=basis)


@router.patch("/cost/dimensions/{dimension_id}")
async def update_dimension(dimension_id: uuid.UUID, body: costing.DimensionPatch,
                           p: Principal = Depends(require("ledger.accounts.manage")),
                           tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Rename or archive a project / SKU / job, or set its standard cost per unit."""
    return await costing.update_dimension(tx, dimension_id, body)


@router.get("/cost/volume-plans")
async def list_volume_plans(date_from: date, date_to: date, kind: Literal["sku", "job"] | None = None,
                            p: Principal = Read, tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await costing.list_volume_plans(tx, date_from=date_from, date_to=date_to, kind=kind)


@router.put("/cost/volume-plans")
async def put_volume_plans(body: costing.VolumePlansIn, p: Principal = Depends(require("ledger.budgets.manage")),
                           tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await costing.upsert_volume_plans(tx, p, body)


@router.get("/cost/allocation-rules")
async def list_allocation_rules(include_archived: bool = False, p: Principal = Read,
                                tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await costing.list_rules(tx, p, include_archived=include_archived)


@router.post("/cost/allocation-rules", status_code=201)
async def create_allocation_rule(body: costing.AllocationRuleIn,
                                 p: Principal = Depends(require("ledger.accounts.manage")),
                                 tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await costing.create_rule(tx, p, body)


@router.get("/cost/allocation-rules/{rule_id}")
async def get_allocation_rule(rule_id: uuid.UUID, p: Principal = Read, tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await costing.get_rule(tx, p, rule_id)


@router.put("/cost/allocation-rules/{rule_id}")
async def update_allocation_rule(rule_id: uuid.UUID, body: costing.AllocationRuleIn,
                                 p: Principal = Depends(require("ledger.accounts.manage")),
                                 tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await costing.update_rule(tx, p, rule_id, body)


@router.delete("/cost/allocation-rules/{rule_id}", status_code=204)
async def archive_allocation_rule(rule_id: uuid.UUID, p: Principal = Depends(require("ledger.accounts.manage")),
                                  tx: Tx = Depends(tenant_tx, scope="function")) -> None:
    await costing.archive_rule(tx, p, rule_id)


@router.get("/cost/allocation-rules/{rule_id}/preview")
async def preview_allocation(rule_id: uuid.UUID, date_from: date, date_to: date, entry_date: date | None = None,
                             p: Principal = Read, tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """The journal this rule would post for the period — nothing is written."""
    return await costing.preview_allocation(tx, p, rule_id, date_from=date_from, date_to=date_to, entry_date=entry_date)


@router.post("/cost/allocation-rules/{rule_id}/run", status_code=201)
async def run_allocation(rule_id: uuid.UUID, body: costing.AllocationRunIn,
                         p: Principal = Depends(require("ledger.journal.create")),
                         tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Submit the allocation journal for approval (posted at once in a solo workspace)."""
    return await costing.run_allocation(tx, p, rule_id, body)


# =======================================================================================
# Management accounting
# =======================================================================================


@router.get("/reports/trend")
async def trend(months: Months = 12, as_of: date | None = None, entity_id: uuid.UUID | None = None,
                p: Principal = Read, tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Monthly revenue, expenses by section, net profit and cash for the last N months."""
    return await fpa.trend(tx, p, months=months, as_of=as_of, entity_id=entity_id)


@router.get("/reports/burn")
async def burn(as_of: date | None = None, entity_id: uuid.UUID | None = None,
               p: Principal = Read, tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Gross burn, net burn and runway, with the method spelled out."""
    return await fpa.burn(tx, p, as_of=as_of, entity_id=entity_id)


@router.get("/reports/forecast")
async def forecast(months: Months = 12, as_of: date | None = None, entity_id: uuid.UUID | None = None,
                   revenue_growth_bps: Bps = 0, p: Principal = Read, tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Rolling forecast: trailing-three-month average plus known items; assumptions included."""
    return await fpa.forecast(tx, p, months=months, as_of=as_of, entity_id=entity_id,
                              revenue_growth_bps=revenue_growth_bps)


@router.get("/reports/cash-plan")
async def get_cash_plan(days: Annotated[int, Query(ge=7, le=90)] = 45, entity_id: uuid.UUID | None = None,
                        p: Principal = Read, tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Day by day from real bills, invoices, promises, salaries and taxes: when money runs short and what to do about it."""
    return await cash_plan.plan(tx, p, days=days, entity_id=entity_id)


@router.get("/reports/scenario")
async def scenario(extra_monthly_cost_minor: Money = 0, extra_monthly_revenue_minor: Money = 0,
                   one_off_cash_minor: Money = 0, months: Months = 12, as_of: date | None = None,
                   entity_id: uuid.UUID | None = None, revenue_growth_bps: Bps = 0,
                   p: Principal = Read, tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """What-if: extra monthly cost / revenue or a one-off cash event, and what it does to runway. Read-only."""
    change = fpa.Scenario(extra_monthly_cost_minor=extra_monthly_cost_minor,
                          extra_monthly_revenue_minor=extra_monthly_revenue_minor, one_off_cash_minor=one_off_cash_minor)
    return await fpa.scenario(tx, p, change=change, months=months, as_of=as_of, entity_id=entity_id,
                              revenue_growth_bps=revenue_growth_bps)


@router.get("/reports/ratios")
async def ratios(as_of: date | None = None, date_from: date | None = None, entity_id: uuid.UUID | None = None,
                 p: Principal = Read, tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Liquidity, leverage, margin and efficiency ratios — each with numerator, denominator and formula."""
    return await fpa.ratios(tx, p, as_of=as_of, date_from=date_from, entity_id=entity_id)


@router.get("/reports/dashboard")
async def dashboard(as_of: date | None = None, entity_id: uuid.UUID | None = None,
                    top: Annotated[int, Query(ge=1, le=20)] = 5,
                    p: Principal = Read, tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Everything the home screen needs, in one round-trip."""
    return await fpa.dashboard(tx, p, as_of=as_of, entity_id=entity_id, top=top)


@router.get("/forecast-items")
async def list_forecast_items(include_archived: bool = False, p: Principal = Read,
                              tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await fpa.list_forecast_items(tx, include_archived=include_archived)


@router.post("/forecast-items", status_code=201)
async def create_forecast_item(body: fpa.ForecastItemIn, p: Principal = Depends(require("ledger.budgets.manage")),
                               tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await fpa.create_forecast_item(tx, p, body)


@router.put("/forecast-items/{item_id}")
async def update_forecast_item(item_id: uuid.UUID, body: fpa.ForecastItemIn,
                               p: Principal = Depends(require("ledger.budgets.manage")),
                               tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await fpa.update_forecast_item(tx, item_id, body)


@router.delete("/forecast-items/{item_id}", status_code=204)
async def archive_forecast_item(item_id: uuid.UUID, p: Principal = Depends(require("ledger.budgets.manage")),
                                tx: Tx = Depends(tenant_tx, scope="function")) -> None:
    await fpa.archive_forecast_item(tx, item_id)


# =======================================================================================
# Period close, fiscal-year close, opening balances
# =======================================================================================


class FiscalYearCloseIn(BaseModel):
    acknowledge_warnings: bool = False


@router.get("/close/periods/{period_id}/checklist")
async def period_checklist(period_id: uuid.UUID, p: Principal = Read, tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Close checklist for a period: every item with pass/fail and the evidence behind it."""
    common.require_all_entities(p, "A period close")
    return await close.period_checklist(tx, period_id)


@router.post("/close/periods/{period_id}/close")
async def close_period(period_id: uuid.UUID, body: close.PeriodCloseIn,
                       p: Principal = Depends(require("ledger.periods.manage")),
                       tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Soft-close or lock a period — only if the checklist has no failed blocker."""
    common.require_all_entities(p, "A period close")
    return await close.close_period(tx, p, period_id, body)


@router.get("/close/packs")
async def close_packs(period_id: uuid.UUID | None = None, fiscal_year_id: uuid.UUID | None = None, limit: int = 20,
                      p: Principal = Read, tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Checklists exactly as they stood when periods and years were closed."""
    common.require_all_entities(p, "A close pack")
    return await close.close_packs(tx, period_id=period_id, fiscal_year_id=fiscal_year_id, limit=limit)


@router.get("/close/fiscal-years/{fiscal_year_id}/checklist")
async def fiscal_year_checklist(fiscal_year_id: uuid.UUID, p: Principal = Read,
                                tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Year-end checklist plus a preview of the closing entry for every entity."""
    common.require_all_entities(p, "A fiscal-year close")
    return await close.fiscal_year_checklist(tx, fiscal_year_id)


@router.post("/close/fiscal-years/{fiscal_year_id}/close", status_code=201)
async def close_fiscal_year(fiscal_year_id: uuid.UUID, body: FiscalYearCloseIn,
                            p: Principal = Depends(require("ledger.periods.manage", step_up=True)),
                            tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Submit the year-end close (subject ``fy_close``). Fresh TOTP required; irreversible once approved."""
    return await close.submit_fiscal_year_close(tx, p, fiscal_year_id, acknowledge_warnings=body.acknowledge_warnings)


@router.get("/accounting/opening-balances")
async def opening_balances_status(entity_id: uuid.UUID | None = None, p: Principal = Read,
                                  tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Whether opening balances can still be offered for an entity, and the date they would carry."""
    return await close.opening_status(tx, p, entity_id)


@router.post("/accounting/opening-balances", status_code=201)
async def post_opening_balances(body: close.OpeningBalancesIn,
                                p: Principal = Depends(require("ledger.journal.create")),
                                tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Opening entry from a list of account balances. Must balance; once per entity."""
    return await close.submit_opening_balances(tx, p, body)


@router.get("/accounting/runs")
async def list_runs(kind: Literal["opening_balance", "cost_allocation", "fy_close", "fx_revaluation", "ic_elimination"] | None = None,
                    status: Literal["pending", "posted", "rejected", "cancelled"] | None = None,
                    limit: int = 50, offset: int = 0, p: Principal = Read, tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await runs.list_runs(tx, kind=kind, status=status, entities=common.entity_filter(p, None),
                                limit=limit, offset=offset)


@router.get("/accounting/runs/{run_id}")
async def get_run(run_id: uuid.UUID, p: Principal = Read, tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    run = await runs.get(tx, run_id)
    if run["entity_id"] is None:
        common.require_all_entities(p, "This accounting run")
    else:
        common.entity_filter(p, run["entity_id"])
    return run


# =======================================================================================
# Foreign exchange
# =======================================================================================


@router.get("/fx/rates")
async def list_fx_rates(currency: OptionalCurrency = None, date_from: date | None = None,
                        date_to: date | None = None, limit: int = 100, offset: int = 0,
                        p: Principal = Read, tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await fx.list_rates(tx, currency=currency, date_from=date_from, date_to=date_to, limit=limit, offset=offset)


@router.get("/fx/rates/lookup")
async def lookup_fx_rate(currency: CurrencyCode, on: date | None = None, p: Principal = Read,
                         tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """The rate that applies on a date: the latest one dated on or before it."""
    on = on or common.today_ist()
    return {"on": on, **await fx.require_rate(tx, currency, on)}


@router.put("/fx/rates")
async def put_fx_rates(body: fx.FxRatesIn, p: Principal = Depends(require("ledger.accounts.manage")),
                       tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Create or correct reference rates (one per currency per date)."""
    return await fx.upsert_rates(tx, body)


@router.delete("/fx/rates/{currency}/{rate_date}", status_code=204)
async def delete_fx_rate(currency: str, rate_date: date, p: Principal = Depends(require("ledger.accounts.manage")),
                         tx: Tx = Depends(tenant_tx, scope="function")) -> None:
    await fx.delete_rate(tx, currency.upper(), rate_date)


@router.get("/fx/realised")
async def realised_fx_preview(
    kind: Literal["receivable", "payable"], currency: CurrencyCode,
    original_txn_minor: Annotated[int, Query(gt=0, le=MAX_MINOR)],
    booking_rate_e8: Annotated[int, Query(gt=0, le=fx.MAX_RATE_E8)],
    settled_txn_minor: Annotated[int, Query(gt=0, le=MAX_MINOR)],
    settlement_rate_e8: Annotated[int, Query(gt=0, le=fx.MAX_RATE_E8)],
    already_settled_txn_minor: Annotated[int, Query(ge=0, le=MAX_MINOR)] = 0,
    p: Principal = Read,
) -> dict[str, Any]:
    """Preview the balanced settlement lines and the realised gain or loss. Pure arithmetic; posts nothing."""
    try:
        result = fx.realised_fx(kind=kind, currency=currency, original_txn_minor=original_txn_minor,
                                booking_rate_e8=booking_rate_e8, settled_txn_minor=settled_txn_minor,
                                settlement_rate_e8=settlement_rate_e8,
                                already_settled_txn_minor=already_settled_txn_minor)
    except ValueError as exc:
        raise Invalid(str(exc)[:1].upper() + str(exc)[1:] + ".", code="invalid_settlement") from exc
    return result.as_dict()


@router.get("/fx/revaluation/preview")
async def preview_revaluation(as_of: date, entity_id: uuid.UUID | None = None, p: Principal = Read,
                              tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Open foreign-currency balances, the closing rates and the unrealised gain/loss as at a date."""
    return await fx.preview_revaluation(tx, p, as_of=as_of, entity_id=entity_id)


@router.post("/fx/revaluation", status_code=201)
async def run_revaluation(body: fx.RevaluationIn, p: Principal = Depends(require("ledger.periods.manage")),
                          tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Submit the period-end revaluation (with its automatic next-day reversal) for approval."""
    return await fx.run_revaluation(tx, p, body)


# =======================================================================================
# Consolidation
# =======================================================================================


@router.get("/consolidation/settings")
async def consolidation_settings(p: Principal = Read, tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await consolidation.settings(tx, p)


@router.get("/consolidation/intercompany-links")
async def list_intercompany_links(include_archived: bool = False, p: Principal = Read,
                                  tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await consolidation.list_links(tx, include_archived=include_archived)


@router.post("/consolidation/intercompany-links", status_code=201)
async def create_intercompany_link(body: consolidation.IntercompanyLinkIn,
                                   p: Principal = Depends(require("ledger.accounts.manage")),
                                   tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Mark an account pair, or a customer/vendor record, as intercompany."""
    return await consolidation.create_link(tx, p, body)


@router.delete("/consolidation/intercompany-links/{link_id}", status_code=204)
async def archive_intercompany_link(link_id: uuid.UUID, p: Principal = Depends(require("ledger.accounts.manage")),
                                    tx: Tx = Depends(tenant_tx, scope="function")) -> None:
    await consolidation.archive_link(tx, link_id)


@router.get("/consolidation/trial-balance")
async def consolidated_trial_balance(as_of: date, entity_ids: EntityIds = None, include_eliminations: bool | None = None,
                                     p: Principal = Read, tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await consolidation.trial_balance(tx, p, as_of=as_of, entity_ids=entity_ids,
                                             include_eliminations=include_eliminations)


@router.get("/consolidation/profit-loss")
async def consolidated_profit_loss(date_from: date, date_to: date, entity_ids: EntityIds = None,
                                   include_eliminations: bool | None = None,
                                   p: Principal = Read, tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await consolidation.profit_and_loss(tx, p, date_from=date_from, date_to=date_to, entity_ids=entity_ids,
                                               include_eliminations=include_eliminations)


@router.get("/consolidation/balance-sheet")
async def consolidated_balance_sheet(as_of: date, entity_ids: EntityIds = None, include_eliminations: bool | None = None,
                                     p: Principal = Read, tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await consolidation.balance_sheet(tx, p, as_of=as_of, entity_ids=entity_ids,
                                             include_eliminations=include_eliminations)


@router.get("/consolidation/eliminations/preview")
async def preview_elimination(as_of: date, p: Principal = Read, tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Matched and unreconciled intercompany balances and the elimination journal they imply."""
    return await consolidation.preview_elimination(tx, p, as_of=as_of)


@router.post("/consolidation/eliminations", status_code=201)
async def run_elimination(body: consolidation.EliminationIn, p: Principal = Depends(require("ledger.periods.manage")),
                          tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Submit the elimination journal (entry_type ``elimination``, elimination entity only) for approval."""
    return await consolidation.run_elimination(tx, p, body)


# =======================================================================================
# Exports
# =======================================================================================


@router.get("/exports/trial-balance.csv")
async def export_trial_balance(as_of: date, entity_id: uuid.UUID | None = None,
                               p: Principal = Depends(require("ledger.export")),
                               tx: Tx = Depends(tenant_tx, scope="function")) -> Response:
    content, recorded = await exports.trial_balance(tx, p, as_of=as_of, entity_id=entity_id)
    return Response(content, media_type="text/csv; charset=utf-8",
                    headers=_csv_headers(f"trial-balance-{as_of.isoformat()}.csv", recorded))


@router.get("/exports/general-ledger.csv")
async def export_general_ledger(date_from: date, date_to: date, account_id: uuid.UUID | None = None,
                                entity_id: uuid.UUID | None = None, c: Container = Depends(container),
                                p: Principal = Depends(require("ledger.export")),
                                tx: Tx = Depends(tenant_tx, scope="function")) -> StreamingResponse:
    body, recorded = await exports.general_ledger(c, tx, p, date_from=date_from, date_to=date_to,
                                                  account_id=account_id, entity_id=entity_id)
    return StreamingResponse(body, media_type="text/csv; charset=utf-8", headers=_csv_headers(
        f"general-ledger-{date_from.isoformat()}-to-{date_to.isoformat()}.csv", recorded))


@router.get("/exports/journal-register.csv")
async def export_journal_register(date_from: date, date_to: date, entity_id: uuid.UUID | None = None,
                                  c: Container = Depends(container),
                                  p: Principal = Depends(require("ledger.export")),
                                  tx: Tx = Depends(tenant_tx, scope="function")) -> StreamingResponse:
    body, recorded = await exports.journal_register(c, tx, p, date_from=date_from, date_to=date_to, entity_id=entity_id)
    return StreamingResponse(body, media_type="text/csv; charset=utf-8", headers=_csv_headers(
        f"journal-register-{date_from.isoformat()}-to-{date_to.isoformat()}.csv", recorded))
