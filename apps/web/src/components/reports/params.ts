"use client";

import { useQuery } from "@tanstack/react-query";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useCallback } from "react";
import { api } from "@/lib/api";
import { fyStart, todayIST } from "@/lib/format";
import { DEFAULT_PERIOD, isIsoDate, isPeriodPreset, resolvePreset, type Period, type PeriodPreset } from "./periods";
import type { Entity } from "./types";

type Patch = Record<string, string | number | null | undefined>;

/**
 * Report filters live in the URL so a statement can be bookmarked, shared with an auditor and
 * restored by the back button. Filter changes replace the current history entry (Back leaves
 * the report rather than replaying every tweak); drill-downs are real links and push.
 */
export function useQueryState() {
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const set = useCallback((patch: Patch) => {
    const next = new URLSearchParams(params.toString());
    for (const [key, value] of Object.entries(patch)) {
      if (value === null || value === undefined || value === "") next.delete(key);
      else next.set(key, String(value));
    }
    router.replace(next.size ? `${pathname}?${next}` : pathname, { scroll: false });
  }, [params, pathname, router]);
  return { params, set };
}

export interface PeriodState {
  preset: PeriodPreset;
  period: Period;
  /** Set when the custom range is unusable; the statement must not be requested. */
  error: string | null;
  setPreset: (preset: PeriodPreset) => void;
  setRange: (patch: Partial<Period>) => void;
}

/** `?period=<preset>` or `?period=custom&from=…&to=…`. Presets are resolved on every visit, so a saved "FY to date" link stays current. */
export function usePeriodParam(): PeriodState {
  const { params, set } = useQueryState();
  const raw = params.get("period");
  const from = params.get("from");
  const to = params.get("to");
  const preset: PeriodPreset = isPeriodPreset(raw) ? raw : from || to ? "custom" : DEFAULT_PERIOD;
  const fallback = resolvePreset(DEFAULT_PERIOD);
  const period = preset === "custom"
    ? { from: isIsoDate(from) ? from : fallback.from, to: isIsoDate(to) ? to : fallback.to }
    : resolvePreset(preset);
  return {
    preset,
    period,
    error: period.from > period.to ? "The start date is after the end date." : null,
    // Any change of period restarts pagination.
    setPreset: (next) => set(next === "custom"
      ? { period: "custom", from: period.from, to: period.to, offset: null }
      : { period: next, from: null, to: null, offset: null }),
    setRange: (patch) => set({ period: "custom", from: patch.from ?? period.from, to: patch.to ?? period.to, offset: null }),
  };
}

export interface AsOfState {
  asOf: string;
  setAsOf: (asOf: string) => void;
}

/** `?as_of=YYYY-MM-DD`; today (IST) when absent. */
export function useAsOfParam(): AsOfState {
  const { params, set } = useQueryState();
  const raw = params.get("as_of");
  const today = todayIST();
  return {
    asOf: isIsoDate(raw) ? raw : today,
    setAsOf: (next) => set({ as_of: next === today ? null : next }),
  };
}

export interface EntityState {
  entityId: string;
  /** The chosen entity, when the list is available. */
  entity: Entity | null;
  /** Empty unless the workspace has more than one entity the reader may see. */
  options: Entity[];
  setEntity: (id: string) => void;
}

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/**
 * `?entity=<id>` — consolidated (all entities) when absent. The entity list needs `org.read`
 * and may not be available to every role; when it cannot be loaded the filter simply is not
 * offered and reports stay consolidated.
 */
export function useEntityParam(): EntityState {
  const { params, set } = useQueryState();
  const { data } = useQuery({
    queryKey: ["reports", "entities"],
    queryFn: () => api.get<{ items: Entity[] }>("/org/entities"),
    staleTime: 5 * 60_000,
    retry: false,
  });
  const all = data?.items ?? [];
  const options = all.length > 1 ? all : [];
  const raw = params.get("entity") ?? "";
  const entityId = UUID.test(raw) ? raw : "";
  return {
    entityId,
    entity: all.find((e) => e.id === entityId) ?? null,
    options,
    setEntity: (id) => set({ entity: id || null, offset: null }),
  };
}

/** Deep link to one account's general ledger for a period. */
export function ledgerHref(accountId: string, period: Period, entityId?: string): string {
  const query = new URLSearchParams({ account: accountId, period: "custom", from: period.from, to: period.to });
  if (entityId) query.set("entity", entityId);
  return `/reports/general-ledger?${query}`;
}

/** Point-in-time statements drill into the financial year that contains their date. */
export const yearToDate = (asOf: string): Period => ({ from: fyStart(asOf), to: asOf });
