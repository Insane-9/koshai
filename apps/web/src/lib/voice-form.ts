/** Reading the boxes of any form on screen, and putting spoken values in them, as if the person had typed. */

import { api } from "./api";
import { rupeesInput } from "./format";

export type BoxKind = "text" | "money" | "date" | "month" | "int" | "percent" | "choice" | "bool" | "email" | "phone";
type Control = HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement;
export interface Box { name: string; label: string; kind: BoxKind; required: boolean; options: string[]; control: Control; line: number; empty: boolean; named: boolean }
export type FillValue = string | number | boolean;

const SECRET = /password|secret|token|\botp\b|passcode|recovery|api key|cvv|\bpin\b/i;
const FILTER = /^(?:search|filter|sort)\b|\bfilter\b/i;
const LINE = /[\s,]*\bline (\d+)\b[\s,]*/i;

/** "Line 2 GST rate" is the box "GST rate" of line 2. */
export function splitLine(label: string): { label: string; line: number } {
  const found = LINE.exec(label);
  if (!found) return { label: label.trim(), line: 0 };
  const rest = label.replace(LINE, " ").trim();
  return { label: rest.charAt(0).toUpperCase() + rest.slice(1), line: Number(found[1]) };
}

export function boxKind(c: { tag: string; type: string; inputMode: string; money: boolean; label: string }): BoxKind | null {
  if (c.tag === "SELECT") return "choice";
  if (c.tag === "TEXTAREA") return "text";
  if (c.type === "date" || c.type === "month" || c.type === "email") return c.type;
  if (c.type === "checkbox") return "bool";
  if (c.type === "tel" || /\bphone|mobile\b/i.test(c.label)) return "phone";
  if (c.type !== "text" && c.type !== "number" && c.type !== "") return null;
  if (c.money) return "money";
  if (/\bemail\b/i.test(c.label)) return "email";
  if (c.inputMode === "decimal") return /%|\bgst\b|percent/i.test(c.label) ? "percent" : /quantity|days|hours|months/i.test(c.label) ? "int" : "money";
  if (c.type === "number") return "int";
  if (c.inputMode === "numeric") return /digits|day|month|year|count|people|number of|terms|quantity|hours|limit/i.test(c.label) ? "int" : "text";
  return "text";
}

function labelOf(c: Control): { label: string; optional: boolean; named: boolean } {
  const el = c.labels?.[0];
  if (el) {
    const parts = [...el.childNodes].filter((n) => !(n instanceof HTMLElement && (n.contains(c) || n === c)));
    const first = (parts[0]?.textContent ?? el.textContent ?? "").trim();
    return { label: first || (el.textContent ?? "").trim(), optional: /optional/i.test(parts.slice(1).map((n) => n.textContent).join(" ")), named: true };
  }
  return { label: (c.getAttribute("aria-label") ?? c.getAttribute("placeholder") ?? "").trim(), optional: false, named: false };
}

/** "Sales revenue (default)", "From the customer": leaving it as it is is fine. */
const hasDefault = (c: Control) => c instanceof HTMLSelectElement && !/^(?:choose|select|pick|which)\b/i.test(c.selectedOptions[0]?.text.trim() ?? "choose");

/** Every box a person could fill here by voice. Empty when the form asks for a password or a code: those are never spoken. */
export function scan(root: HTMLElement): Box[] {
  const boxes: Box[] = [];
  for (const control of root.querySelectorAll<Control>("input, textarea, select")) {
    if (control instanceof HTMLInputElement && (control.type === "password" || control.autocomplete === "one-time-code")) return [];
    if (control.disabled || (control as HTMLInputElement).readOnly || control.closest("[data-no-voice]") || control.type === "hidden" || control.type === "file" || control.type === "search") continue;
    const { label: raw, optional, named } = labelOf(control);
    if (!raw || SECRET.test(raw) || FILTER.test(raw)) continue;
    const { label, line } = splitLine(raw);
    const kind = boxKind({ tag: control.tagName, type: control instanceof HTMLInputElement ? control.type : "", inputMode: control.inputMode, money: "money" in control.dataset, label });
    if (!kind || !label) continue;
    const options = control instanceof HTMLSelectElement ? [...control.options].filter((o) => o.value !== "" && !o.disabled).map((o) => o.text.trim().slice(0, 160)) : [];
    if (kind === "choice" && options.length === 0) continue;
    const empty = kind === "bool" ? !(control as HTMLInputElement).checked : control.value.trim() === "";
    boxes.push({ name: `b${boxes.length}`, label: label.slice(0, 120), kind, required: empty && kind !== "bool" && !optional && !hasDefault(control) && !/^(?:debit|credit)$/i.test(label) && (named || kind === "money" || kind === "choice" || /description/i.test(label)), options: options.slice(0, 400), control, line, empty, named });
  }
  return boxes.slice(0, 60);
}

/** Boxes on numbered lines: only the first line still to be filled takes the words, so each sentence fills one line. */
export function openBoxes(boxes: Box[]): Box[] {
  const lines = [...new Set(boxes.filter((b) => b.line > 0).map((b) => b.line))].sort((a, b) => a - b);
  const next = lines.find((n) => boxes.some((b) => b.line === n && b.empty && (b.kind === "text" || b.kind === "money"))) ?? lines.at(-1);
  return boxes.filter((b) => b.line === 0 || b.line === next);
}

/** What to type into the box for a value the server read: rupees for paise, the option's value for a choice. */
export function typed(box: Pick<Box, "kind">, value: FillValue): string {
  if (box.kind === "money") return rupeesInput(Number(value));
  if (box.kind === "percent") return String(Number(value) / 100);
  if (box.kind === "month") return String(value).slice(0, 7);
  return String(value);
}

/** Change the box the way typing does, so the form's own checks and totals run. */
export function put(box: Box, value: FillValue): boolean {
  const { control } = box;
  if (!control.isConnected) return false;
  if (box.kind === "bool") {
    if ((control as HTMLInputElement).checked !== Boolean(value)) control.click();
    return true;
  }
  const next = control instanceof HTMLSelectElement ? [...control.options].find((o) => o.text.trim().slice(0, 160) === value)?.value : typed(box, value);
  if (next === undefined) return false;
  const proto = control instanceof HTMLSelectElement ? HTMLSelectElement : control instanceof HTMLTextAreaElement ? HTMLTextAreaElement : HTMLInputElement;
  const limit = control instanceof HTMLSelectElement ? -1 : control.maxLength;
  Object.getOwnPropertyDescriptor(proto.prototype, "value")?.set?.call(control, limit > 0 ? next.slice(0, limit) : next);
  control.dispatchEvent(new Event(control instanceof HTMLSelectElement ? "change" : "input", { bubbles: true }));
  return true;
}

export const fillForm = (text: string, form: string, boxes: Box[], rulesOnly = false) => api.post<{ values: Record<string, FillValue>; unplaced: number[]; said: string; by: string }>("/assistant/fill", {
  text, form: form.slice(0, 120), rules_only: rulesOnly, fields: boxes.map(({ name, label, kind, required, options }) => ({ name, label, kind, required, options })),
});

/** An example made from this form's own labels: "customer, date, rate". */
export function hintFor(boxes: Pick<Box, "label" | "required">[]): string {
  const wanted = [...boxes].sort((a, b) => Number(b.required) - Number(a.required)).slice(0, 3).map((b) => b.label.replace(/\s*\(.*\)|\?$/g, ""));
  return wanted.map((w) => (/^[A-Z]{2}/.test(w) ? w : w.charAt(0).toLowerCase() + w.slice(1))).join(", ");
}
