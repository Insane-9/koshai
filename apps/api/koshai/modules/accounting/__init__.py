"""Accounting: cost accounting, management accounting, period / fiscal-year close, FX, consolidation.

Everything in this package is a deterministic projection of the ledger (reports) or a
*proposal* that reaches the ledger only through the approval engine (``runs.py``):

    budgets.py        budget grid, copy-forward, budget vs actual
    costing.py        cost-centre roll-up, project/SKU/job profitability, standard-cost variance, overhead allocation
    fpa.py            trend, burn, runway, forecast, scenarios, ratios, home dashboard
    close.py          period checklist, fiscal-year rollover, opening balances
    fx.py             reference rates, realised FX helper, unrealised revaluation with auto-reversal
    consolidation.py  consolidated statements, intercompany links, eliminations
    exports.py        streamed, formula-safe, audited CSV exports
    runs.py           accounting_runs: proposal -> approval -> ledger, shared by every posting workflow

Helpers other modules may import: ``fx.realised_fx``, ``fx.rate_on``, ``fx.require_rate``,
``costing.variance_figures``, ``exports.safe_cell``, ``exports.rupees``, ``common.ratio``,
``common.bps``, ``fpa.monthly_actuals``.
"""
