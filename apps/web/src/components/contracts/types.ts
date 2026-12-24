/** Shapes returned by apps/api/koshai/modules/contracts (service.py / esign.py). */

export type ContractStatus = "draft" | "ready" | "sent" | "viewed" | "signed" | "declined" | "expired" | "withdrawn";
export type LintStatus = "pass" | "warning" | "blocked";

export interface LintFinding {
  rule_id: string;
  code: string;
  severity: "block" | "warn";
  title: string;
  clause_id: string | null;
  excerpt: string;
  explanation: string;
  legal_basis: string;
  remedy: string;
  source: string;
}

export interface LintReport {
  status: LintStatus;
  blocks: number;
  warns?: number;
  findings: LintFinding[];
  linter_version?: string;
}

export interface TemplateVariable {
  name: string;
  type: "person_name" | "text" | "date" | "month" | "money" | "integer" | "choice" | "doc_ref";
  label: string;
  required: boolean;
  min: number | null;
  max: number | null;
  max_len: number | null;
  choices: { value: string; label: string }[] | null;
}

export interface TemplateClause {
  id: string;
  title: string;
  text: string;
  kind: "locked" | "parameterised" | "custom" | "additional";
  sha256?: string;
}

export interface TemplateSummary {
  id: string;
  key: string;
  title: string;
  category: string;
  description: string;
  origin: "system" | "custom";
  version: number;
  verification_status: "unverified" | "counsel_reviewed";
  review_banner: string | null;
  error?: string;
}

export interface TemplateDetail extends TemplateSummary {
  clauses: TemplateClause[];
  variables: TemplateVariable[];
  counterparty_variable: string;
}

export interface ContractRow {
  id: string;
  reference: string;
  title: string;
  category: string;
  template_key: string;
  counterparty_name: string;
  counterparty_email: string | null;
  linter_status: LintStatus;
  verification_status: string;
  status: ContractStatus;
  sent_at: string | null;
  expires_at: string | null;
  signed_at: string | null;
  created_at: string;
}

export interface ContractEvent { at: string; kind: string; actor_kind: string; ip: string | null; detail: Record<string, unknown> }

export interface ContractDetail extends ContractRow {
  variables: Record<string, unknown>;
  additional_clauses: { title: string; text: string }[];
  clauses: TemplateClause[];
  lint: LintReport;
  pdf_sha256: string | null;
  generated_at: string | null;
  certificate_id: string | null;
  certificate_sha256: string | null;
  close_reason: string | null;
  review_banner: string | null;
  template: { key: string; version: number; origin: string | null; title: string | null; variables: TemplateVariable[] };
  events: ContractEvent[];
  signature: { provider: string; signer_name: string; signer_email: string; signed_at: string; ip: string | null; user_agent: string | null; document_sha256: string } | null;
}

export interface VerifyResult {
  sha256: string;
  match: boolean;
  matched_as: "signed_document" | "completion_certificate" | null;
  detail: string;
  contract: { id: string; reference: string; title: string; status: string; counterparty_name?: string; signed_at?: string } | null;
}

export const STATUS_LABEL: Record<ContractStatus, string> = {
  draft: "Draft", ready: "Ready to send", sent: "Sent", viewed: "Opened by signer", signed: "Signed",
  declined: "Declined", expired: "Link expired", withdrawn: "Withdrawn",
};

export const EVENT_LABEL: Record<string, string> = {
  created: "Draft created", edited: "Edited", finalised: "Final PDF generated", sent: "Sent for signature",
  viewed: "Opened by the signer", otp_sent: "Code emailed to signer", otp_verified: "Signer confirmed their email",
  otp_failed: "Wrong code entered", email_mismatch: "Someone tried a different email address", signed: "Signed",
  declined: "Declined", withdrawn: "Withdrawn", expired: "Signing link expired", esp_failed: "eSign provider reported a failure",
};
