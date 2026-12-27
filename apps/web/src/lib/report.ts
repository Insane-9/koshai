/** "Report" on anything the app shows. Whoever wants to report calls `openReport`; the dialog (components/report) listens. */

import { toast } from "sonner";
import { api, getCsrfToken, lastFailure } from "@/lib/api";

/** The same words as SWITCHED_OFF in the API. */
export const SWITCHED_OFF = "Sarvam calls have been switched off in the admin settings. Please contact the admin.";

export interface Report {
  source: "error" | "mira" | "page" | "other";
  /** The message that was on the screen. */
  shown: string;
  /** What the person had said to Mira just before. */
  said?: string;
  code?: string;
  /** The conversation it belongs to, when the person may send all of it. */
  chat?: string;
}

/** The end of a conversation, as much as a report can hold. */
export const chatText = (messages: { role: string; text: string }[]): string =>
  messages.map((m) => `${m.role === "user" ? "Me" : "Mira"}: ${m.text}`).join("\n").slice(-2000);

let listener: ((report: Report) => void) | null = null;
export function onReport(next: ((report: Report) => void) | null): void { listener = next; }
export function openReport(report: Report): void { listener?.(report); }

export function sendReport(report: Report, note: string): Promise<{ id: number }> {
  const failure = lastFailure(report.shown);
  return api.post("/support/reports", {
    source: report.source, shown: report.shown.slice(0, 2000), said: report.said?.slice(0, 1000), note: note.trim().slice(0, 1000) || undefined,
    page: window.location.pathname.slice(0, 200), // never the part after "?", which can hold a private link's secret
    code: (report.code ?? failure?.code)?.slice(0, 80), request_id: failure?.requestId?.slice(0, 64),
  }, { quiet401: true, anonymous: !getCsrfToken() }); // the app may have broken before it knew who is signed in; the report must still arrive
}

let ready = false;
/** Every short message at the top of the screen gets a small Report button, without each caller having to ask for it. */
export function reportableToasts(): void {
  if (ready) return;
  ready = true;
  for (const kind of ["success", "info", "message", "warning", "error"] as const) {
    const show = toast[kind];
    toast[kind] = ((message, data) => {
      const words = [message, data?.description].filter((x): x is string => typeof x === "string").join("\n");
      const report = { label: "Report", onClick: () => openReport({ source: kind === "error" ? "error" : "page", shown: words || "A short message" }) };
      return show(message, { cancel: report, ...data });
    }) as typeof show;
  }
}
