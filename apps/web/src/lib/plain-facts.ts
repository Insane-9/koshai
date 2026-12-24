/** Turns whatever the server recorded into labels and words a business owner reads. No JSON, no internal ids. */

import { fmtDate, fmtDateTime, inr } from "./format";

export type FactKind = "money" | "number" | "date" | "text" | "none";

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const HASH = /^[0-9a-f]{40,}$/i;
const DATE = /^\d{4}-\d{2}-\d{2}$/;
const DATETIME = /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}/;

const LABELS: Record<string, string> = {
  entries: "Entries", requests: "Requests", examples: "Examples", seq: "No.", entry_date: "Dated", posted_on: "Posted on", posted_at: "Posted at", posted_local: "Posted at",
  created_by_name: "By", submitted_by_name: "By", full_name: "Person", narration: "What", title: "What", total_minor: "Amount", amount_minor: "Amount", lag_days: "Days late", max_lag_days: "Latest by (days)",
  threshold_days: "Allowed delay (days)", weekend: "On a weekend", work_hours: "Working hours", within_days: "Within (days)", match: "Matched by", grouped_by: "Grouped by",
  band_subject_type: "Kind of request", share_pct: "Share", rate_pct: "Rate", round_minor: "Value of round amounts", round_unit_minor: "Counted as round", round_entries: "Round amounts",
  chain: "Records checked", first_bad_seq: "First record that does not match", as_of: "As of", account_code: "Account number", account_name: "Account", balance_minor: "Balance", current_minor: "This month",
  dormant_days: "Days without use", self_approved_count: "Approved own requests", debit_minor: "Debit", credit_minor: "Credit", statement: "Report", difference_minor: "Difference", ok: "Passed",
  invoice_number: "Bill number", vendor_name: "Vendor", customer_name: "Customer", ip: "Internet address", user_agent: "Browser", to: "To", body: "Message", subject: "Subject", entry_id: "Entry",
};
/** Columns of a list in the order people read them; the rest follow. */
const ORDER = ["seq", "entry_date", "date", "posted_local", "created_at", "narration", "title", "name", "account", "account_code", "account_name", "vendor_name", "invoice_number", "created_by_name", "submitted_by_name", "status", "lag_days", "debit_minor", "credit_minor", "amount_minor", "total_minor"];

export function factLabel(key: string): string {
  if (LABELS[key]) return LABELS[key];
  const words = key.replace(/_(minor|pct|id|at)$/, "").replace(/[_.-]+/g, " ").trim();
  return words ? words.charAt(0).toUpperCase() + words.slice(1) : key;
}

const isRecord = (v: unknown): v is Record<string, unknown> => typeof v === "object" && v !== null && !Array.isArray(v);
/** Internal ids and seals mean nothing to a reader. */
const isInternal = (v: unknown) => typeof v === "string" && (UUID.test(v) || HASH.test(v));
const isBlank = (v: unknown) => v === null || v === undefined || v === "" || (Array.isArray(v) && v.length === 0) || (isRecord(v) && Object.keys(v).length === 0);
const hidden = (v: unknown): boolean => isBlank(v) || isInternal(v) || (Array.isArray(v) && v.every(isInternal));

export function factText(key: string, value: unknown): { text: string; kind: FactKind } {
  if (isBlank(value)) return { text: "—", kind: "none" };
  if (typeof value === "boolean") return { text: value ? "Yes" : "No", kind: "text" };
  if (typeof value === "number") {
    if (key.endsWith("_minor")) return { text: inr(value), kind: "money" };
    if (/_pct$|percent/.test(key)) return { text: `${value}%`, kind: "number" };
    if (key.endsWith("_bps")) return { text: `${value / 100}%`, kind: "number" };
    return { text: /seq|year|code|number/.test(key) ? String(value) : value.toLocaleString("en-IN"), kind: "number" };
  }
  if (typeof value === "string") {
    if (DATE.test(value)) return { text: fmtDate(value), kind: "date" };
    if (DATETIME.test(value)) return { text: fmtDateTime(value), kind: "date" };
    if (/^[a-z]+(_[a-z]+)+$/.test(value) || /(^|_)(type|kind|status|mode|match|by|chain|statement)$/.test(key)) return { text: factLabel(value), kind: "text" };
    return { text: value, kind: "text" };
  }
  if (key === "work_hours" && Array.isArray(value) && value.length === 2) return { text: `${value[0]}:00 to ${value[1]}:00`, kind: "text" };
  if (Array.isArray(value)) return { text: value.filter((v) => !hidden(v)).map((v) => factText(key, v).text).join(", "), kind: "text" };
  // Nested deeper than a list row can show: "Name: x, City: y"
  return { text: Object.entries(value as Record<string, unknown>).filter(([, v]) => !hidden(v)).map(([k, v]) => `${factLabel(k)}: ${factText(k, v).text}`).join(", "), kind: "text" };
}

export interface FactRow { key: string; label: string; value: unknown; shape: "value" | "table" | "group" }

export function factRows(data: Record<string, unknown>): FactRow[] {
  return Object.entries(data).filter(([, v]) => !hidden(v)).map(([key, value]) => ({
    key, label: factLabel(key), value, shape: Array.isArray(value) && value.every(isRecord) ? "table" as const : isRecord(value) ? "group" as const : "value" as const,
  })).filter((r) => r.shape !== "group" || factRows(r.value as Record<string, unknown>).length > 0)
    .sort((a, b) => Number(a.shape !== "value") - Number(b.shape !== "value"));
}

export function factTable(rows: Record<string, unknown>[]): { columns: { key: string; label: string; right: boolean }[]; body: Record<string, unknown>[] } {
  const keys = [...new Set(rows.flatMap((r) => Object.keys(r)))].filter((k) => rows.some((r) => !hidden(r[k])) && !rows.some((r) => isInternal(r[k])));
  const place = (k: string) => { const at = ORDER.indexOf(k); return at < 0 ? ORDER.length - 6 : at; };
  keys.sort((a, b) => place(a) - place(b));
  return { columns: keys.map((key) => ({ key, label: factLabel(key), right: rows.some((r) => typeof r[key] === "number" && !/seq|code/.test(key)) })), body: rows };
}
