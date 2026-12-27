/**
 * Shapes returned by the people API (`apps/api/koshai/modules/people`): salary advances and
 * expense claims. Amounts are integer paise (INR) unless the field says `txn_` (claim currency).
 */

export type AdvanceStatus =
  | "draft" | "submitted" | "disbursed" | "settled" | "shortfall" | "rejected" | "cancelled" | "recovery_due" | "written_off";

export type AdvanceRecoverySource = "payroll" | "fnf" | "direct";

export interface AdvanceRecovery {
  id: string;
  amount_minor: number;
  recovered_on: string;
  source: AdvanceRecoverySource;
  entry_id: string | null;
  payslip_number: string | null;
}

export interface Advance {
  id: string;
  entity_id: string;
  employee_id: string;
  employee_name: string;
  employee_code: string;
  funding_source: string;
  interest_bps: number;
  amount_minor: number;
  instalment_minor: number;
  recovered_minor: number;
  remaining_minor: number;
  bank_account_id: string;
  disbursed_on: string;
  reason: string;
  status: AdvanceStatus;
  approval_request_id: string | null;
  posted_entry_id: string | null;
  close_reason: string | null;
  no_show_at: string | null;
  written_off_minor: number;
  writeoff_entry_id: string | null;
  created_at: string;
  updated_at: string;
  /** Only on the detail endpoint. */
  recoveries?: AdvanceRecovery[];
}

export const ADVANCE_STATUS_LABEL: Record<AdvanceStatus, string> = {
  draft: "Draft", submitted: "Awaiting approval", disbursed: "Recovering", settled: "Recovered", shortfall: "Shortfall",
  rejected: "Rejected", cancelled: "Cancelled", recovery_due: "Recovery due", written_off: "Written off",
};

export const ADVANCE_STATUS_TONE: Record<AdvanceStatus, "neutral" | "pos" | "neg" | "warn" | "info"> = {
  draft: "neutral", submitted: "warn", disbursed: "info", settled: "pos", shortfall: "warn",
  rejected: "neg", cancelled: "neutral", recovery_due: "neg", written_off: "neutral",
};

export type ClaimStatus = "draft" | "submitted" | "posted" | "paid" | "rejected";

export type FlagCode = "over_policy_limit" | "receipt_required" | "duplicate_receipt" | "receipt_seen_before" | string;

export interface ClaimFlag {
  code: FlagCode;
  severity: "warn" | "block";
  message: string;
  line_no?: number;
  claim_id?: string;
}

export interface ClaimLine {
  id: string;
  line_no: number;
  description: string;
  expense_date: string;
  account_id: string;
  account_code: string;
  account_name: string;
  amount_minor: number;
  txn_amount_minor: number | null;
  cost_center_id: string | null;
  project_id: string | null;
}

export interface Claim {
  id: string;
  entity_id: string;
  employee_id: string | null;
  claimant_user_id: string;
  claimant_name: string;
  title: string;
  claim_date: string;
  settlement_mode: "direct" | "payroll";
  total_minor: number;
  currency: string;
  fx_rate_e8: number | null;
  txn_total_minor: number | null;
  payout_fx_rate_e8: number | null;
  payout_minor: number | null;
  flags: ClaimFlag[];
  receipt_object_id: string | null;
  status: ClaimStatus;
  approval_request_id: string | null;
  posted_entry_id: string | null;
  payout_approval_id: string | null;
  payout_entry_id: string | null;
  paid_on: string | null;
  notes: string | null;
  created_at: string;
  updated_at: string;
  /** Only on the detail endpoint. */
  lines?: ClaimLine[];
}

export const CLAIM_STATUS_LABEL: Record<ClaimStatus, string> = {
  draft: "Draft", submitted: "Awaiting approval", posted: "Approved — to pay", paid: "Paid", rejected: "Rejected",
};

export const CLAIM_STATUS_TONE: Record<ClaimStatus, "neutral" | "pos" | "neg" | "warn" | "info"> = {
  draft: "neutral", submitted: "warn", posted: "info", paid: "pos", rejected: "neg",
};

export interface PolicyRule {
  id: string;
  account_id: string | null;
  account_code: string | null;
  account_name: string | null;
  max_per_line_minor: number | null;
  receipt_required_above_minor: number | null;
  note: string | null;
  updated_at: string;
}

export interface EmployeeRef {
  id: string;
  full_name: string;
  employee_code: string;
  status: string;
}

export const peopleKeys = {
  all: ["people"] as const,
  advances: (offset: number) => ["people", "advances", offset] as const,
  advance: (id: string | null) => ["people", "advance", id] as const,
  claims: (offset: number) => ["people", "claims", offset] as const,
  claim: (id: string | null) => ["people", "claim", id] as const,
  policy: ["people", "policy"] as const,
};

export const blockingFlags = (flags: ClaimFlag[] | null | undefined) => (flags ?? []).filter((f) => f.severity === "block");
