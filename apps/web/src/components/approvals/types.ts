/** Shapes returned by `/approvals`, `/approval-policies` and `/delegations`, plus the labels the screens share. */

export type RequestStatus = "pending" | "approved" | "rejected" | "cancelled" | "failed";
export type Resolution = "solo_self_approved" | "policy" | "default_dual_control" | "no_policy";
export type StepMode = "any" | "all" | "quorum";
export type StepStatus = "waiting" | "active" | "approved" | "rejected" | "skipped";

export interface ApprovalRow {
  id: string;
  subject_type: string;
  subject_id: string;
  title: string;
  summary: Record<string, unknown> | null;
  amount_minor: number;
  currency: string;
  status: RequestStatus;
  resolution: Resolution | null;
  version: number;
  current_step: number;
  created_at: string;
  resolved_at: string | null;
  submitted_by: string;
  submitted_by_name: string;
}

/** An inbox row also carries the active step it is waiting on. */
export interface InboxRow extends ApprovalRow {
  policy_id: string | null;
  step_no: number;
  mode: StepMode;
  quorum: number;
  approver_ids: string[];
  escalate_at: string | null;
  via_delegation: boolean;
  /** Not sent by the list endpoint today; honoured if the API starts sending it. */
  requires_step_up?: boolean;
}

export interface ApprovalStep {
  id: string;
  step_no: number;
  mode: StepMode;
  quorum: number;
  status: StepStatus;
  approver_ids: string[];
  escalate_at: string | null;
  escalated: boolean;
  activated_at: string | null;
  completed_at: string | null;
  approvers: { id: string; name: string }[];
}

export interface ApprovalDecision {
  id: string;
  step_id: string;
  decision: "approve" | "reject";
  comment: string | null;
  decided_at: string;
  decided_by: string;
  decided_by_name: string;
  on_behalf_of: string | null;
  on_behalf_of_name: string | null;
}

export interface ApprovalDetail extends ApprovalRow {
  policy_id: string | null;
  entity_id: string | null;
  cost_center_id: string | null;
  failure_reason: string | null;
  payload_hash_hex: string;
  steps: ApprovalStep[];
  decisions: ApprovalDecision[];
  /** Present on GET; the decide/cancel responses omit it. */
  requires_step_up?: boolean;
}

export type ApproverType = "role" | "user" | "position" | "manager_of_submitter" | "cost_center_owner" | "any_approver";

export interface ApproverSpec {
  type: ApproverType;
  ref?: string | null;
}

export interface StepSpec {
  mode: StepMode;
  quorum: number;
  approvers: ApproverSpec[];
  escalate_after_hours: number;
}

export interface PolicyConditions {
  min_amount_minor?: number | null;
  max_amount_minor?: number | null;
  entity_ids?: string[] | null;
  cost_center_ids?: string[] | null;
}

export interface Policy {
  id: string;
  name: string;
  subject_type: string;
  priority: number;
  conditions: PolicyConditions | null;
  steps: Partial<StepSpec>[];
  require_sod: boolean;
  active: boolean;
  created_at: string;
  updated_at: string;
}

export interface PolicyInput {
  name: string;
  subject_type: string;
  priority: number;
  conditions: PolicyConditions;
  steps: StepSpec[];
  require_sod: boolean;
  active: boolean;
}

export interface PoliciesResponse {
  items: Policy[];
  solo_mode: boolean;
  subject_types: string[];
}

export interface Delegation {
  id: string;
  from_user_id: string;
  to_user_id: string;
  from_name: string;
  to_name: string;
  starts_at: string;
  ends_at: string;
  max_amount_minor: number | null;
  subject_types: string[] | null;
  reason: string | null;
  revoked_at: string | null;
  created_at: string;
  /** Live right now (not revoked, inside its window) — computed by the API. */
  active: boolean;
}

export const DEFAULT_ESCALATION_HOURS = 48;
export const MAX_DELEGATION_DAYS = 180;

/** Query keys, in one place so mutations invalidate exactly what the lists read. */
export const approvalKeys = {
  all: ["approvals"] as const,
  inbox: ["approvals", "inbox"] as const,
  list: (view: string, status: string, offset: number) => ["approvals", "list", view, status, offset] as const,
  detail: (id: string | null) => ["approvals", "detail", id] as const,
  policies: ["approvals", "policies"] as const,
  delegations: ["approvals", "delegations"] as const,
  members: ["approvals", "directory", "members"] as const,
  roles: ["approvals", "directory", "roles"] as const,
  workspace: ["approvals", "workspace"] as const,
};

const SUBJECT_LABELS: Record<string, { one: string; many: string }> = {
  journal: { one: "Journal entry", many: "Journal entries" },
  journal_reversal: { one: "Journal reversal", many: "Journal reversals" },
  bill: { one: "Bill", many: "Bills" },
  bill_payment: { one: "Bill payment", many: "Bill payments" },
  payment: { one: "Payment", many: "Payments" },
  invoice: { one: "Invoice", many: "Invoices" },
  credit_note: { one: "Credit note", many: "Credit notes" },
  debit_note: { one: "Debit note", many: "Debit notes" },
  purchase_order: { one: "Purchase order", many: "Purchase orders" },
  vendor_bank_change: { one: "Vendor bank change", many: "Vendor bank changes" },
  period_reopen: { one: "Period re-opening", many: "Period re-openings" },
  payroll_run: { one: "Payroll run", many: "Payroll runs" },
  salary_advance: { one: "Salary advance", many: "Salary advances" },
  expense_claim: { one: "Expense claim", many: "Expense claims" },
  budget: { one: "Budget", many: "Budgets" },
};

function fallbackLabel(subjectType: string): string {
  const words = subjectType.replace(/[_.-]+/g, " ").trim();
  return words ? words.charAt(0).toUpperCase() + words.slice(1) : "Request";
}

/** "journal_reversal" -> "Journal reversal". */
export function subjectLabel(subjectType: string): string {
  if (subjectType === "*") return "Everything";
  return SUBJECT_LABELS[subjectType]?.one ?? fallbackLabel(subjectType);
}

/** "journal" -> "Journal entries"; "*" -> "Everything". */
export function subjectPlural(subjectType: string): string {
  if (subjectType === "*") return "Everything";
  const known = SUBJECT_LABELS[subjectType]?.many;
  if (known) return known;
  const label = fallbackLabel(subjectType);
  return /s$/i.test(label) ? label : `${label}s`;
}

/** Subjects the API always asks a fresh authenticator code for, whatever the amount. */
const SENSITIVE_SUBJECTS = new Set(["vendor_bank_change", "period_reopen", "payroll_run", "salary_advance"]);
const DEFAULT_STEP_UP_THRESHOLD_MINOR = 10_000_000; // ₹1,00,000

/**
 * A hint for the lock icon in lists. The API decides for real when the approval is sent (and
 * the detail view shows its own answer); this mirrors the rule so people are not surprised.
 */
export function likelyNeedsAuthenticator(
  row: { subject_type: string; amount_minor: number; requires_step_up?: boolean },
  thresholdMinor: number | null | undefined,
): boolean {
  if (typeof row.requires_step_up === "boolean") return row.requires_step_up;
  return SENSITIVE_SUBJECTS.has(row.subject_type) || Number(row.amount_minor) >= (thresholdMinor ?? DEFAULT_STEP_UP_THRESHOLD_MINOR);
}

/** How many approvals a step needs before it completes — the engine's own rule. */
export function approvalsNeeded(step: { mode: StepMode; quorum: number; approver_ids: string[] }): number {
  const pool = step.approver_ids.length;
  if (step.mode === "all") return Math.max(1, pool);
  if (step.mode === "quorum") return Math.max(1, Math.min(step.quorum, pool || step.quorum));
  return 1;
}

/** The person whose authority a decision carries: the delegator when acting on someone's behalf. */
export function signerOf(decision: ApprovalDecision): string {
  return decision.on_behalf_of ?? decision.decided_by;
}

/**
 * The delegation that lets `userId` act on a step, if any — the same test the engine applies
 * (live, covers the amount and the subject), oldest first.
 */
export function delegationFor(
  delegations: Delegation[] | undefined,
  userId: string,
  request: { subject_type: string; amount_minor: number },
  approverIds: string[],
): Delegation | null {
  const matches = (delegations ?? [])
    .filter((d) => d.active && d.to_user_id === userId && approverIds.includes(d.from_user_id))
    .filter((d) => d.max_amount_minor === null || Number(d.max_amount_minor) >= Number(request.amount_minor))
    .filter((d) => !d.subject_types || d.subject_types.includes(request.subject_type))
    .sort((a, b) => a.created_at.localeCompare(b.created_at));
  return matches[0] ?? null;
}
