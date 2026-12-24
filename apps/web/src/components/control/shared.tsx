"use client";

/**
 * Small pieces shared by the people, payroll, audit, integrations, workflows and close screens:
 * URL-synced tabs and drawers, the "unverified" badge, and the posted-vs-pending wording.
 */

import { useQueryClient } from "@tanstack/react-query";
import { ShieldAlert } from "lucide-react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useCallback } from "react";
import { Badge } from "@/components/ui/card";
import { Tooltip } from "@/components/ui/tooltip";
import { cn } from "@/lib/cn";

/** Read and write query-string state (tab, open drawer) so links and the back button work. */
export function useUrlState() {
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const set = useCallback(
    (changes: Record<string, string | null>) => {
      const next = new URLSearchParams(params.toString());
      for (const [key, value] of Object.entries(changes)) {
        if (value === null || value === "") next.delete(key);
        else next.set(key, value);
      }
      router.push(next.size ? `${pathname}?${next}` : pathname, { scroll: false });
    },
    [params, pathname, router],
  );
  return { params, set, get: (key: string) => params.get(key) };
}

/** Any statutory figure or rule that has not been verified by a professional. */
export function UnverifiedBadge({ className, short = false }: { className?: string; short?: boolean }) {
  const badge = (
    <span className={cn("inline-flex", className)}>
      <Badge tone="warn"><ShieldAlert className="h-3 w-3" aria-hidden="true" />{short ? "Unverified" : "Unverified — confirm with your CA"}</Badge>
    </span>
  );
  if (!short) return badge;
  return <Tooltip content="This comes from a statutory rule that has not been verified by a professional yet. Confirm with your CA.">{badge}</Tooltip>;
}

/**
 * Many actions return a finished result in a solo workspace and a pending approval in a team one.
 * Given the status the API returned, say which happened.
 */
export function outcomeText(status: string | null | undefined, done: string, pendingStatuses: string[] = ["submitted", "pending"]): string {
  return status && pendingStatuses.includes(status) ? "Sent for approval — a second person must approve" : done;
}

/** Invalidate everything a ledger posting can change, plus the caller's own keys. */
export function useLedgerSync() {
  const queryClient = useQueryClient();
  return useCallback(
    (...own: (readonly unknown[])[]) => {
      for (const key of [["journals"], ["accounts"], ["reports"], ["dashboard"], ["approvals"], ...own]) {
        void queryClient.invalidateQueries({ queryKey: key });
      }
    },
    [queryClient],
  );
}

/** INR per unit x 10^8 (how the API stores exchange rates) to a readable rate and back. */
export const rateFromE8 = (e8: number | null | undefined) => (e8 ? (e8 / 1e8).toLocaleString("en-IN", { maximumFractionDigits: 6 }) : "—");

export function rateToE8(text: string): number | null {
  const clean = text.replace(/,/g, "").trim();
  if (!/^\d+(\.\d{1,8})?$/.test(clean)) return null;
  const [whole, frac = ""] = clean.split(".");
  const value = Number(whole) * 1e8 + Number((frac + "00000000").slice(0, 8));
  return value > 0 && Number.isSafeInteger(value) ? value : null;
}
