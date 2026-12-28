"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { api, errorMessage } from "@/lib/api";
import { useOptionalSession } from "@/lib/session";

/** Millionths of a credit. One credit is one rupee of what the AI costs, as KoshAI estimates it. */
export const CREDIT = 1_000_000;

export interface MyCredits {
  granted_micro: number; used_micro: number; left_micro: number; asked_at: string | null; unlimited: boolean;
  items: { capability: string; calls: number; cost_micro: number }[];
}

/** The same words as NO_CREDITS in the API. */
export const NO_CREDITS = "You have no AI credits left. Ask the admin for more. You can still type simple entries.";
export const MY_CREDITS = ["my-credits"] as const;

/** "12" or "9.8". Rounded down, so nobody is promised more than they have. */
export const credits = (micro: number): string => (Math.floor(Math.max(0, micro) / (CREDIT / 10)) / 10).toLocaleString("en-IN", { maximumFractionDigits: 1 });

/** For what one thing cost: small amounts keep more digits. */
export function spent(micro: number): string {
  const value = micro / CREDIT;
  return value > 0 && value < 0.01 ? "under 0.01" : value.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

/** What this person has left. `out` is true only when it is known to be nothing. */
export function useMyCredits() {
  const session = useOptionalSession();
  const on = session?.ai_provider === "sarvam";
  const { data } = useQuery({ queryKey: MY_CREDITS, queryFn: () => api.get<MyCredits>("/support/credits"), enabled: on, refetchInterval: 30_000, retry: false });
  return { mine: on ? data : undefined, out: Boolean(on && data && !data.unlimited && data.left_micro <= 0) };
}

export function useAskForCredits() {
  const queries = useQueryClient();
  return useMutation({
    mutationFn: () => api.post<MyCredits>("/support/credits/ask"),
    onSuccess: (now) => { queries.setQueryData(MY_CREDITS, now); toast.success("The admin has been asked for more credits"); },
    onError: (err) => toast.error(errorMessage(err)),
  });
}
