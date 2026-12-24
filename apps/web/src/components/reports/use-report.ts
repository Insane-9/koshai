"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";

type Query = Record<string, string | number | boolean | null | undefined>;

/**
 * One statement from `/reports/<path>`. The previous figures stay on screen (dimmed by the
 * caller via `isPlaceholderData`) while a new period loads, and a statement is re-read from
 * the ledger every time it is opened — a report must never show a cached yesterday.
 */
export function useReport<T>(path: string, query: Query, enabled = true) {
  return useQuery({
    queryKey: ["reports", path, query],
    queryFn: () => api.get<T>(`/reports/${path}`, query),
    enabled,
    placeholderData: keepPreviousData,
    staleTime: 0,
  });
}
