"use client";

import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";

export interface Account {
  id: string; code: string; name: string; type: "asset" | "liability" | "equity" | "income" | "expense"; subtype: string;
  parent_id: string | null; is_postable: boolean; is_active: boolean; is_cash: boolean; is_contra: boolean; currency: string;
  system_key: string | null; schedule_iii_head: string | null; cash_flow_category: string; description: string | null;
  balance_minor?: number;
}

export const ACCOUNT_TYPE_LABEL: Record<Account["type"], string> = {
  asset: "Assets", liability: "Liabilities", equity: "Equity", income: "Income", expense: "Expenses",
};
export const ACCOUNT_TYPES: Account["type"][] = ["asset", "liability", "equity", "income", "expense"];

export function useAccounts(options: { withBalances?: boolean; includeInactive?: boolean } = {}) {
  return useQuery({
    queryKey: ["accounts", options.withBalances ?? false, options.includeInactive ?? false],
    queryFn: () => api.get<{ items: Account[]; subtypes: Record<string, string[]> }>("/ledger/accounts", {
      with_balances: options.withBalances, include_inactive: options.includeInactive,
    }),
    staleTime: 60_000,
  });
}

export function groupAccounts(accounts: Account[]): { type: Account["type"]; label: string; accounts: Account[] }[] {
  return ACCOUNT_TYPES.map((type) => ({ type, label: ACCOUNT_TYPE_LABEL[type], accounts: accounts.filter((a) => a.type === type) }))
    .filter((g) => g.accounts.length > 0);
}
