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
  components: ["payroll", "components"] as const,
  rules: ["payroll", "rules"] as const,
};

export const LEVY_LABEL: Record<string, string> = {
  tds_salary: "Income tax (TDS)", pf: "Provident fund", esi: "ESI", pt: "Professional tax", lwf: "Labour welfare fund",
};

export const isUnverified = (rule: Pick<RuleRef, "verified"> | null | undefined) => !rule || !rule.verified;
