export interface JournalRow {
  id: string; seq: number; entry_date: string; posted_at: string; entry_type: string; narration: string;
  source_type: string | null; source_id: string | null; total_minor: number; currency: string; entity_id: string;
  reverses_entry_id: string | null; created_by_name: string | null; is_reversed: boolean;
}

export interface JournalLine {
  id: string; line_no: number; account_id: string; account_code: string; account_name: string; account_type: string;
  debit_minor: number; credit_minor: number; txn_currency: string | null; txn_amount_minor: number | null; fx_rate_e8: number | null;
  cost_center_id: string | null; cost_center_name: string | null; party_type: string | null; party_id: string | null; memo: string | null;
}

export interface JournalEntry extends JournalRow {
  entry_hash_hex: string; prev_hash_hex: string; entity_name: string; period_name: string;
  reversed_by_id: string | null; reverses_seq: number | null; approval_request_id: string | null;
  metadata: Record<string, unknown>; lines: JournalLine[];
}

export interface Proposal {
  id: string; kind: "journal" | "reversal"; status: "pending" | "posted" | "rejected" | "cancelled" | "failed";
  approval_request_id: string | null; posted_entry_id: string | null; approval_status: string | null; resolution: string | null;
  payload: { narration?: string; entry_date?: string; lines?: { debit_minor: number }[]; reason?: string };
  created_at: string; created_by_name?: string;
}

export interface VerifyReport {
  ok: boolean;
  ledger: {
    database: { ok: boolean; checked: number; first_bad_seq: number | null; head_matches: boolean };
    independent: { ok: boolean; checked: number; first_bad_seq: number | null; reason: string | null; head_hash: string | null };
  };
  audit_log: { ok: boolean; checked: number; first_bad_seq: number | null };
}

export const ENTRY_TYPES = ["standard", "opening", "adjustment", "accrual", "reversal", "closing", "payroll", "fx_revaluation", "elimination"] as const;
