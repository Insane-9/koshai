"use client";

import { AlarmClock, Check, X } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";
import { useKosh } from "@/components/kosh/kosh-context";
import { Button } from "@/components/ui/button";
import { errorMessage } from "@/lib/api";
import { actionLabel, dueIn, useCloseReminder, useReminders } from "@/lib/reminders";
import { Snooze } from "./snooze";

const KEY = "koshai.reminders.hidden";
const readHidden = (): string[] => {
  try { return JSON.parse(window.sessionStorage.getItem(KEY) ?? "[]") as string[]; } catch { return []; }
};

/** The card that appears wherever you are in the app when a reminder comes due. */
export function ReminderAlert() {
  const kosh = useKosh();
  const { data } = useReminders();
  const close = useCloseReminder();
  const [hidden, setHidden] = useState<string[]>(() => (typeof window === "undefined" ? [] : readHidden()));
  const waiting = (data?.items ?? []).filter((r) => r.status === "due" && !hidden.includes(`${r.id}@${r.due_at}`));
  const now = waiting[0];
  if (!now || kosh.isOpen) return null;

  const hide = () => {
    const next = [...hidden, `${now.id}@${now.due_at}`].slice(-100); // a snooze changes due_at, so it shows again
    setHidden(next);
    try { window.sessionStorage.setItem(KEY, JSON.stringify(next)); } catch { /* it only comes back after a reload */ }
  };
  const action = actionLabel(now);
  return (
    <section key={`${now.id}@${now.due_at}`} role="alert" aria-label="Reminder"
      className="fixed inset-x-3 top-[68px] z-40 animate-rise rounded-[16px] border border-accent-line bg-surface p-4 shadow-lg sm:left-auto sm:right-4 sm:w-[372px]">
      <div className="flex items-start gap-3">
        <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-accent-soft text-accent"><AlarmClock className="h-[18px] w-[18px]" aria-hidden="true" /></span>
        <div className="min-w-0 flex-1">
          <p className="text-[12px] text-ink-3">Reminder · {dueIn(now.due_at)}</p>
          <p className="mt-0.5 break-words text-[14.5px] font-medium leading-snug text-ink">{now.title}</p>
        </div>
        <button type="button" onClick={hide} aria-label="Hide this reminder for now" title="Hide for now. It stays in Reminders." className="-mr-1 -mt-1 rounded-[8px] p-1.5 text-ink-3 hover:bg-surface-2 hover:text-ink"><X className="h-4 w-4" /></button>
      </div>
      <div className="mt-3 flex flex-wrap items-center gap-2 pl-12">
        {action
          ? <Button size="sm" variant="accent" onClick={() => { hide(); kosh.answerReminder(now.id); }}>{action}</Button>
          : <Button size="sm" variant="accent" icon={<Check className="h-3.5 w-3.5" />} loading={close.isPending} onClick={() => close.mutate({ id: now.id, how: "done" }, { onError: (e) => toast.error(errorMessage(e)) })}>Done</Button>}
        <Snooze reminder={now} />
        {waiting.length > 1 && <Link href="/reminders" className="ml-auto text-[12.5px] font-medium text-accent hover:underline">{waiting.length - 1} more</Link>}
      </div>
    </section>
  );
}
