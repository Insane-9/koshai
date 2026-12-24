/** Shapes returned by the audit and trust API (`apps/api/koshai/modules/audit`). Amounts are paise. */

export type Severity = "critical" | "high" | "medium" | "low" | "info";
export type FindingStatus = "open" | "acknowledged" | "resolved" | "false_positive" | "cleared" | string;

export interface Finding {
  id: string;
  detector: string;
  kind: "condition" | "event" | string;
  severity: Severity;
  title: string;
  explanation: string;
  evidence: Record<string, unknown>;
  status: FindingStatus;
  party_id: string | null;
  account_id: string | null;
  subject_user_id: string | null;
  amount_minor: number | null;
  first_seen_at: string;
  last_seen_at: string;
  seen_count: number;
  cleared_at: string | null;
  acknowledged_at: string | null;
  resolved_at: string | null;
  resolution_note: string | null;
  history?: LogRow[];
}

export interface AuditSummary {
  open_by_severity: Partial<Record<Severity, number>>;
  by_status: { status: string; severity: string; n: number }[];
  last_run: { id: string; status: string; trigger_kind: string; as_of: string; started_at: string; finished_at: string | null; findings_new: number } | null;
  chains_ok: Record<string, boolean> | null;
}

export interface DetectorRunResult { new: number; findings: number; status: "ok" | "skipped" | "failed" | string; reason: string | null; capped: boolean; stats: Record<string, unknown> }

export interface AuditRun {
  id: string;
  trigger_kind: string;
  status: string;
  as_of: string;
  started_at: string;
  finished_at: string | null;
  detectors: Record<string, DetectorRunResult>;
}

export interface Detector {
  key: string;
  title: string;
  description: string;
  kind: string;
  enabled: boolean;
  defaults: Record<string, number | number[]>;
  params: Record<string, number | number[]>;
  overridden: string[];
}

export interface Suppression {
  id: string;
  detector: string;
  reason: string;
  party_id: string | null;
  account_id: string | null;
  subject_user_id: string | null;
  expires_at: string;
  revoked_at: string | null;
  created_at: string;
  created_by_name: string | null;
  active: boolean;
}

export interface BenfordDigit { digit: number; count: number; observed_pct: number; expected_pct: number; deviation_pct: number }

export interface BenfordPopulation {
  population: string;
  label: string;
  sample_size: number;
  min_sample: number;
  digits: BenfordDigit[];
  chi_square: number;
  mad: number;
  chi_square_threshold: number;
  mad_threshold: number;
  degrees_of_freedom: number;
  verdict: "conforms" | "nonconforming" | "insufficient_sample" | string;
}

export interface LogRow {
  id: number;
  seq: number;
  at: string;
  actor_user_id: string | null;
  actor_name: string | null;
  actor_kind: string;
  action: string;
  subject_type: string | null;
  subject_id: string | null;
  detail: Record<string, unknown> | null;
  ip: string | null;
  request_id: string | null;
  hash: string;
}

export interface ChainCheck { ok: boolean; checked: number; first_bad_seq: number | null; reason: string | null; head_hash: string | null }
export interface ChainReport { ok: boolean; ledger: ChainCheck; audit_log: ChainCheck }

export interface Sample {
  method: string;
  seed: string;
  population_size: number;
  population_total_minor: number;
  sample_size: number;
  selection_digest: string;
  items: { id: string; seq: number; amount_minor: number; entry_date: string; narration: string; label: string }[];
}

export interface EngagementMember { user_id: string; full_name: string; email: string; added_at: string; removed_at: string | null; expires_at: string | null; membership_status: string }

export interface Engagement {
  id: string;
  firm_name: string;
  lead_auditor_name: string;
  lead_auditor_email: string | null;
  entity_ids: string[] | null;
  period_from: string;
  period_to: string;
  starts_on: string;
  ends_on: string;
  status: "active" | "closed" | "expired" | string;
  scope_note: string | null;
  ended_at: string | null;
  ended_reason: string | null;
  days_remaining: number | null;
  access_open: boolean;
  members?: EngagementMember[];
}

export interface Voucher {
  id: string;
  seq: number;
  entry_date: string;
  entry_type: string;
  narration: string;
  source_type: string;
  total_minor: number;
  entry_hash: string;
  attachments: { id: string; filename?: string | null }[];
}

export interface WorkspaceExport {
  id: string;
  status: "queued" | "running" | "ready" | "failed" | string;
  size_bytes: number | null;
  sha256: string | null;
  error: string | null;
  requested_by_name: string | null;
  requested_at: string;
  finished_at: string | null;
}

export interface Offboarding {
  pending: {
    id: string;
    status: string;
    requested_at: string;
    requested_by_name: string | null;
    confirm_after: string;
    expires_at: string;
    can_confirm: boolean;
  } | null;
  acknowledgement: string;
}

export const auditKeys = {
  all: ["audit"] as const,
  summary: ["audit", "summary"] as const,
  findings: (filter: Record<string, string | number>) => ["audit", "findings", filter] as const,
  finding: (id: string | null) => ["audit", "finding", id] as const,
  detectors: ["audit", "detectors"] as const,
  runs: ["audit", "runs"] as const,
  suppressions: ["audit", "suppressions"] as const,
  benford: (from: string, to: string) => ["audit", "benford", from, to] as const,
  log: (filter: Record<string, string | number>) => ["audit", "log", filter] as const,
  subject: (type: string | null, id: string | null) => ["audit", "subject", type, id] as const,
  engagements: ["audit", "engagements"] as const,
  engagement: (id: string | null) => ["audit", "engagement", id] as const,
  vouchers: (id: string | null, offset: number) => ["audit", "engagement", id, "vouchers", offset] as const,
  exports: ["trust", "exports"] as const,
  offboarding: ["trust", "offboarding"] as const,
};

export const SEVERITIES: Severity[] = ["critical", "high", "medium", "low", "info"];

export const FINDING_STATUS_LABEL: Record<string, string> = {
  open: "Open", acknowledged: "Acknowledged", resolved: "Resolved", false_positive: "False positive", cleared: "Cleared",
};

/** "split_threshold" -> "Split threshold". */
const PARAM_LABEL: Record<string, string> = {
  window_days: "Look back (days)", within_days: "Close together (days)", min_sample: "Fewest entries to judge",
  min_count: "Fewest occurrences", min_reversals: "Fewest reversals", max_rate_pct: "Highest normal rate (%)",
  max_share_pct: "Highest normal share (%)", min_fraction_pct: "Smallest piece (% of the band)",
  min_amount: "Ignore amounts below", min_amount_minor: "Ignore amounts below", high_amount: "Treat as high from",
  high_amount_minor: "Treat as high from", round_unit: "Counts as round", round_unit_minor: "Counts as round",
  work_start_hour: "Workday starts (hour)", work_end_hour: "Workday ends (hour)", max_lag_days: "Longest normal delay (days)",
  high_lag_days: "Treat as high after (days)", tolerance: "Allowed balance", tolerance_minor: "Allowed balance",
  grace_days: "Days allowed to clear", dormant_days: "Dormant after (days)", recent_days: "Recent means (days)",
};

export const humanKey = (key: string) => {
  if (PARAM_LABEL[key]) return PARAM_LABEL[key];
  const words = key.replace(/[._]+/g, " ").trim();
  return words ? words.charAt(0).toUpperCase() + words.slice(1) : key;
};

/** Parameter names whose value is an amount in paise. */
export const isMoneyParam = (key: string) => key.endsWith("_minor");
