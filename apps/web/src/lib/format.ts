/**
 * Formatting for Indian finance. Amounts arrive from the API as integer paise and are never
 * converted to floating point for arithmetic — only split into rupees and paise for display.
 */

const RUPEE = "₹";

function groupIndian(digits: string): string {
  if (digits.length <= 3) return digits;
  const tail = digits.slice(-3);
  let head = digits.slice(0, -3);
  const groups: string[] = [];
  while (head.length > 2) {
    groups.unshift(head.slice(-2));
    head = head.slice(0, -2);
  }
  if (head) groups.unshift(head);
  return `${groups.join(",")},${tail}`;
}

export interface MoneyOptions {
  symbol?: boolean;
  paise?: boolean | "auto"; // auto: hide ".00"
  sign?: "auto" | "always" | "accounting"; // accounting: (1,234.00)
}

/** 12345678 -> "₹1,23,456.78" (lakh/crore grouping). Accepts number | string | bigint of paise. */
export function inr(minor: number | string | bigint | null | undefined, opts: MoneyOptions = {}): string {
  if (minor === null || minor === undefined || minor === "") return "—";
  const { symbol = true, paise = true, sign = "auto" } = opts;
  let value: bigint;
  try {
    value = typeof minor === "bigint" ? minor : BigInt(typeof minor === "number" ? Math.trunc(minor) : minor);
  } catch {
    return "—";
  }
  const negative = value < 0n;
  const abs = negative ? -value : value;
  const rupees = groupIndian((abs / 100n).toString());
  const p = (abs % 100n).toString().padStart(2, "0");
  const showPaise = paise === "auto" ? p !== "00" : paise;
  const body = `${symbol ? RUPEE : ""}${rupees}${showPaise ? `.${p}` : ""}`;
  if (sign === "accounting") return negative ? `(${body})` : body;
  if (negative) return `−${body}`;
  return sign === "always" && value > 0n ? `+${body}` : body;
}

/** Compact Indian units for dashboards: ₹12.5 L, ₹1.24 Cr, ₹8,400. Display only. */
export function inrCompact(minor: number | string | bigint | null | undefined): string {
  if (minor === null || minor === undefined || minor === "") return "—";
  const value = Number(minor) / 100;
  const abs = Math.abs(value);
  const sign = value < 0 ? "−" : "";
  const fmt = (n: number, unit: string) => {
    const digits = n >= 100 ? 0 : n >= 10 ? 1 : 2;
    return `${sign}${RUPEE}${n.toFixed(digits).replace(/\.0+$|(\.\d*[1-9])0+$/, "$1")} ${unit}`;
  };
  if (abs >= 1e7) return fmt(abs / 1e7, "Cr");
  if (abs >= 1e5) return fmt(abs / 1e5, "L");
  if (abs >= 1e3) return fmt(abs / 1e3, "K");
  return `${sign}${RUPEE}${groupIndian(Math.round(abs).toString())}`;
}

/** "1,23,456.78" | "123456.78" | "1.5" -> paise as number, or null when not a valid amount. */
export function parseRupees(input: string): number | null {
  const cleaned = input.replace(/[₹,\s]/g, "").replace(/^Rs\.?/i, "");
  if (!/^\d+(\.\d{0,2})?$/.test(cleaned)) return null;
  const [whole = "0", frac = ""] = cleaned.split(".");
  const minor = BigInt(whole) * 100n + BigInt(frac.padEnd(2, "0"));
  return minor <= BigInt(Number.MAX_SAFE_INTEGER) ? Number(minor) : null;
}

/** Paise -> "1234.50" for editable inputs. */
export function rupeesInput(minor: number | null | undefined): string {
  if (minor === null || minor === undefined) return "";
  const abs = Math.abs(minor);
  return `${minor < 0 ? "-" : ""}${Math.floor(abs / 100)}.${String(abs % 100).padStart(2, "0")}`;
}

export function pct(value: number | null | undefined, digits = 1): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  return `${value.toFixed(digits)}%`;
}

export function bps(value: number | null | undefined): string {
  if (value === null || value === undefined) return "—";
  return `${(value / 100).toFixed(value % 100 === 0 ? 0 : 2)}%`;
}

const DATE = new Intl.DateTimeFormat("en-IN", { day: "2-digit", month: "short", year: "numeric", timeZone: "Asia/Kolkata" });
const DATE_SHORT = new Intl.DateTimeFormat("en-IN", { day: "2-digit", month: "short", timeZone: "Asia/Kolkata" });
const DATETIME = new Intl.DateTimeFormat("en-IN", {
  day: "2-digit", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit", hour12: true, timeZone: "Asia/Kolkata",
});
const TIME = new Intl.DateTimeFormat("en-IN", { hour: "2-digit", minute: "2-digit", hour12: true, timeZone: "Asia/Kolkata" });
const MONTH = new Intl.DateTimeFormat("en-IN", { month: "short", year: "2-digit", timeZone: "Asia/Kolkata" });

function toDate(value: string | Date): Date {
  if (value instanceof Date) return value;
  // A bare ISO date is a calendar day in IST, not midnight UTC.
  return /^\d{4}-\d{2}-\d{2}$/.test(value) ? new Date(`${value}T00:00:00+05:30`) : new Date(value);
}

/** A date never breaks across lines: the spaces inside it are non-breaking. */
const joined = (text: string) => text.replace(/ /g, "\u00a0");
export const fmtDate = (v: string | Date | null | undefined) => (v ? joined(DATE.format(toDate(v))) : "—");
export const fmtDateShort = (v: string | Date | null | undefined) => (v ? DATE_SHORT.format(toDate(v)) : "—");
export const fmtDateTime = (v: string | Date | null | undefined) => (v ? DATETIME.format(toDate(v)) : "—");
export const fmtTime = (v: string | Date | null | undefined) => (v ? TIME.format(toDate(v)) : "—");
export const fmtMonth = (v: string | Date | null | undefined) => (v ? MONTH.format(toDate(v)) : "—");

/** Today's calendar date in India as YYYY-MM-DD. */
export function todayIST(offsetDays = 0): string {
  const now = new Date(Date.now() + offsetDays * 86_400_000);
  const parts = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata", year: "numeric", month: "2-digit", day: "2-digit" }).format(now);
  return parts;
}

/** Start of the Indian financial year (1 April) containing `iso`. */
export function fyStart(iso: string = todayIST(), startMonth = 4): string {
  const [y = 0, m = 1] = iso.split("-").map(Number);
  const year = m < startMonth ? y - 1 : y;
  return `${year}-${String(startMonth).padStart(2, "0")}-01`;
}

export function fyLabel(iso: string = todayIST()): string {
  const start = Number(fyStart(iso).slice(0, 4));
  return `FY ${start}–${String((start + 1) % 100).padStart(2, "0")}`;
}

export function monthStart(iso: string = todayIST()): string {
  return `${iso.slice(0, 7)}-01`;
}

export function relativeTime(value: string | Date | null | undefined): string {
  if (!value) return "—";
  const then = toDate(value).getTime();
  const diff = Math.round((then - Date.now()) / 1000);
  const abs = Math.abs(diff);
  const rtf = new Intl.RelativeTimeFormat("en", { numeric: "auto" });
  if (abs < 60) return rtf.format(Math.round(diff), "second");
  if (abs < 3600) return rtf.format(Math.round(diff / 60), "minute");
  if (abs < 86_400) return rtf.format(Math.round(diff / 3600), "hour");
  if (abs < 86_400 * 30) return rtf.format(Math.round(diff / 86_400), "day");
  return fmtDate(value);
}

export function titleCase(value: string | null | undefined): string {
  if (!value) return "";
  return value.replace(/[_.-]+/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
}

export function initials(name: string | null | undefined): string {
  if (!name) return "?";
  const parts = name.trim().split(/\s+/);
  return ((parts[0]?.[0] ?? "") + (parts.length > 1 ? (parts[parts.length - 1]?.[0] ?? "") : "")).toUpperCase();
}

export function shortHash(hex: string | null | undefined, size = 6): string {
  if (!hex) return "—";
  return `${hex.slice(0, size)}…${hex.slice(-size)}`;
}
