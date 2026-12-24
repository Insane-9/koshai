/** Shapes returned by the platform API (`apps/api/koshai/modules/platform`). Amounts are paise. */

export type WorkflowStatus = "draft" | "enabled" | "disabled" | "archived";

export interface Rendering {
  summary: string;
  trigger: string;
  steps: { id: string; action: string; text: string; after: string[] }[];
  warnings: string[];
  required_permissions: string[];
}

export interface Workflow {
  id: string;
  name: string;
  description: string | null;
  status: WorkflowStatus;
  status_reason: string | null;
  owner_user_id: string;
  current_version: number;
  trigger_event: string;
  emits: string[];
  source: "manual" | "drafter";
  source_text: string | null;
  enabled_at: string | null;
  created_at: string;
  updated_at: string;
  definition?: Record<string, unknown>;
  summary?: string;
  rendering?: Rendering;
}

export interface Problem { code: string; message: string; step: string | null }

export interface Validation { valid: boolean; definition: Record<string, unknown>; rendering: Rendering; emits: string[] }

export interface Draft {
  text: string;
  definition: Record<string, unknown> | null;
  description: Rendering | null;
  name: string | null;
  problems: Problem[];
  refused: boolean;
  source: string;
  message: string;
}

export interface DryRun {
  matches: boolean;
  reason: string | null;
  event: { type: string; payload: Record<string, unknown> };
  steps: { id: string; action: string; required_permission: string; permission_ok: boolean; would_run: boolean; reason: string | null; params: unknown }[];
  side_effects: string;
  rendering: Rendering;
}

export interface Version { version: number; summary: string; created_at: string; created_by_name: string | null }

export interface Run {
  id: string;
  workflow_id: string;
  workflow_name: string;
  version: number;
  trigger_event_type: string;
  attempt_no: number;
  retry_of: string | null;
  status: string;
  error_code: string | null;
  error: string | null;
  elapsed_ms: number | null;
  next_wake_at: string | null;
  created_at: string;
  finished_at: string | null;
  trigger_payload?: Record<string, unknown>;
  steps?: { step_id: string; action: string; position: number; status: string; attempts: number; input: unknown; output: unknown; error_code: string | null; error: string | null }[];
}

export interface Proposal {
  id: string;
  workflow_id: string;
  workflow_name: string;
  run_id: string;
  step_id: string;
  journal: { narration: string; entry_date: string; lines: { account: string; debit_minor: number; credit_minor: number; memo: string | null }[] };
  amount_minor: number;
  narration: string;
  status: "awaiting_confirmation" | "submitted" | "declined";
  approval_request_id: string | null;
  approval_status: string | null;
  decided_at: string | null;
  decline_reason: string | null;
  created_at: string;
}

export interface CatalogueEvent {
  type: string;
  title: string;
  description: string;
  module: string;
  payload: { field: string; type: string; description: string }[];
  amount_field: string | null;
  documented: boolean;
  observed: boolean;
  plugin_scope: string | null;
}

export interface CatalogueAction {
  name: string;
  title: string;
  description: string;
  params_schema: { properties?: Record<string, { title?: string; description?: string }>; required?: string[] };
  outputs: Record<string, string>;
  required_permission: string;
  emits: string[];
}

export interface Catalogue { events: CatalogueEvent[]; actions: CatalogueAction[]; unsafe_actions: string }

export interface Plugin {
  id: string;
  name: string;
  display_name: string;
  version: string;
  publisher: string;
  homepage: string | null;
  description: string | null;
  scopes: string[];
  events: string[];
  endpoint_url: string;
  status: "active" | "suspended" | string;
  suspended_reason: string | null;
  suspended_at: string | null;
  api_key_prefix: string | null;
  consecutive_failures: number;
  installed_at: string;
}

export interface Manifest {
  name: string; display_name: string; version: string; publisher: string; endpoint_url: string;
  scopes: string[]; events: string[]; description?: string | null; homepage?: string | null;
}

export interface ConsentSummary {
  name: string; display_name: string; version: string; publisher: string; homepage: string | null; endpoint_url: string;
  requested_scopes: { scope: string; description: string }[];
  events: { type: string; required_scope: string }[];
}

export interface Delivery {
  id: string;
  plugin_id: string;
  origin: string;
  event_type: string;
  status: "pending" | "delivered" | "failed" | "cancelled";
  attempts: number;
  max_attempts: number;
  next_attempt_at: string | null;
  last_status_code: number | null;
  last_error: string | null;
  replay_of: string | null;
  created_at: string;
  finished_at: string | null;
  payload?: unknown;
  attempt_log?: { attempt_no: number; at: string; outcome: string; status_code: number | null; error: string | null; duration_ms: number | null; resolved_ip: string | null }[];
}

export const platformKeys = {
  all: ["platform"] as const,
  workflows: (status: string, offset: number) => ["platform", "workflows", status, offset] as const,
  workflow: (id: string | null) => ["platform", "workflow", id] as const,
  versions: (id: string | null) => ["platform", "workflow", id, "versions"] as const,
  runs: (workflowId: string | null, status: string, offset: number) => ["platform", "runs", workflowId, status, offset] as const,
  run: (id: string | null) => ["platform", "run", id] as const,
  proposals: (status: string, offset: number) => ["platform", "proposals", status, offset] as const,
  catalogue: ["platform", "catalogue"] as const,
  plugins: ["platform", "plugins"] as const,
  plugin: (id: string | null) => ["platform", "plugin", id] as const,
  deliveries: (id: string | null, offset: number) => ["platform", "plugin", id, "deliveries", offset] as const,
  delivery: (id: string | null) => ["platform", "delivery", id] as const,
};

export const RUN_TONE: Record<string, "neutral" | "pos" | "neg" | "warn" | "info"> = {
  succeeded: "pos", failed: "neg", running: "info", queued: "info", waiting: "info", awaiting_confirmation: "warn", cancelled: "neutral", skipped: "neutral",
};

export const pretty = (value: unknown) => JSON.stringify(value, null, 2);

/** "commerce.bill_posted" -> "Bill posted" */
export function eventLabel(type: string): string {
  const words = (type.split(".").at(-1) ?? type).replace(/_/g, " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}
