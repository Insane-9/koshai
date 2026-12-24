"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import { Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { AccountSelect } from "@/components/account-select";
import { outcomeText, useLedgerSync } from "@/components/control/shared";
import { EntrySheet } from "@/components/ledger/entry-sheet";
import { FormError, useEntities } from "@/components/org/shared";
import { Button } from "@/components/ui/button";
import { Callout, Card, CardHeader } from "@/components/ui/card";
import { Field, Input, MoneyInput, Select } from "@/components/ui/input";
import { DataState, Money } from "@/components/ui/table";
import { VoiceForm } from "@/components/voice/voice-form";
import { api, errorMessage } from "@/lib/api";
import { fmtDate, todayIST } from "@/lib/format";
import { closeKeys, type AccountingRun, type OpeningStatus } from "./types";

interface Line { key: number; account: string; debit: number | null; credit: number | null }

let nextKey = 1;
const blankLine = (): Line => ({ key: nextKey++, account: "", debit: null, credit: null });

export function OpeningTab({ canPost }: { canPost: boolean }) {
  const entities = useEntities();
  const active = (entities.data?.items ?? []).filter((e) => e.status === "active");
  const [picked, setPicked] = useState<string | null>(null);
  const entityId = picked ?? active.find((e) => e.is_default)?.id ?? active[0]?.id ?? null;
  const [entry, setEntry] = useState<string | null>(null);
  const status = useQuery({
    queryKey: closeKeys.opening(entityId),
    queryFn: () => api.get<OpeningStatus>("/accounting/opening-balances", { entity_id: entityId ?? undefined }),
    enabled: !entities.isPending, // without entity access, the API falls back to the default entity
  });
  const s = status.data;
  return (
    <div className="space-y-5">
      {active.length > 1 && (
        <Field label="Entity" className="max-w-xs">{(p) => <Select {...p} value={entityId ?? ""} onChange={(e) => setPicked(e.target.value)}>{active.map((e) => <option key={e.id} value={e.id}>{e.name}</option>)}</Select>}</Field>
      )}
      <DataState loading={entities.isPending || status.isPending} error={status.error} onRetry={() => status.refetch()}
        empty={!s} emptyState={<Callout tone="info">Add an entity under Organisation before entering opening balances.</Callout>}>
        {s && (
          s.opening_entry ? (
            <Callout tone="pos" title={`Opening balances posted for ${s.entity_name}`}>
              Entry #{s.opening_entry.seq} dated {fmtDate(s.opening_entry.entry_date)} for <Money value={s.opening_entry.total_minor} />. To change them, reverse that entry first.
              <div className="mt-2"><Button size="sm" onClick={() => setEntry(s.opening_entry!.id)}>Open the entry</Button></div>
            </Callout>
          ) : s.pending_run_id ? (
            <Callout tone="warn" title="Awaiting approval">Opening balances for {s.entity_name} were submitted and a second person must approve them.</Callout>
          ) : canPost ? (
            <OpeningForm status={s} />
          ) : (
            <Callout tone="info">No opening balances yet for {s.entity_name}. Someone who can create journal entries can enter them.</Callout>
          )
        )}
      </DataState>
      <EntrySheet entryId={entry} onClose={() => setEntry(null)} onNavigate={setEntry} />
    </div>
  );
}

function OpeningForm({ status }: { status: OpeningStatus }) {
  const sync = useLedgerSync();
  const [lines, setLines] = useState<Line[]>(() => [blankLine(), blankLine()]);
  const [date, setDate] = useState(status.default_date ?? "");
  const [narration, setNarration] = useState("");
  const debit = lines.reduce((t, l) => t + (l.debit ?? 0), 0);
  const credit = lines.reduce((t, l) => t + (l.credit ?? 0), 0);
  const filled = lines.filter((l) => l.account && ((l.debit ?? 0) > 0) !== ((l.credit ?? 0) > 0));
  const incomplete = lines.some((l) => (l.debit || l.credit || l.account) && !filled.includes(l));
  const valid = filled.length >= 2 && !incomplete && debit === credit && debit > 0 && (!status.needs_explicit_date || Boolean(date));
  const submit = useMutation({
    mutationFn: () => api.post<AccountingRun>("/accounting/opening-balances", {
      entity_id: status.entity_id,
      entry_date: date || null,
      narration: narration.trim() || null,
      lines: filled.map((l) => ({ account: l.account, debit_minor: l.debit ?? 0, credit_minor: l.credit ?? 0 })),
    }),
    onSuccess: (r) => { sync(["close"]); toast.success(outcomeText(r.status, "Opening balances posted", ["pending"])); },
  });
  const update = (key: number, patch: Partial<Line>) => setLines((ls) => ls.map((l) => (l.key === key ? { ...l, ...patch } : l)));
  return (
    <Card>
      <CardHeader title={`Opening balances · ${status.entity_name}`} description="Balances carried in from your previous books, as at the day before you start here. Debits must equal credits." />
      <div className="border-t border-line p-5"><VoiceForm title="Opening balances"><div className="space-y-4">
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="As at" hint={status.needs_explicit_date ? "This entity already has postings, so a date is required" : "Defaults to the start of your first fiscal year"}>
            {(p) => <Input {...p} type="date" max={todayIST()} value={date} onChange={(e) => setDate(e.target.value)} />}
          </Field>
          <Field label="Narration" optional>{(p) => <Input {...p} maxLength={1000} value={narration} onChange={(e) => setNarration(e.target.value)} placeholder={`Opening balances · ${status.entity_name}`} />}</Field>
        </div>
        <div className="space-y-2" role="group" aria-label="Opening balance lines">
          <div className="hidden grid-cols-[minmax(0,1fr)_150px_150px_36px] gap-2 px-0.5 text-xs text-ink-3 sm:grid"><span>Account</span><span className="text-right">Debit</span><span className="text-right">Credit</span><span /></div>
          {lines.map((l, i) => (
            <div key={l.key} className="grid grid-cols-[minmax(0,1fr)_150px_150px_36px] items-center gap-2">
              <AccountSelect aria-label={`Account, line ${i + 1}`} value={l.account} onChange={(e) => update(l.key, { account: e.target.value })} />
              <MoneyInput aria-label={`Debit, line ${i + 1}`} value={l.debit} onValueChange={(v) => update(l.key, { debit: v, credit: v ? null : l.credit })} />
              <MoneyInput aria-label={`Credit, line ${i + 1}`} value={l.credit} onValueChange={(v) => update(l.key, { credit: v, debit: v ? null : l.debit })} />
              <Button size="icon" variant="ghost" aria-label={`Remove line ${i + 1}`} disabled={lines.length <= 2} onClick={() => setLines((ls) => ls.filter((x) => x.key !== l.key))}><Trash2 className="h-4 w-4" /></Button>
            </div>
          ))}
          <Button size="sm" variant="ghost" icon={<Plus className="h-4 w-4" />} onClick={() => setLines((ls) => [...ls, blankLine()])}>Add line</Button>
        </div>
        <div className="flex flex-wrap items-center justify-end gap-4 text-[13px]">
          <span className="text-ink-3">Debits <Money value={debit} /> · Credits <Money value={credit} /></span>
          {debit !== credit && <span className="text-neg">Out by <Money value={Math.abs(debit - credit)} /></span>}
          <Button variant="primary" disabled={!valid} loading={submit.isPending} onClick={() => submit.mutate()}>Post opening balances</Button>
        </div>
        <FormError message={submit.error ? errorMessage(submit.error) : null} />
      </div></VoiceForm></div>
    </Card>
  );
}
