/** Shapes from `/mail/mailboxes` and `/connectors/*` (apps/api/koshai/modules/{mail,connectors}). */

import { useQueryClient } from "@tanstack/react-query";
import { useCallback } from "react";

export type How = "google" | "microsoft" | "imap" | "forward" | "razorpay_login" | "razorpay_key" | "stripe" | "channel" | "card" | "notion" | "webhook" | "later";
export type Group = "mail" | "payments" | "bank" | "cards" | "other";

export interface CatalogueEntry {
  key: string; group: Group; name: string; how: How; blurb: string; type?: ChannelType;
  state: "ready" | "needs_setup" | "coming_soon";
}
export type ChannelType = "gateway" | "upi" | "wallet" | "bank";
export interface Catalogue { items: CatalogueEntry[]; redirect_uri: string; microsoft_admin_url: string | null }

export interface Mailbox {
  id: string; provider: "gmail" | "microsoft365" | "imap" | "manual_relay"; email: string; label: string | null;
  status: "active" | "needs_reauth" | "paused" | "error" | "disconnected"; signed_in: boolean; last_error: string | null;
  last_synced_at: string | null; financial_count: number; dropped_non_financial: number;
}
export interface Connector {
  id: string; provider: string; display_name: string; status: string; last_sync_at: string | null; last_error: string | null;
  auth_kind: "oauth" | "api_key" | null; account_ref: string | null; config: { type?: ChannelType }; has_credentials: boolean;
  webhook_path: string | null; webhook_secret?: string;
}
export type ItemState = "to_review" | "awaiting_approval" | "recorded" | "ignored" | "not_final";
export interface Transaction {
  id: string; connector_id: string; channel: string; provider: string; kind: "payment" | "debit" | "refund" | "settlement";
  external_id: string; status: string; state: ItemState; amount_minor: number; fee_minor: number; tax_minor: number; currency: string;
  method: string | null; reference: string | null; settlement_ref: string | null; utr: string | null; occurred_at: string;
}
export interface Totals { items: { connector_id: string; to_review: number; in_minor: number; out_minor: number }[]; to_review: number }

export const keys = {
  all: ["integrations"] as const,
  catalogue: ["integrations", "catalogue"] as const,
  mailboxes: ["integrations", "mailboxes"] as const,
  messages: ["integrations", "messages"] as const,
  connectors: ["integrations", "connectors"] as const,
  totals: ["integrations", "totals"] as const,
  transactions: (params: unknown) => ["integrations", "transactions", params] as const,
};

export const KIND_LABEL: Record<Transaction["kind"], string> = { payment: "Money in", debit: "Money out", refund: "Refund", settlement: "Settlement to bank" };
export const STATE_LABEL: Record<ItemState, string> = {
  to_review: "To review", awaiting_approval: "Waiting for approval", recorded: "In the books", ignored: "Ignored", not_final: "Not completed",
};
export const PROVIDER_LABEL: Record<string, string> = {
  gmail: "Google", microsoft365: "Microsoft", imap: "IMAP", manual_relay: "Forwarding", razorpay: "Razorpay", stripe: "Stripe",
  channel: "Payment channel", custom_webhook: "Webhook", notion: "Notion", tally: "Tally", zoho_books: "Zoho Books",
};
/** Connections whose transactions can also be brought in as a CSV file. */
export const TAKES_STATEMENT = new Set(["channel", "custom_webhook", "razorpay", "stripe"]);

/** Refetch everything on the Integrations screen. The first sync runs in the background, so look again shortly after. */
export function useIntegrationsSync() {
  const qc = useQueryClient();
  return useCallback((again = false) => {
    const go = () => { void qc.invalidateQueries({ queryKey: keys.all }); };
    go();
    if (again) for (const ms of [2500, 6000, 12000]) setTimeout(go, ms);
  }, [qc]);
}
