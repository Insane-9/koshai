"use client";
/** Reminders: only ever the signed-in person's own. They can never change the books. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { fmtDateShort, fmtTime, relativeTime, todayIST } from "@/lib/format";
import { useSession } from "@/lib/session";

export interface Reminder {
  id: string;
  /** detail = one missing thing about an entry; entry = an entry left half done. */
  kind: "general" | "detail" | "entry";
  field: "brand" | "serial" | "warranty" | "invoice" | null;
  draft_id: string | null;
  title: string;
  due_at: string;
  status: "pending" | "due" | "done" | "cancelled";
  snoozes: number;
  closed_at: string | null;
}
export interface ReminderList { items: Reminder[]; closed: Reminder[]; due: number }

export const SNOOZES = [
  { label: "10 minutes", when: "10 minutes" },
  { label: "1 hour", when: "1 hour" },
  { label: "Tomorrow, 10 am", when: "tomorrow at 10 am" },
];

const EVERY_MS = 60_000;
const SERVER_LAG_MS = 2_500; // the worker looks for due jobs every two seconds

/** When to look again: right after the next one falls due, and at least once a minute. */
export function nextCheck(items: Pick<Reminder, "status" | "due_at">[], now: number): number {
  const waits = items.filter((r) => r.status === "pending").map((r) => new Date(r.due_at).getTime() - now + SERVER_LAG_MS);
  return Math.max(3_000, Math.min(EVERY_MS, ...waits));
}

export function useReminders() {
  const { can } = useSession();
  return useQuery({
    queryKey: ["reminders"],
    queryFn: () => api.get<ReminderList>("/reminders"),
    enabled: can("capture.create") || can("copilot.ask"),
    refetchInterval: (query) => nextCheck(query.state.data?.items ?? [], Date.now()),
    retry: false,
  });
}

function useReminderCall<T>(call: (input: T) => Promise<unknown>) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: call,
    onSettled: () => { for (const key of [["reminders"], ["notifications"]]) void queryClient.invalidateQueries({ queryKey: key }); },
  });
}

export const useAddReminder = () => useReminderCall((body: { title: string; when: string }) => api.post<Reminder>("/reminders", body));
export const useSnooze = () => useReminderCall(({ id, when }: { id: string; when: string }) => api.post<Reminder>(`/reminders/${id}/snooze`, { when }));
export const useCloseReminder = () => useReminderCall(({ id, how }: { id: string; how: "done" | "cancel" }) => api.post<Reminder>(`/reminders/${id}/${how}`));

/** "Today, 5:30 pm" / "Tomorrow, 10:00 am" / "27 Dec, 9:15 am", in India time like the rest of the app. */
export function dueText(iso: string): string {
  const day = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata" }).format(new Date(iso));
  const name = day === todayIST() ? "Today" : day === todayIST(1) ? "Tomorrow" : day === todayIST(-1) ? "Yesterday" : fmtDateShort(iso);
  return `${name}, ${fmtTime(iso)}`;
}
export const dueIn = (iso: string) => relativeTime(iso);

/** What the main button does for this reminder. Null = there is nothing to answer, only to finish. */
export function actionLabel(r: Reminder): string | null {
  if (r.kind === "entry") return "Finish the entry";
  if (r.field === "invoice") return "Upload the invoice";
  return r.field ? "Answer now" : null;
}
