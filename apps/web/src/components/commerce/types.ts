/**
 * Shapes returned by the commerce API (`apps/api/koshai/modules/commerce`), taken from real
 * responses. Amounts are integer paise; rates are basis points; quantities are thousandths.
 */

export interface RuleCitation {
  key: string;
  code: string;
  title: string;
  regime: string;
  rule_id: string;
  source_ref: string | null;
  source_url: string | null;
  effective_from: string;
  effective_to: string | null;
  jurisdiction: string;
  verification_status: "verified" | "unverified" | "stale" | "superseded" | string;
}

/* ---------------------------------- parties --------------------------------- */

export type Registration = "registered" | "unregistered" | "composition" | "overseas";

export interface BankChange {
  id: string;
  party_id: string;
  source: string;
  status: "awaiting_confirmation" | "pending_approval" | "cooling_off" | "applied" | "cancelled" | "rejected" | string;
  old_account_masked: string | null;
  old_ifsc_masked: string | null;
  old_upi_masked: string | null;
  new_account_masked: string | null;
  new_ifsc_masked: string | null;
  new_upi_masked: string | null;
  new_holder_name: string | null;
  shared_with_party_ids: string[];
  reason: string | null;
  requested_by: string | null;
  confirmed_by: string | null;
  approval_request_id: string | null;
  effective_at: string | null;
  applied_at: string | null;
  closed_reason: string | null;
  created_at: string;
  vendor_name?: string;
  approval_status?: string | null;
}

export interface Hold {
  id: string;
  kind: string;
  reason: string;
  bank_change_id: string | null;
  created_at: string;
}

export interface Party {
  id: string;
  kind: "vendor" | "customer";
  name: string;
  legal_name: string | null;
  gstin: string | null;
  pan_masked: string | null;
  has_pan: boolean;
  registration: Registration;
  state_code: string | null;
  country: string;
  email: string | null;
  phone: string | null;
  address: string | null;
  payment_terms_days: number;
  default_account_id: string | null;
  default_tds_key: string | null;
  tds_payee_type: "individual_huf" | "other" | null;
  is_msme: boolean;
  msme_udyam: string | null;
  currency: string;
  verification_status: "verified" | "unverified" | string;
  status: "active" | "inactive" | "blocked" | string;
  notes: string | null;
  created_at: string;
  frozen: boolean;
  payable: boolean;
  bank?: { account_masked: string | null; ifsc_masked: string | null; upi_masked: string | null; holder_name: string | null } | null;
  open_bank_change?: BankChange | null;
  holds?: Hold[];
}

/* ----------------------------------- bills ---------------------------------- */

export interface DocLine {
  id: string;
  line_no: number;
  description: string;
  hsn_sac: string | null;
  quantity_milli: number;
  rate_minor: number;
  amount_minor: number;
  taxable_minor: number;
  gst_rate_bps: number;
  cgst_minor: number;
  sgst_minor: number;
  igst_minor: number;
  itc_eligible?: boolean;
  account_id: string;
  account_code: string;
  account_name: string;
}

export interface TdsDetail {
  key: string;
  rule: RuleCitation | null;
  reason: string;
  regime: string;
  section: string | null;
  rate_bps: number;
  tds_minor: number;
  base_minor: number;
  pan_missing: boolean;
  aggregate_threshold_minor: number | null;
  single_threshold_minor: number | null;
  aggregate_before_minor: number;
  aggregate_after_minor: number;
}

export type DuplicateFlag =
  | { kind: "near_duplicate"; bill_id: string; invoice_number: string; bill_date: string; total_minor: number }
  | { kind: "file_hash"; object_id: string; filename: string; uploaded_by_name: string | null; uploaded_at: string; same_uploader: boolean; bill_id?: string; invoice_number?: string }
  | { kind: "ai_risk"; object_id: string; probability: number }
  | { kind: string; [key: string]: unknown };

export type BillStatus = "draft" | "pending" | "posted" | "rejected" | "void" | "reversed";

export interface Bill {
  id: string;
  entity_id: string;
  vendor_id: string;
  vendor_name: string;
  vendor_verification_status: string;
  po_id: string | null;
  po_number: string | null;
  invoice_number: string;
  bill_date: string;
  due_date: string;
  currency: string;
  place_of_supply: string | null;
  supply_type: "intra_state" | "inter_state" | "import" | string;
  reverse_charge: boolean;
  subtotal_minor: number;
  discount_minor: number;
  taxable_minor: number;
  cgst_minor: number;
  sgst_minor: number;
  igst_minor: number;
  round_off_minor: number;
  total_minor: number;
  settled_minor: number;
  tds_key: string | null;
  tds_rate_bps: number;
  tds_minor: number;
  tax_detail: { gst?: { rules?: RuleCitation[]; supply_type?: string }; tds?: TdsDetail | null; tds_skipped?: boolean };
  match_status: "not_applicable" | "matched" | "mismatch" | "overridden" | string;
  match_detail: { lines?: { line_no?: number; result?: string; issues?: unknown }[] } & Record<string, unknown>;
  match_override_reason: string | null;
  duplicate_flags: DuplicateFlag[];
  duplicates_cleared_reason: string | null;
  duplicates_blocking: boolean;
  status: BillStatus;
  source: string;
  notes: string | null;
  approval_request_id: string | null;
  approval_status: string | null;
  resolution: string | null;
  posted_entry_id: string | null;
  reversal_entry_id: string | null;
  lines?: DocLine[];
  attachments?: { object_id: string; filename: string }[];
  outstanding_minor: number;
  tds_remaining_minor: number;
  cash_payable_minor: number;
  payment_status: "unpaid" | "partial" | "paid" | string;
}

/* --------------------------------- invoices --------------------------------- */

export type DocType = "invoice" | "credit_note" | "debit_note";

export interface Invoice {
  id: string;
  customer_id: string;
  customer_name: string;
  doc_type: DocType;
  original_invoice_id: string | null;
  number: string | null;
  invoice_date: string;
  due_date: string | null;
  currency: string;
  place_of_supply: string | null;
  supply_type: string;
  flags: unknown[];
  subtotal_minor: number;
  taxable_minor: number;
  cgst_minor: number;
  sgst_minor: number;
  igst_minor: number;
  total_minor: number;
  settled_minor: number;
  tax_detail: { gst_citations?: RuleCitation[]; unverified_rules?: boolean; export?: boolean; zero_rated?: boolean };
  status: string;
  reason: string | null;
  notes: string | null;
  posted_entry_id: string | null;
  lines?: DocLine[];
  outstanding_minor: number;
  credit_applications?: { invoice_id: string; amount_minor: number }[];
}

/* --------------------------------- payments --------------------------------- */

export interface Allocation {
  bill_id: string | null;
  invoice_id: string | null;
  amount_minor: number;
  tds_minor: number;
  number?: string | null;
}

export interface Payment {
  id: string;
  direction: "outbound" | "inbound";
  party_id: string;
  party_name?: string;
  payment_date: string;
  amount_minor: number;
  fee_minor: number;
  method: string;
  reference: string | null;
  status: string;
  unapplied_minor?: number;
  allocations?: Allocation[];
  created_at: string;
}

/* ----------------------------------- aging ---------------------------------- */

export const BUCKETS = ["current", "1_30", "31_60", "61_90", "90_plus"] as const;
export type Bucket = (typeof BUCKETS)[number];
export const BUCKET_LABEL: Record<Bucket, string> = { current: "Not yet due", "1_30": "1–30 days", "31_60": "31–60", "61_90": "61–90", "90_plus": "Over 90" };

export interface Aging {
  side: "ar" | "ap";
  as_of: string;
  buckets: Record<Bucket, number>;
  total_minor: number;
  by_party: ({ party_id: string; party_name: string; total_minor: number } & Record<Bucket, number>)[];
  items: { id: string; number: string; doc_type?: string; party_id: string; party_name: string; due_date: string; outstanding_minor: number; days_overdue: number; bucket: Bucket }[];
  unapplied_advances_minor: number;
  ties_to_ledger: { control_account: string; subledger_minor: number; ledger_minor: number; difference_minor: number; ok: boolean };
}

/* ----------------------------------- cards ---------------------------------- */

export interface Card {
  id: string;
  entity_id: string;
  nickname: string;
  last4: string;
  masked_number: string;
  issuer: string;
  network: string;
  holder_user_id: string | null;
  holder_name: string | null;
  holder_full_name: string | null;
  statement_day: number | null;
  credit_limit_minor: number | null;
  liability_account_code: string;
  liability_account_name: string;
  csv_mapping: Record<string, string> | null;
  status: "active" | "closed";
  balance_minor: number;
  utilisation_bps: number | null;
  available_minor: number | null;
}

export interface CardStatement {
  id: string;
  card_id: string;
  period_start: string;
  period_end: string;
  statement_date: string | null;
  due_date: string | null;
  closing_balance_minor: number | null;
  parser: string;
  row_count: number;
  new_count: number;
  duplicate_count: number;
  imported_at: string;
  transactions: number;
  open_transactions: number;
  paid_minor: number;
}

export interface StatementImport {
  statement: CardStatement;
  rows: number;
  new: number;
  duplicates: number;
  idempotent_replay: boolean;
  parser: string;
  auto_matched: number;
  suggested: number;
  subscriptions_detected: number;
  anomalies: number;
  limit_alert: unknown;
}

export type TxnStatus = "unmatched" | "suggested" | "matched" | "expensed" | "pending" | "ignored" | string;

export interface CardTxn {
  id: string;
  card_id: string;
  card_nickname: string;
  card_last4: string;
  statement_id: string | null;
  txn_date: string;
  description: string;
  amount_minor: number;
  kind: "charge" | "refund" | "payment" | "fee" | "interest" | "reversal" | string;
  status: TxnStatus;
  match_type: string | null;
  match_confidence: number | null;
  match_detail: Record<string, unknown>;
  matched_bill_number: string | null;
  expense_account_code: string | null;
  expense_account_name: string | null;
  approval_request_id: string | null;
  subscription_id: string | null;
  has_receipt: boolean;
  memo: string | null;
}

export interface Subscription {
  id: string;
  card_id: string;
  card_nickname?: string;
  merchant_norm: string;
  display_name: string;
  cadence: "weekly" | "monthly" | "quarterly" | "yearly";
  expected_amount_minor: number;
  occurrences: number;
  first_charged_on: string;
  last_charged_on: string;
  next_expected_on: string;
  status: "active" | "dismissed";
}

export interface CardAlert {
  id: string;
  card_id: string;
  card_nickname?: string;
  kind: "price_change" | "duplicate_charge" | "limit_utilisation";
  transaction_id: string | null;
  subscription_id: string | null;
  detail: Record<string, unknown>;
  status: "open" | "resolved";
  created_at: string;
}

/* ---------------------------------- helpers --------------------------------- */

export const commerceKeys = {
  all: ["commerce"] as const,
  parties: (kind: "vendor" | "customer", filter: Record<string, unknown> = {}) => ["commerce", kind, filter] as const,
  party: (id: string | null) => ["commerce", "party", id] as const,
  bills: (filter: Record<string, unknown>) => ["commerce", "bills", filter] as const,
  bill: (id: string | null) => ["commerce", "bill", id] as const,
  invoices: (filter: Record<string, unknown>) => ["commerce", "invoices", filter] as const,
  invoice: (id: string | null) => ["commerce", "invoice", id] as const,
  payments: (filter: Record<string, unknown>) => ["commerce", "payments", filter] as const,
  aging: (side: "ar" | "ap", asOf: string | null) => ["commerce", "aging", side, asOf] as const,
  bankChanges: ["commerce", "bank-changes"] as const,
  cards: ["commerce", "cards"] as const,
  txns: (filter: Record<string, unknown>) => ["commerce", "card-txns", filter] as const,
  statements: (cardId: string) => ["commerce", "card-statements", cardId] as const,
  subscriptions: ["commerce", "subscriptions"] as const,
  alerts: ["commerce", "alerts"] as const,
};

/** Display rate in basis points as a percentage ("18%", "0.25%"). */
export const ratePct = (bps: number) => `${(bps / 100).toLocaleString("en-IN", { maximumFractionDigits: 2 })}%`;
