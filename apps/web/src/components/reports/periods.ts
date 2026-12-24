/**
 * Reporting periods. Everything here works on ISO calendar dates (YYYY-MM-DD) in IST with
 * April–March financial years. Dates are handled as year/month/day integers — never as local
 * `Date` objects — so a report asked for "31 Mar" can never drift a day across time zones.
 */
import { fmtDate, fyStart, monthStart, todayIST } from "@/lib/format";

const ISO = /^(\d{4})-(\d{2})-(\d{2})$/;

function parts(iso: string): [number, number, number] {
  const m = ISO.exec(iso);
  return m ? [Number(m[1]), Number(m[2]), Number(m[3])] : [1970, 1, 1];
}

function toIso(year: number, month: number, day: number): string {
  // Date.UTC normalises overflow (month 13, day 0, day 32 …), which is exactly what we want.
  return new Date(Date.UTC(year, month - 1, day)).toISOString().slice(0, 10);
}

/** A real calendar date in YYYY-MM-DD form (rejects 2026-02-31 and free text). */
export function isIsoDate(value: string | null | undefined): value is string {
  if (!value || !ISO.test(value)) return false;
  const [y, m, d] = parts(value);
  return y >= 1900 && y <= 2200 && toIso(y, m, d) === value;
}

export function addDays(iso: string, days: number): string {
  const [y, m, d] = parts(iso);
  return toIso(y, m, d + days);
}

/** Same day-of-month `months` away, clamped to the end of shorter months (31 Mar − 1 month = 28/29 Feb). */
export function addMonths(iso: string, months: number): string {
  const [y, m, d] = parts(iso);
  const lastDay = Number(toIso(y, m + months + 1, 0).slice(8));
  return toIso(y, m + months, Math.min(d, lastDay));
}

export function monthEnd(iso: string): string {
  const [y, m] = parts(iso);
  return toIso(y, m + 1, 0);
}

/** First day of the financial quarter (Apr–Jun, Jul–Sep, Oct–Dec, Jan–Mar) containing `iso`. */
export function quarterStart(iso: string): string {
  const [y, m] = parts(iso);
  return toIso(y, m - ((m - 1) % 3), 1);
}

/** Inclusive number of days from `from` to `to`. */
export function daysBetween(from: string, to: string): number {
  const [fy, fm, fd] = parts(from);
  const [ty, tm, td] = parts(to);
  return Math.round((Date.UTC(ty, tm - 1, td) - Date.UTC(fy, fm - 1, fd)) / 86_400_000) + 1;
}

export interface Period {
  from: string;
  to: string;
}

export const PERIOD_PRESETS = [
  { key: "this_month", label: "This month" },
  { key: "last_month", label: "Last month" },
  { key: "this_quarter", label: "This quarter" },
  { key: "fy_to_date", label: "FY to date" },
  { key: "last_fy", label: "Last FY" },
  { key: "custom", label: "Custom" },
] as const;
export type PeriodPreset = (typeof PERIOD_PRESETS)[number]["key"];
export const DEFAULT_PERIOD = "fy_to_date" satisfies PeriodPreset;

export function isPeriodPreset(value: string | null | undefined): value is PeriodPreset {
  return PERIOD_PRESETS.some((p) => p.key === value);
}

/** The dates a preset stands for today. "To date" presets end today, not at the period's end. */
export function resolvePreset(preset: Exclude<PeriodPreset, "custom">, today: string = todayIST()): Period {
  switch (preset) {
    case "this_month":
      return { from: monthStart(today), to: today };
    case "last_month": {
      const from = addMonths(monthStart(today), -1);
      return { from, to: monthEnd(from) };
    }
    case "this_quarter":
      return { from: quarterStart(today), to: today };
    case "fy_to_date":
      return { from: fyStart(today), to: today };
    case "last_fy": {
      const thisFy = fyStart(today);
      return { from: addMonths(thisFy, -12), to: addDays(thisFy, -1) };
    }
  }
}

export const AS_OF_PRESETS = [
  { key: "today", label: "Today" },
  { key: "last_month_end", label: "End of last month" },
  { key: "last_quarter_end", label: "End of last quarter" },
  { key: "last_fy_end", label: "End of last FY" },
  { key: "custom", label: "Custom date" },
] as const;
export type AsOfPreset = (typeof AS_OF_PRESETS)[number]["key"];

export function resolveAsOf(preset: Exclude<AsOfPreset, "custom">, today: string = todayIST()): string {
  switch (preset) {
    case "today":
      return today;
    case "last_month_end":
      return addDays(monthStart(today), -1);
    case "last_quarter_end":
      return addDays(quarterStart(today), -1);
    case "last_fy_end":
      return addDays(fyStart(today), -1);
  }
}

/** Which quick pick, if any, a point-in-time date corresponds to. */
export function matchAsOf(asOf: string, today: string = todayIST()): AsOfPreset {
  for (const { key } of AS_OF_PRESETS) {
    if (key !== "custom" && resolveAsOf(key, today) === asOf) return key;
  }
  return "custom";
}

const wholeMonths = (period: Period): number | null => {
  if (period.from !== monthStart(period.from) || period.to !== monthEnd(period.to)) return null;
  const [fy, fm] = parts(period.from);
  const [ty, tm] = parts(period.to);
  return (ty - fy) * 12 + (tm - fm) + 1;
};

/**
 * The period of equal length immediately before `period`. Whole calendar months compare with
 * the preceding whole months (December with November, a full FY with the FY before); anything
 * else compares with the same number of days ending the day before `period` starts.
 */
export function previousPeriod(period: Period): Period {
  const months = wholeMonths(period);
  if (months !== null) {
    const from = addMonths(period.from, -months);
    return { from, to: addDays(period.from, -1) };
  }
  const to = addDays(period.from, -1);
  return { from: addDays(to, -(daysBetween(period.from, period.to) - 1)), to };
}

/** The same dates one year earlier (29 Feb falls back to 28 Feb). */
export function samePeriodLastYear(period: Period): Period {
  const from = addMonths(period.from, -12);
  // Keep month-end periods on the month end: Feb 2025 (28 days) ↔ Feb 2024 (29 days).
  const to = period.to === monthEnd(period.to) ? monthEnd(addMonths(period.to, -12)) : addMonths(period.to, -12);
  return { from, to };
}

export const fmtPeriod = (period: Period): string => `${fmtDate(period.from)} – ${fmtDate(period.to)}`;
