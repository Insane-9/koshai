/** Response shapes of `/reports/*` (see apps/api/koshai/modules/ledger/reports.py). Amounts are paise. */
import type { Account } from "@/lib/accounts";

export type AccountType = Account["type"];

export interface IntegrityCheck {
  difference_minor: number;
}

export interface TrialBalanceRow {
  account_id: string; code: string; name: string; type: AccountType;
  debit_minor: number; credit_minor: number; turnover_debit_minor: number; turnover_credit_minor: number;
}
export interface TrialBalance {
  as_of: string; entity_id: string | null; rows: TrialBalanceRow[];
  /** Per account type, computed by the API. */
  subtotals: Partial<Record<AccountType, { debit_minor: number; credit_minor: number; turnover_debit_minor: number; turnover_credit_minor: number }>>;
  total_debit_minor: number; total_credit_minor: number;
  checks: IntegrityCheck & { balanced: boolean };
}

export interface StatementLine {
  account_id: string | null; code: string; name: string; amount_minor: number;
}

export type PnlSectionKey = "revenue" | "cogs" | "payroll" | "opex" | "depreciation" | "interest" | "other_income" | "other_expense";
export interface PnlSection {
  key: PnlSectionKey; label: string; lines: StatementLine[]; total_minor: number;
}
export interface PnlSummary {
  revenue_minor: number; gross_profit_minor: number; ebitda_minor: number; operating_profit_minor: number;
  net_profit_minor: number; total_income_minor: number; total_expense_minor: number;
}
export interface ProfitAndLoss {
  date_from: string; date_to: string; entity_id: string | null; cost_center_id: string | null;
  sections: PnlSection[]; summary: PnlSummary;
}

export type BalanceGroupKey = "current_assets" | "non_current_assets" | "current_liabilities" | "non_current_liabilities" | "equity";
export interface BalanceLine extends StatementLine {
  schedule_iii_head: string | null;
}
export interface BalanceSheet {
  as_of: string; entity_id: string | null;
  groups: Record<BalanceGroupKey, BalanceLine[]>;
  totals: Record<BalanceGroupKey, number>;
  total_assets_minor: number; total_liabilities_minor: number; total_equity_minor: number;
  total_equity_and_liabilities_minor: number;
  checks: IntegrityCheck & { balanced: boolean };
}

export interface ScheduleHead {
  head: string; amount_minor: number;
}
export interface ScheduleIII {
  as_of: string; assets: ScheduleHead[]; equity_and_liabilities: ScheduleHead[];
  total_assets_minor: number; total_equity_and_liabilities_minor: number;
  checks: IntegrityCheck & { balanced: boolean }; note: string;
}

export interface CashFlowLine {
  account_id: string; code: string; name: string; inflow_minor: number; outflow_minor: number; net_minor: number;
}
export interface CashFlowActivity {
  key: "operating" | "investing" | "financing"; label: string; lines: CashFlowLine[];
  inflow_minor: number; outflow_minor: number; net_minor: number;
}
export interface CashFlow {
  date_from: string; date_to: string; method: string; activities: CashFlowActivity[];
  opening_cash_minor: number; closing_cash_minor: number; net_change_minor: number;
  checks: IntegrityCheck & { reconciles: boolean };
}

export interface GeneralLedgerRow {
  id: string; entry_id: string; seq: number; entry_date: string; narration: string; entry_type: string;
  source_type: string | null; source_id: string | null; debit_minor: number; credit_minor: number;
  memo: string | null; cost_center_id: string | null; party_type: string | null; party_id: string | null;
  balance_minor: number;
}
export interface GeneralLedger {
  account: { id: string; code: string; name: string; type: AccountType; subtype: string };
  date_from: string; date_to: string; opening_balance_minor: number; closing_balance_minor: number;
  rows: GeneralLedgerRow[]; total: number;
}

export interface Entity {
  id: string; name: string; legal_name: string | null; is_default: boolean; status: string;
}

/* --- management reports (apps/api/koshai/modules/accounting) --- */

export interface VarianceCell {
  budget_minor: number; actual_minor: number; variance_minor: number; variance_bps: number | null;
  status: "on_budget" | "favourable" | "unfavourable";
}
export interface VariancePair { month: VarianceCell; ytd: VarianceCell }
export interface BudgetAccountRow extends VariancePair { account_id: string; code: string; name: string; type: "income" | "expense"; section: string }
export interface BudgetCenterRow { cost_center_id: string | null; code: string | null; name: string; kind: string | null; income: VariancePair; expense: VariancePair; net: VariancePair }
export interface BudgetVsActual {
  fiscal_year: { label: string; start_date: string; end_date: string };
  month: string; ytd_from: string; ytd_to: string; group_by: "account" | "cost_center";
  rows: (BudgetAccountRow | BudgetCenterRow)[];
  totals: { income: VariancePair; expense: VariancePair; net: VariancePair };
  method: Record<string, string>;
}

export interface CenterFigures { sections: Record<string, number>; income_minor: number; expense_minor: number; net_minor: number }
export interface CenterNode {
  id: string; code: string | null; name: string; kind: string; status: string; depth: number;
  direct: CenterFigures; rollup: CenterFigures; children: CenterNode[];
}
export interface CostCenterTree {
  date_from: string; date_to: string; tree: CenterNode[]; unassigned: CenterFigures; total: CenterFigures;
  checks: { assigned_plus_unassigned_minor: number; profit_and_loss_net_minor?: number; ties_to_profit_and_loss?: boolean };
  method: string;
}

export interface Ratio {
  key: string; label: string; unit: "x" | "percent" | "days" | "months"; value: string | null; value_x100: number | null;
  numerator_minor: number; denominator_minor: number; formula: string; reason: string | null; status?: string;
}
export interface Ratios { as_of: string; period: { date_from: string; date_to: string; days: number }; ratios: Ratio[]; note: string }

export interface Burn {
  as_of: string; cash_minor: number; gross_burn_minor: number; cash_in_minor: number; net_burn_minor: number;
  runway_months: string | null; runway_status: "nothing_recorded" | "not_burning_cash" | "out_of_cash" | "burning";
  method: Record<string, string | number | boolean>;
}
export interface ForecastMonth {
  month: string; revenue_minor: number; other_income_minor: number; total_expense_minor: number; net_profit_minor: number;
  cash_in_minor: number; cash_out_minor: number; net_cash_flow_minor: number; opening_cash_minor: number; closing_cash_minor: number;
}
export interface Forecast {
  as_of: string; horizon_months: number; months: ForecastMonth[];
  totals: { revenue_minor: number; total_expense_minor: number; net_profit_minor: number; net_cash_flow_minor: number };
  cash_out_month: string | null; months_until_cash_out: number | null; closing_cash_minor: number;
  assumptions: { method: string; baseline_window_months: number; insufficient_history: boolean; rules: string[];
    known_items: { id: string; name: string; kind: string; amount_minor: number; recurrence: string; start_month: string }[] };
}
