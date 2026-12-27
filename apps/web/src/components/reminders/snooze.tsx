"use client";

import { Problem } from "@/components/report/problem";
import { AlarmClock } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/overlay";
import { errorMessage } from "@/lib/api";
import { dueText, SNOOZES, useSnooze, type Reminder } from "@/lib/reminders";

/** "Remind me later", in anyone's own words: presets, or "after 5.5 hours". */
export function Snooze({ reminder, label = "Snooze" }: { reminder: Reminder; label?: string }) {
  const [open, setOpen] = useState(false);
  const [when, setWhen] = useState("");
  const snooze = useSnooze();
  const go = (text: string) => {
    if (!text.trim() || snooze.isPending) return;
    snooze.mutate({ id: reminder.id, when: text.trim() }, {
      onSuccess: (r) => { setOpen(false); setWhen(""); toast.success(`I'll remind you: ${dueText((r as Reminder).due_at)}`); },
    });
  };
  return (
    <Popover open={open} onOpenChange={(next) => { setOpen(next); if (next) snooze.reset(); }}>
      <PopoverTrigger asChild><Button size="sm" icon={<AlarmClock className="h-3.5 w-3.5" />} aria-label={`${label}: ${reminder.title}`}>{label}</Button></PopoverTrigger>
      <PopoverContent className="w-[min(280px,calc(100vw-2rem))] p-3">
        <p className="mb-2 text-[12.5px] font-medium text-ink-2">Remind me again in</p>
        <div className="flex flex-wrap gap-1.5">
          {SNOOZES.map((s) => (
            <button key={s.when} type="button" disabled={snooze.isPending} onClick={() => go(s.when)} className="rounded-full border border-line bg-surface-2/60 px-3 py-1 text-[12.5px] text-ink-2 hover:border-line-strong hover:text-ink disabled:opacity-50">{s.label}</button>
          ))}
        </div>
        <form className="mt-2.5 flex gap-1.5" onSubmit={(e) => { e.preventDefault(); go(when); }}>
          <Input aria-label="When should I remind you?" value={when} maxLength={100} onChange={(e) => setWhen(e.target.value)} placeholder="50 min, or 5.5 hours" className="h-8" />
          <Button type="submit" size="sm" variant="primary" disabled={!when.trim()} loading={snooze.isPending}>Set</Button>
        </form>
        {snooze.error && <Problem className="mt-2 text-xs text-neg">{errorMessage(snooze.error)}</Problem>}
      </PopoverContent>
    </Popover>
  );
}
