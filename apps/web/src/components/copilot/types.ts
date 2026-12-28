import type { RuleCitation } from "@/components/commerce/types";

/** Shapes returned by /copilot — kept to the fields the screens read. */

export interface ComplianceFacts {
  entity_id: string | null;
  entity_type: string | null;
  state: string | null;
  gst_registered: boolean | null;
  gst_filing: "monthly" | "qrmp" | "composition" | null;
  tds_deductor: boolean | null;
  pf_registered: boolean | null;
  esi_registered: boolean | null;
  pt_registered: boolean | null;
  annual_turnover_minor: number;
  turnover_source: string;
  headcount: number;
  headcount_source: string;
  sources: Record<string, string>;
}

export interface ComplianceProfile {
  gst_registered: boolean | null;
  gst_filing: "monthly" | "qrmp" | "composition" | null;
  tds_deductor: boolean | null;
  pf_registered: boolean | null;
  esi_registered: boolean | null;
  pt_registered: boolean | null;
  annual_turnover_minor: number | null;
  headcount: number | null;
  updated_at?: string;
}

export interface Completion {
  id: string;
  completed_on: string;
  evidence_note: string;
  reference: string | null;
}

export interface CalendarItem {
  key: string;
  rule_key: string;
  title: string;
  form: string | null;
  period: string;
  due_date: string;
  authority: string;
  regime: string | null;
  verification_status: string;
  source_ref: string | null;
  note: string;
  applicability: "applies" | "to_confirm";
  reasons: string[];
  /** "earlier": the date passed before this workspace existed. */
  status: "overdue" | "earlier" | "upcoming" | "completed";
  completion: Completion | null;
  citation: RuleCitation;
}

export interface CalendarResponse {
  as_of: string;
  window: { from: string; to: string };
  facts: ComplianceFacts;
  items: CalendarItem[];
  total: number;
  not_applicable: { rule_key: string; title: string; reasons: string[] }[];
  advisory_notice: string;
  note: string;
}

export interface Obligation {
  rule_key: string;
  title: string;
  form: string | null;
  authority: string | null;
  applicability: "applies" | "to_confirm";
  reasons: string[];
  basis: string | null;
  citation?: RuleCitation;
}

export interface RunwaySide {
  cash_minor: number;
  net_burn_minor: number;
  gross_burn_minor: number;
  runway_months: string | null;
  runway_status: string;
  projection: { cash_out_month: string | null; months_until_cash_out: number | null; closing_cash_minor: number; cash_by_month: { month: string; closing_cash_minor: number }[] };
}

export interface HireCost {
  per_employee: { monthly_gross_minor: number; monthly_employer_statutory_minor: number; monthly_cost_to_company_minor: number; monthly_net_pay_minor: number; annual_cost_to_company_minor: number };
  total: { count: number; monthly_gross_minor: number; monthly_employer_statutory_minor: number; monthly_cost_to_company_minor: number; annual_cost_to_company_minor: number };
  employer_statutory_breakdown: Record<string, number>;
  rule_citations: RuleCitation[];
  unverified_rules: boolean;
  warnings: string[];
  esi: { covered: boolean; reason: string | null };
}

export interface SimulationResult {
  kind: "hire" | "turnover" | "fundraise";
  as_of: string;
  facts_before: ComplianceFacts;
  cost?: HireCost;
  headcount?: { before: number; after: number; source: string };
  turnover?: { before_minor: number; after_minor: number; source: string };
  fundraise?: { amount_minor: number; foreign_investors: boolean };
  runway?: { baseline: RunwaySide; scenario: RunwaySide };
  obligations: { before: Obligation[]; after: Obligation[]; starts: Obligation[]; stops: Obligation[] };
  ca_checklist: string[];
  disclaimer: string;
}

export interface CorpusChunk {
  id: string;
  chunk_key: string;
  version: number;
  topic: string;
  authority: string;
  regime: string;
  regime_label: string;
  act_or_rule: string;
  section_ref: string;
  title: string;
  jurisdiction_state: string;
  effective_from: string;
  effective_to: string | null;
  source_ref: string | null;
  source_url: string | null;
  verification_status: string;
  effective_status: "verified" | "attested" | "disputed" | "unverified" | "stale" | "superseded";
  conflicting_rulings: boolean;
  notes: string | null;
  is_current: boolean;
  content?: string;
}

export interface Attestation {
  id: string;
  status: "confirmed" | "disputed";
  reviewer_name: string;
  icai_membership_no: string;
  note: string | null;
  chunk_version: number;
  created_at: string;
}

export interface ChunkDetail extends CorpusChunk {
  content: string;
  attestations: Attestation[];
}
