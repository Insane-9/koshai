"use client";

import { AlarmClock, Check, FileText, ListChecks, PenLine, X } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { useKosh } from "@/components/kosh/kosh-context";
import { Snooze } from "@/components/reminders/snooze";
import { Button } from "@/components/ui/button";
import { Badge, Card, EmptyState, Skeleton } from "@/components/ui/card";
import { Field, Input } from "@/components/ui/input";
import { Page, PageHeader, Section } from "@/components/ui/page";
import { DictateButton } from "@/components/voice/dictate-button";
import { errorMessage } from "@/lib/api";
import { fmtDateTime } from "@/lib/format";
import { actionLabel, dueIn, dueText, type Reminder, useAddReminder, useCloseReminder, useReminders } from "@/lib/reminders";

const TIMES = ["50 min", "5.5 hours", "tomorrow at 10 am", "Monday at 9 am"];

function AddReminder() {
  const add = useAddReminder();
  const [title, setTitle] = useState("");
  const [when, setWhen] = useState("");
  const submit = () => {
    if (!title.trim() || !when.trim() || add.isPending) return;
    add.mutate({ title: title.trim(), when: when.trim() }, {
      onSuccess: (r) => { setTitle(""); setWhen(""); toast.success(`I'll remind you: ${dueText((r as Reminder).due_at)}`); },
    });
  };
  return (
    <Card className="p-5">
      <form className="grid gap-4 md:grid-cols-[minmax(0,1.5fr)_minmax(0,1fr)_auto] md:items-start" onSubmit={(e) => { e.preventDefault(); submit(); }}>
        <Field label="Remind me to">
          {(p) => (
            <div className="relative">
              <Input {...p} value={title} maxLength={200} onChange={(e) => setTitle(e.target.value)} placeholder="Upload the Dell invoice" className="pr-11" />
              <DictateButton value={title} onChange={setTitle} maxLength={200} disabled={add.isPending} className="absolute right-1 top-1/2 h-7 w-7 -translate-y-1/2" />
            </div>
          )}
        </Field>
        <Field label="When" error={add.error ? errorMessage(add.error) : undefined}>
          {(p) => <Input {...p} value={when} maxLength={100} onChange={(e) => { setWhen(e.target.value); if (add.error) add.reset(); }} placeholder="In your own words" />}
        </Field>
        <Button type="submit" variant="primary" className="md:mt-[25px]" disabled={!title.trim() || !when.trim()} loading={add.isPending}>Set reminder</Button>
      </form>
      <div className="mt-3 flex flex-wrap items-center gap-1.5" role="group" aria-label="Suggested times">
        {TIMES.map((t) => <button key={t} type="button" onClick={() => { setWhen(t); add.reset(); }} className="rounded-full border border-line bg-surface-2/60 px-3 py-1 text-[12.5px] text-ink-2 hover:border-line-strong hover:text-ink">{t}</button>)}
      </div>
    </Card>
  );
}

function Row({ reminder: r }: { reminder: Reminder }) {
  const kosh = useKosh();
  const close = useCloseReminder();
  const action = actionLabel(r);
  const due = r.status === "due";
  const Icon = r.field === "invoice" ? FileText : r.kind === "entry" ? ListChecks : r.field ? PenLine : AlarmClock;
  const end = (how: "done" | "cancel") => close.mutate({ id: r.id, how }, { onError: (e) => toast.error(errorMessage(e)) });
  return (
    <li className="flex flex-wrap items-center gap-x-4 gap-y-3 px-5 py-4">
      <span className={due ? "flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-accent-soft text-accent" : "flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-surface-2 text-ink-3"}><Icon className="h-4 w-4" aria-hidden="true" /></span>
      <div className="min-w-[180px] flex-1 basis-0">
        <p className="break-words text-[14.5px] font-medium text-ink">{r.title}</p>
        <p className="mt-0.5 text-[12.5px] text-ink-3">{dueText(r.due_at)} · {dueIn(r.due_at)}{r.snoozes > 0 && ` · moved ${r.snoozes === 1 ? "once" : `${r.snoozes} times`}`}</p>
      </div>
      <div className="flex flex-wrap items-center gap-2 max-sm:w-full">
        {action ? <Button size="sm" variant={due ? "accent" : "secondary"} onClick={() => kosh.answerReminder(r.id)}>{action}</Button>
          : <Button size="sm" variant={due ? "accent" : "secondary"} icon={<Check className="h-3.5 w-3.5" />} disabled={close.isPending} aria-label={`Done: ${r.title}`} onClick={() => end("done")}>Done</Button>}
        <Snooze reminder={r} label={due ? "Snooze" : "Change time"} />
        <Button size="sm" variant="ghost" icon={<X className="h-3.5 w-3.5" />} disabled={close.isPending} aria-label={`Remove: ${r.title}`} title="Remove this reminder" onClick={() => end("cancel")} />
      </div>
    </li>
  );
}

function List({ items }: { items: Reminder[] }) {
  return <Card className="p-0"><ul className="divide-y divide-line">{items.map((r) => <Row key={r.id} reminder={r} />)}</ul></Card>;
}

export default function RemindersPage() {
  const { data, isPending, isEnabled, error } = useReminders();
  const due = (data?.items ?? []).filter((r) => r.status === "due");
  const next = (data?.items ?? []).filter((r) => r.status === "pending");
  return (
    <Page className="space-y-7">
      <PageHeader title="Reminders" description="Things to come back to. You can also tell Mira “remind me to upload the invoice after 5.5 hours”. Only you can see these." />
      {isEnabled && <AddReminder />}
      {error ? <EmptyState title="Reminders could not be loaded" description={errorMessage(error)} />
        : isPending && isEnabled ? <Skeleton className="h-40 w-full" />
        : due.length + next.length === 0 ? <Card><EmptyState icon={<AlarmClock className="h-5 w-5" />} title="Nothing to remember right now" description="Missing a serial number or an invoice while logging? Say “remind me later” and it waits here." /></Card>
        : (
          <>
            {due.length > 0 && <Section title={<span className="inline-flex items-center gap-2">Due now <Badge tone="accent">{due.length}</Badge></span>}><List items={due} /></Section>}
            {next.length > 0 && <Section title="Coming up"><List items={next} /></Section>}
          </>
        )}
      {(data?.closed.length ?? 0) > 0 && (
        <details>
          <summary className="cursor-pointer text-[13.5px] font-medium text-ink-2 hover:text-ink">Finished ({data?.closed.length})</summary>
          <ul className="mt-3 space-y-1.5">
            {data?.closed.map((r) => (
              <li key={r.id} className="flex flex-wrap items-baseline gap-x-3 text-[13px] text-ink-3">
                <span className="min-w-0 break-words text-ink-2">{r.title}</span><span>{r.status === "done" ? "Done" : "Removed"} {fmtDateTime(r.closed_at)}</span>
              </li>
            ))}
          </ul>
        </details>
      )}
    </Page>
  );
}
