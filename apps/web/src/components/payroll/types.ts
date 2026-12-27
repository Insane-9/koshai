/**
 * Shapes returned by the payroll API (`apps/api/koshai/modules/payroll`). Amounts are integer
 * paise. Every statutory figure comes from a rule that carries its own verification status.
 */

export type RunStatus = "draft" | "computed" | "submitted" | "approved" | "posted" | "paid" | "cancelled";

export interface RuleRef {
  rule_id: string;
  code: string;
  key: string;
  title: string;
  jurisdiction: string;
  effective_from: string;
  effective_to: string | null;
  regime: string | null;
  source_ref: string;
  source_url: string | null;
  verification_status: string;
  attestation: string | null;
  verified: boolean;
}

export interface RunTotals {
  gross_minor: number;
  net_minor: number;
  tds_minor: number;
  pt_minor: number;
  epf_employee_minor: number;
  epf_employer_minor: number;
  eps_minor: number;
  edli_minor: number;
  epf_admin_minor: number;
  esi_employee_minor: number;
  esi_employer_minor: number;
  lwf_employee_minor: number;
  lwf_employer_minor: number;
  employer_cost_minor: number;
  total_earnings_minor: number;
  total_deductions_minor: number;
  statutory_deductions_minor: number;
  other_deductions_minor: number;
  adjustment_earnings_minor: number;
  gratuity_accrual_minor: number;
  shortfall_minor: number;
  establishment_charges_minor: number;
  employer_contributions_minor: number;
  [key: string]: number;
}

export interface PayrollWarning {
  code?: string;
  message?: string;
  employee_code?: string;
  [key: string]: unknown;
}

export interface Run {
  id: string;
  entity_id: string;
  entity_name: string;
  kind: "regular" | "off_cycle" | string;
  seq: number;
  period_start: string;
  period_end: string;
  pay_date: string;
  title: string | null;
  status: RunStatus;
  employee_count: number;
  gross_minor: number;
  total_earnings_minor: number;
  total_deductions_minor: number;
  net_minor: number;
  employer_contributions_minor: number;
  totals: RunTotals | null;
  unverified_rules: boolean;
  approval_request_id: string | null;
  approval_status?: string | null;
  journal_entry_id: string | null;
  payment_entry_id: string | null;
  cancel_reason: string | null;
  has_bank_file: boolean;
  statutory_date: string | null;
  computed_at: string | null;
  posted_at: string | null;
  paid_at: string | null;
  created_at: string;
  /** Detail only. */
  rules_snapshot?: RuleRef[];
  warnings?: PayrollWarning[];
  establishment_charges?: { code: string; label: string; formula: string; amount_minor: number; rule: RuleRef }[];
}

export const RUN_STATUS_LABEL: Record<RunStatus, string> = {
  draft: "Draft", computed: "Computed", submitted: "Awaiting approval", approved: "Approved", posted: "Posted",
  paid: "Paid", cancelled: "Cancelled",
};

export interface PayslipSummary {
  id: string;
  run_id: string | null;
  number: string;
  kind: string;
  employee_id: string;
  employee_code?: string;
  full_name?: string;
  period_start: string;
  period_end: string;
  pay_date: string;
  work_state: string;
  tax_regime: string;
  tax_option: string;
  gross_minor: number;
  total_earnings_minor: number;
  total_deductions_minor: number;
  net_minor: number;
  employer_contributions_minor: number;
  tds_minor: number;
  shortfall_minor: number;
  unverified_rules: boolean;
  finalised_at: string | null;
}

export interface PayslipLine { code: string; label: string; amount_minor: number; source?: string; rate_minor?: number; requested_minor?: number; shortfall_minor?: number; statutory?: boolean }

export interface PayslipAdjustment {
  provider: string;
  kind: "earning" | "deduction";
  code: string;
  label: string;
  requested_minor: number;
  applied_minor: number;
  carried_forward_minor: number;
}

export interface Payslip extends PayslipSummary {
  earnings: PayslipLine[] | null;
  deductions: PayslipLine[] | null;
  employer_contributions: PayslipLine[] | null;
  adjustments: PayslipAdjustment[] | null;
  carry_forwards: { code: string; label: string; amount_minor: number }[] | null;
  arrears: PayslipLine[] | null;
  warnings: PayrollWarning[] | null;
  citations: RuleRef[] | null;
  attendance: { lop_days: string; paid_days: string; days_in_month: number; active_days: number } | null;
  tax: { option: string; regime: string; tax_year: string } | null;
  ytd: Record<string, number> | null;
  employee: { full_name: string; employee_code: string; designation: string | null; pan_masked: string | null; uan_masked: string | null; bank_account_masked: string | null } | null;
  disclaimer: string | null;
}

export interface StatutorySummary {
  run_id: string;
  status: string;
  by_state: ({ state: string; employees: number } & Record<string, number | string>)[];
  totals: { pf_minor: number; esi_minor: number; pt_minor: number; lwf_minor: number; tds_minor: number };
  dues: { levy: string; state: string | null; amount_minor: number; due_date: string | null; rule: RuleRef | null }[];
  /** Run-level charges added to the PF due, e.g. the top-up to the per-establishment minimum admin charge. */
  establishment_charges: { code: string; label: string; amount_minor: number; formula?: string }[];
}

export interface RunInput {
  employee_id: string;
  employee_code: string;
  full_name: string;
  lop_days: string | number;
  overtime_hours: string | number;
  one_time: { component_code: string; amount_minor: number; note?: string | null }[];
}

export interface Employee {
  id: string;
  entity_id: string;
  employee_code: string;
  full_name: string;
  work_email: string | null;
  user_id: string | null;
  designation: string | null;
  employment_type: string;
  joining_date: string;
  contract_end_date: string | null;
  exit_date: string | null;
  work_state: string;
  pf_applicable: boolean;
  esi_applicable: boolean;
  pt_applicable: boolean;
  lwf_applicable: boolean;
  status: "active" | "exited" | string;
  cost_center_name: string | null;
  monthly_gross_minor: number | null;
  pan_masked: string | null;
  uan_masked: string | null;
  bank_account_masked: string | null;
  bank_name: string | null;
  has_bank_details: boolean;
  /** Detail only. */
  payroll_locked?: boolean;
  pending_bank_change?: boolean;
}

export interface SalaryRevision {
  id: string;
  effective_from: string;
  annual_ctc_minor: number;
  monthly_gross_minor: number;
  reason: string | null;
  lines: { component_code: string; name: string; monthly_minor: number; is_wage: boolean }[];
}

export interface PayComponent { code: string; name: string; kind: "earning" | "deduction"; active?: boolean; recurring?: boolean }

export interface StatutoryRule extends RuleRef { params?: unknown }

export type SettlementStatus = "computed" | "submitted" | "approved" | "paid" | "cancelled";

export const SETTLEMENT_STATUS_LABEL: Record<SettlementStatus, string> = {
  computed: "Computed",
  submitted: "Awaiting approval",
  approved: "Approved",
  paid: "Paid",
  cancelled: "Cancelled",
};

export type ExitReason = "resignation" | "termination" | "retirement" | "death" | "disablement" | "contract_end";

export const EXIT_REASON_LABEL: Record<ExitReason, string> = {
  resignation: "Resignation",
  termination: "Termination",
  retirement: "Retirement",
  death: "Death",
  disablement: "Disablement",
  contract_end: "Contract ended",
};

export interface FnfOneTimeInput {
  component_code: string;
  amount_minor: number;
  note?: string | null;
}

export interface FnfInput {
  employee_id: string;
  last_working_day: string;
  exit_reason: ExitReason;
  lop_days: string | number;
  leave_encashment_days: string | number;
  leave_exempt_minor?: number;
  notice_pay_days: string | number;
  notice_recovery_days: string | number;
  gratuity_forfeited: boolean;
  forfeiture_reason: string | null;
  one_time: FnfOneTimeInput[];
}

export interface SettlementGratuity {
  eligible: boolean;
  basis: string | null;
  amount_minor: number;
  computed_minor: number;
  capped_at_ceiling?: boolean;
  ceiling_minor?: number;
  forfeited?: boolean;
  monthly_wages_minor?: number;
  years_for_amount?: string;
  required_years?: number;
  required_months?: number;
  final_year_min_days?: number | null;
  service?: {
    completed_years: number;
    completed_months: number;
    days_in_final_year: number;
    total_days: number;
  };
}

export interface MinimumWageCheck {
  ok: boolean;
  monthly_gross_rate_minor: number;
  reference_monthly_minor: number;
  shortfall_minor: number;
  binding: boolean;
  rule: RuleRef;
}

export interface SettlementPreview {
  kind: string;
  attendance: { lop_days: string; paid_days: string; days_in_month: number; active_days: number };
  rates: { gross_rate_minor: number; taxable_rate_minor: number; wage_rate_minor: number; statutory_wage_rate_minor: number };
  earnings: PayslipLine[];
  deductions: PayslipLine[];
  employer_contributions: PayslipLine[];
  totals: RunTotals;
  adjustments: PayslipAdjustment[];
  carry_forwards: { code: string; label: string; amount_minor: number }[];
  citations: RuleRef[];
  unverified_rules: boolean;
  warnings: (string | PayrollWarning)[];
  gratuity: SettlementGratuity;
  minimum_wage_check: MinimumWageCheck;
  recoverable_from_employee_minor: number;
  fingerprint: string;
}

export interface Settlement {
  id: string;
  entity_id: string;
  employee_id: string;
  employee_code?: string;
  full_name?: string;
  last_working_day: string;
  exit_reason: ExitReason;
  period_start: string;
  status: SettlementStatus;
  on_hold: boolean;
  hold_reason: string | null;
  held_at: string | null;
  gross_minor: number;
  total_earnings_minor: number;
  total_deductions_minor: number;
  net_minor: number;
  gratuity_minor: number;
  recoverable_minor: number;
  unverified_rules: boolean;
  approval_request_id: string | null;
  journal_entry_id: string | null;
  payment_entry_id: string | null;
  computed_at: string | null;
  submitted_at: string | null;
  approved_at: string | null;
  paid_at: string | null;
  cancelled_at: string | null;
  created_at: string;
  /** Detail only. */
  inputs?: FnfInput;
  earnings?: PayslipLine[] | null;
  deductions?: PayslipLine[] | null;
  employer_contributions?: PayslipLine[] | null;
  totals?: RunTotals | null;
  gratuity?: SettlementGratuity | null;
  minimum_wage_check?: MinimumWageCheck | null;
  adjustments?: PayslipAdjustment[] | null;
  warnings?: (string | PayrollWarning)[] | null;
  citations?: RuleRef[] | null;
  attendance?: { lop_days: string; paid_days: string; days_in_month: number; active_days: number } | null;
  employee?: { employee_code: string; full_name: string; employment_type: string; joining_date: string } | null;
  payslip_id?: string | null;
}

export const payrollKeys = {
  all: ["payroll"] as const,
  runs: (status: string, offset: number) => ["payroll", "runs", status, offset] as const,
  run: (id: string | null) => ["payroll", "run", id] as const,
  runPayslips: (id: string | null) => ["payroll", "run", id, "payslips"] as const,
  runSummary: (id: string | null) => ["payroll", "run", id, "summary"] as const,
  runInputs: (id: string | null) => ["payroll", "run", id, "inputs"] as const,
  payslip: (id: string | null) => ["payroll", "payslip", id] as const,
  mine: (offset: number) => ["payroll", "me", offset] as const,
  employees: (q: string, status: string, offset: number) => ["payroll", "employees", q, status, offset] as const,
  employee: (id: string | null) => ["payroll", "employee", id] as const,
  salary: (id: string | null) => ["payroll", "employee", id, "salary"] as const,
  settlements: (status: string, offset: number) => ["payroll", "settlements", status, offset] as const,
  settlement: (id: string | null) => ["payroll", "settlement", id] as const,
  components: ["payroll", "components"] as const,
  rules: ["payroll", "rules"] as const,
};

export const LEVY_LABEL: Record<string, string> = {
  tds_salary: "Income tax (TDS)", pf: "Provident fund", esi: "ESI", pt: "Professional tax", lwf: "Labour welfare fund",
};

export const isUnverified = (rule: Pick<RuleRef, "verified"> | null | undefined) => !rule || !rule.verified;
