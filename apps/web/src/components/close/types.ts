/** Shapes returned by `/ledger/periods`, `/close/*`, `/fx/rates` and `/accounting/opening-balances`. Amounts are paise. */

export type PeriodStatus = "open" | "soft_closed" | "locked";

export interface Period {
  id: string;
  name: string;
  start_date: string;
  end_date: string;
  status: PeriodStatus;
  fiscal_year_id: string;
  entries: number;
}

export interface FiscalYear {
  id: string;
  label: string;
  start_date: string;
  end_date: string;
  status: "open" | "closed";
  closing_entry_id: string | null;
  closed_at: string | null;
  periods: Period[];
}

export interface ChecklistItem {
  key: string;
  label: string;
  severity: "blocker" | "warning";
  passed: boolean;
  evidence: Record<string, unknown>;
  hint: string | null;
}

export interface ChecklistSummary { items: ChecklistItem[]; ready: boolean; blockers_failed: string[]; warnings_failed: string[] }

export interface PeriodChecklist extends ChecklistSummary {
  period: Omit<Period, "entries"> & { fiscal_year: string; fiscal_year_status: string };
}

export interface ClosingEntry {
  entity_id: string;
  entity_name: string;
  income_minor: number;
  expense_minor: number;
  net_profit_minor: number;
  accounts: { account_id: string; code: string; name: string; amount_minor: number; type: string; is_active: boolean }[];
  journal: { narration: string; entry_date: string; lines: { account: string; debit_minor: number; credit_minor: number; memo: string | null }[] };
}

export interface YearChecklist extends ChecklistSummary {
  fiscal_year: Omit<FiscalYear, "periods">;
  periods: { id: string; name: string; status: PeriodStatus }[];
  closing_entries: ClosingEntry[];
  pending_close_run_id: string | null;
  net_profit_minor: number;
}

export interface ClosePack {
  id: string;
  scope: "period" | "fiscal_year";
  period_id: string | null;
  fiscal_year_id: string | null;
  outcome: string;
  ready: boolean;
  checklist: ChecklistSummary & { period?: { name: string; fiscal_year?: string }; fiscal_year?: { label: string } };
  run_id: string | null;
  recorded_by_name: string | null;
  recorded_at: string;
}

export interface AccountingRun {
  id: string;
  kind: string;
  title: string;
  status: "pending" | "posted" | "rejected" | "cancelled";
  approval_status: string | null;
  amount_minor: number;
  entry_date: string;
}

export interface FxRate { currency: string; rate_date: string; rate_e8: number; rate: string; source: string; created_at: string | null }

export interface OpeningStatus {
  entity_id: string;
  entity_name: string;
  entries_posted: number;
  opening_entry: { id: string; seq: number; entry_date: string; total_minor: number } | null;
  pending_run_id: string | null;
  default_date: string | null;
  offered: boolean;
  needs_explicit_date: boolean;
}

export const closeKeys = {
  periods: ["periods"] as const,
  periodChecklist: (id: string | null) => ["close", "period", id] as const,
  yearChecklist: (id: string | null) => ["close", "year", id] as const,
  packs: (periodId: string | null, yearId: string | null) => ["close", "packs", periodId, yearId] as const,
  fx: (currency: string, offset: number) => ["fx-rates", currency, offset] as const,
  opening: (entityId: string | null) => ["close", "opening", entityId] as const,
};

export const PERIOD_LABEL: Record<PeriodStatus, string> = { open: "Open", soft_closed: "Soft-closed", locked: "Locked" };
