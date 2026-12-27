"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CalendarCheck, CheckCircle2, CircleAlert, Lock, LockOpen, XCircle } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { outcomeText, useLedgerSync } from "@/components/control/shared";
import { Fact, FormError, LockHint } from "@/components/org/shared";
import { Button } from "@/components/ui/button";
import { Badge, Callout, Card, CardHeader, EmptyState, StatusBadge } from "@/components/ui/card";
import { Checkbox, Field, Input, Textarea } from "@/components/ui/input";
import { Dialog, Sheet } from "@/components/ui/overlay";
import { PlainFacts } from "@/components/ui/plain-facts";
import { DataState, Money, Table, Td, Th, THead, Tr } from "@/components/ui/table";
import { api, errorMessage } from "@/lib/api";
import { useAccounts } from "@/lib/accounts";
import { fmtDate, fmtDateTime, todayIST } from "@/lib/format";
import { factRows } from "@/lib/plain-facts";
import { closeKeys, PERIOD_LABEL, type AccountingRun, type ChecklistItem, type ChecklistSummary, type ClosePack, type FiscalYear, type PeriodChecklist, type PeriodStatus, type YearChecklist } from "./types";

export function PeriodBadge({ status }: { status: PeriodStatus }) {
  return <Badge tone={status === "open" ? "pos" : status === "locked" ? "neutral" : "warn"}>{PERIOD_LABEL[status]}</Badge>;
}

export function usePeriods() {
  return useQuery({ queryKey: closeKeys.periods, queryFn: () => api.get<{ items: FiscalYear[] }>("/ledger/periods") });
}

/* ------------------------------------ list ------------------------------------ */

export function PeriodsTab({ onOpenPeriod, onOpenYear, onCreate }: { onOpenPeriod: (id: string) => void; onOpenYear: (id: string) => void; onCreate: (() => void) | null }) {
  const periods = usePeriods();
  const years = periods.data?.items ?? [];
  return (
    <DataState loading={periods.isPending} error={periods.error} onRetry={() => periods.refetch()} empty={years.length === 0}
      emptyState={<Card><EmptyState icon={<CalendarCheck className="h-6 w-6" />} title="No fiscal years yet" description="Open a fiscal year to create its monthly periods. Postings need a period to land in."
        action={onCreate && <Button variant="primary" onClick={onCreate}>Open a fiscal year</Button>} /></Card>}>
      <div className="space-y-5">
        {years.map((fy) => (
          <Card key={fy.id}>
            <CardHeader title={fy.label} description={`${fmtDate(fy.start_date)} – ${fmtDate(fy.end_date)}${fy.closed_at ? ` · closed ${fmtDateTime(fy.closed_at)}` : ""}`}
              action={<div className="flex items-center gap-2"><StatusBadge status={fy.status} /><Button size="sm" onClick={() => onOpenYear(fy.id)}>{fy.status === "open" ? "Year-end close" : "View close"}</Button></div>} />
            <Table>
              <THead><tr><Th>Period</Th><Th>From</Th><Th>To</Th><Th num>Entries</Th><Th>Status</Th></tr></THead>
              <tbody>
                {fy.periods.map((p) => (
                  <Tr key={p.id} interactive onClick={() => onOpenPeriod(p.id)} aria-label={`Open period ${p.name}`}>
                    <Td className="font-medium text-ink">{p.name}</Td>
                    <Td>{fmtDate(p.start_date)}</Td>
                    <Td>{fmtDate(p.end_date)}</Td>
                    <Td num muted>{p.entries}</Td>
                    <Td><PeriodBadge status={p.status} /></Td>
                  </Tr>
                ))}
              </tbody>
            </Table>
          </Card>
        ))}
      </div>
    </DataState>
  );
}

export function NewFiscalYearDialog({ onClose }: { onClose: () => void }) {
  const queryClient = useQueryClient();
  const [date, setDate] = useState(() => todayIST());
  const create = useMutation({
    mutationFn: () => api.post<{ id: string }>("/ledger/fiscal-years", { any_date: date }),
    onSuccess: () => { void queryClient.invalidateQueries({ queryKey: closeKeys.periods }); toast.success("Fiscal year opened with its monthly periods"); onClose(); },
  });
  return (
    <Dialog open onOpenChange={(o) => { if (!o && !create.isPending) onClose(); }} title="Open a fiscal year"
      description="Pick any date inside the year. Its start follows your workspace's fiscal-year start month."
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" disabled={!date} loading={create.isPending} onClick={() => create.mutate()}>Open fiscal year</Button></>}>
      <div className="space-y-3">
        <Field label="A date in the year">{(p) => <Input {...p} type="date" value={date} onChange={(e) => setDate(e.target.value)} />}</Field>
        <FormError message={create.error ? errorMessage(create.error) : null} />
      </div>
    </Dialog>
  );
}

/* ---------------------------------- checklist ---------------------------------- */

function Evidence({ value }: { value: Record<string, unknown> }) {
  if (factRows(value).length === 0) return null;
  return (
    <details className="mt-1 text-xs text-ink-3">
      <summary className="cursor-pointer select-none">See the details</summary>
      <PlainFacts data={value} className="mt-1.5 max-h-64 overflow-auto bg-surface" />
    </details>
  );
}

export function ChecklistView({ checklist }: { checklist: ChecklistSummary }) {
  return (
    <ul className="space-y-2" aria-label="Close checklist">
      {checklist.items.map((i: ChecklistItem) => {
        const Icon = i.passed ? CheckCircle2 : i.severity === "blocker" ? XCircle : CircleAlert;
        return (
          <li key={i.key} className="flex gap-2.5 rounded-[10px] border border-line px-3 py-2.5">
            <Icon aria-hidden className={`mt-0.5 h-4 w-4 shrink-0 ${i.passed ? "text-pos" : i.severity === "blocker" ? "text-neg" : "text-warn"}`} />
            <div className="min-w-0 flex-1 text-[13px]">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-ink">{i.label}</span>
                <span className="sr-only">{i.passed ? "passed" : "failed"}</span>
                {!i.passed && <Badge tone={i.severity === "blocker" ? "neg" : "warn"}>{i.severity === "blocker" ? "Blocks close" : "Warning"}</Badge>}
              </div>
              {i.hint && <p className="text-ink-3">{i.hint}</p>}
              <Evidence value={i.evidence} />
            </div>
          </li>
        );
      })}
    </ul>
  );
}

function packSubject(pack: ClosePack): string {
  if (pack.scope === "period") return pack.checklist.period?.name ?? "Period";
  return pack.checklist.fiscal_year?.label ?? "Fiscal year";
}

export function PackList({ periodId, yearId }: { periodId: string | null; yearId: string | null }) {
  const [selected, setSelected] = useState<ClosePack | null>(null);
  const packs = useQuery({
    queryKey: closeKeys.packs(periodId, yearId),
    queryFn: () => api.get<{ items: ClosePack[] }>("/close/packs", { period_id: periodId ?? undefined, fiscal_year_id: yearId ?? undefined, limit: 20 }),
  });
  const rows = packs.data?.items ?? [];
  return (
    <>
      <DataState loading={packs.isPending} error={packs.error} onRetry={() => packs.refetch()} empty={rows.length === 0}
        emptyState={<p className="text-sm text-ink-3">No close recorded yet.</p>}>
        <ul className="space-y-1.5 text-[13px]">
          {rows.map((p) => (
            <li key={p.id}>
              <button type="button" onClick={() => setSelected(p)}
                className="w-full rounded-[10px] border border-line px-3 py-2 text-left transition-colors hover:bg-surface-2/70 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/30">
                <span className="text-ink">{p.outcome.replace(/_/g, "-")}</span>
                <span className="text-ink-3"> · {fmtDateTime(p.recorded_at)}{p.recorded_by_name ? ` · ${p.recorded_by_name}` : ""}</span>
                {p.checklist.warnings_failed.length > 0 && <span className="block text-xs text-warn">Closed with {p.checklist.warnings_failed.length} warning(s) acknowledged</span>}
              </button>
            </li>
          ))}
        </ul>
      </DataState>
      <Sheet open={Boolean(selected)} onOpenChange={(o) => { if (!o) setSelected(null); }}
        title={selected ? `Close pack — ${packSubject(selected)}` : "Close pack"}
        description={selected ? `${selected.outcome.replace(/_/g, "-")} · ${fmtDateTime(selected.recorded_at)}` : undefined}>
        {selected && (
          <div className="space-y-5">
            <div className="flex flex-wrap items-center gap-2">
              <StatusBadge status={selected.outcome} />
              {selected.checklist.warnings_failed.length > 0 && (
                <Badge tone="warn">{selected.checklist.warnings_failed.length} warning(s) acknowledged</Badge>
              )}
            </div>
            <dl className="grid grid-cols-2 gap-4 rounded-[12px] border border-line p-4">
              <Fact label={selected.scope === "period" ? "Period" : "Fiscal year"}>
                {packSubject(selected)}
                {selected.scope === "period" && selected.checklist.period?.fiscal_year ? ` (${selected.checklist.period.fiscal_year})` : ""}
              </Fact>
              <Fact label="Outcome">{selected.outcome.replace(/_/g, "-")}</Fact>
              <Fact label="Recorded by">{selected.recorded_by_name ?? "System"}</Fact>
              <Fact label="Recorded">{fmtDateTime(selected.recorded_at)}</Fact>
            </dl>
            <section>
              <h3 className="eyebrow mb-1.5">Checklist as recorded</h3>
              <ChecklistView checklist={selected.checklist} />
            </section>
          </div>
        )}
      </Sheet>
    </>
  );
}

/** A 409 from a close carries the current checklist; show its failed items. */
function blockedChecklist(error: unknown): ChecklistSummary | null {
  const details = (error as { details?: { checklist?: ChecklistSummary } } | null)?.details;
  return details?.checklist ?? null;
}

/* ------------------------------------ period ------------------------------------ */

export function PeriodSheet({ periodId, onClose, canManage }: { periodId: string | null; onClose: () => void; canManage: boolean }) {
  const queryClient = useQueryClient();
  const [closing, setClosing] = useState<"soft_closed" | "locked" | null>(null);
  const [reopening, setReopening] = useState(false);
  const check = useQuery({ queryKey: closeKeys.periodChecklist(periodId), queryFn: () => api.get<PeriodChecklist>(`/close/periods/${periodId}/checklist`), enabled: Boolean(periodId) });
  const c = check.data;
  const period = c?.period;
  const sync = () => { void queryClient.invalidateQueries({ queryKey: closeKeys.periods }); void queryClient.invalidateQueries({ queryKey: ["close"] }); };
  const reopenSoft = useMutation({
    mutationFn: () => api.post(`/ledger/periods/${periodId}/status`, { status: "open", reason: "Re-opened from the close screen" }),
    onSuccess: () => { sync(); toast.success("Period re-opened for posting"); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  return (
    <>
      <Sheet open={Boolean(periodId)} onOpenChange={(o) => { if (!o) onClose(); }} title={period ? period.name : "Period"} description={period ? `${period.fiscal_year} · ${fmtDate(period.start_date)} – ${fmtDate(period.end_date)}` : undefined}
        footer={period && canManage && (
          <>
            {period.status === "soft_closed" && <Button icon={<LockOpen className="h-4 w-4" />} loading={reopenSoft.isPending} onClick={() => reopenSoft.mutate()}>Re-open</Button>}
            {period.status === "locked" && <Button icon={<LockOpen className="h-4 w-4" />} onClick={() => setReopening(true)}>Request re-open</Button>}
            {period.status === "open" && <Button disabled={!c.ready} onClick={() => setClosing("soft_closed")}>Soft-close</Button>}
            {period.status !== "locked" && <Button variant="primary" icon={<Lock className="h-4 w-4" />} disabled={!c.ready} onClick={() => setClosing("locked")}>Lock</Button>}
          </>
        )}>
        <DataState loading={check.isPending} error={check.error} onRetry={() => check.refetch()} empty={!c} emptyState={null}>
          {c && period && (
            <div className="space-y-5">
              <div className="flex items-center gap-2"><PeriodBadge status={period.status} />{period.fiscal_year_status === "closed" && <Badge>Year closed</Badge>}</div>
              {period.status === "locked"
                ? <Callout tone="info">Locked periods refuse every posting. Re-opening needs a written reason, your authenticator code and, with a team, a second approver.</Callout>
                : period.status === "soft_closed"
                  ? <Callout tone="info">Soft-closed: only people with period-management rights can still post here.</Callout>
                  : c.ready
                    ? <Callout tone="pos" title="Ready to close">{c.warnings_failed.length ? `${c.warnings_failed.length} warning(s) to acknowledge.` : "Every check passes."}</Callout>
                    : <Callout tone="neg" title="Not ready to close">{c.blockers_failed.length} check(s) block the close.</Callout>}
              <section><h3 className="eyebrow mb-1.5">Checklist</h3><ChecklistView checklist={c} /></section>
              <section><h3 className="eyebrow mb-1.5">Close history</h3><PackList periodId={period.id} yearId={null} /></section>
            </div>
          )}
        </DataState>
      </Sheet>
      {c && period && closing && <ClosePeriodDialog checklist={c} status={closing} onClose={() => setClosing(null)} onDone={sync} />}
      {period && reopening && <ReopenDialog periodId={period.id} name={period.name} onClose={() => setReopening(false)} onDone={sync} />}
    </>
  );
}

function ClosePeriodDialog({ checklist, status, onClose, onDone }: { checklist: PeriodChecklist; status: "soft_closed" | "locked"; onClose: () => void; onDone: () => void }) {
  const [ack, setAck] = useState(false);
  const [note, setNote] = useState("");
  const warnings = checklist.items.filter((i) => !i.passed && i.severity === "warning");
  const close = useMutation({
    mutationFn: () => api.post(`/close/periods/${checklist.period.id}/close`, { status, acknowledge_warnings: ack, note: note.trim() || null }),
    onSuccess: () => { onDone(); toast.success(status === "locked" ? "Period locked — close pack recorded" : "Period soft-closed — close pack recorded"); onClose(); },
  });
  const blocked = blockedChecklist(close.error);
  return (
    <Dialog open onOpenChange={(o) => { if (!o && !close.isPending) onClose(); }} title={`${status === "locked" ? "Lock" : "Soft-close"} ${checklist.period.name}?`}
      description={status === "locked" ? "Nobody can post into a locked period. Re-opening it later needs an audited request." : "Only period managers can post into a soft-closed period."}
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" disabled={warnings.length > 0 && !ack} loading={close.isPending} onClick={() => close.mutate()}>{status === "locked" ? "Lock period" : "Soft-close"}</Button></>}>
      <div className="space-y-3">
        {warnings.length > 0 && (
          <Callout tone="warn" title="Warnings">
            <ul className="list-disc pl-4">{warnings.map((w) => <li key={w.key}>{w.label}{w.hint ? ` — ${w.hint}` : ""}</li>)}</ul>
            <label className="mt-2 flex items-center gap-2 text-ink"><Checkbox checked={ack} onChange={(e) => setAck(e.target.checked)} /> Close anyway</label>
          </Callout>
        )}
        <Field label="Note" optional>{(p) => <Textarea {...p} rows={2} maxLength={500} value={note} onChange={(e) => setNote(e.target.value)} />}</Field>
        <FormError message={close.error ? errorMessage(close.error) : null} />
        {blocked && <ChecklistView checklist={{ ...blocked, items: blocked.items.filter((i) => !i.passed) }} />}
      </div>
    </Dialog>
  );
}

function ReopenDialog({ periodId, name, onClose, onDone }: { periodId: string; name: string; onClose: () => void; onDone: () => void }) {
  const queryClient = useQueryClient();
  const [reason, setReason] = useState("");
  const reopen = useMutation({
    mutationFn: () => api.post<{ approval_request_id: string; status: string }>(`/ledger/periods/${periodId}/reopen`, { reason: reason.trim() }),
    onSuccess: (r) => { onDone(); void queryClient.invalidateQueries({ queryKey: ["approvals"] }); toast.success(outcomeText(r.status, "Period re-opened")); onClose(); },
  });
  const short = reason.trim().length < 10;
  return (
    <Dialog open onOpenChange={(o) => { if (!o && !reopen.isPending) onClose(); }} title={`Re-open ${name}?`} description="An audited emergency re-open. Your reason is kept with the period's history."
      footer={<><LockHint className="mr-auto" /><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" disabled={short} loading={reopen.isPending} onClick={() => reopen.mutate()}>Request re-open</Button></>}>
      <div className="space-y-3">
        <Field label="Reason" hint="At least 10 characters" error={reason.length > 0 && short ? "Give a little more detail" : undefined}>
          {(p) => <Textarea {...p} rows={3} maxLength={500} value={reason} onChange={(e) => setReason(e.target.value)} placeholder="What needs correcting, and why it cannot wait for the next period" />}
        </Field>
        <FormError message={reopen.error ? errorMessage(reopen.error) : null} />
      </div>
    </Dialog>
  );
}

/* ------------------------------------ year ------------------------------------ */

export function YearSheet({ yearId, onClose, canManage }: { yearId: string | null; onClose: () => void; canManage: boolean }) {
  const sync = useLedgerSync();
  const [ack, setAck] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const check = useQuery({ queryKey: closeKeys.yearChecklist(yearId), queryFn: () => api.get<YearChecklist>(`/close/fiscal-years/${yearId}/checklist`), enabled: Boolean(yearId) });
  const accounts = useAccounts({ includeInactive: true });
  const names = new Map((accounts.data?.items ?? []).map((a) => [a.id, `${a.code} · ${a.name}`]));
  const c = check.data;
  const fy = c?.fiscal_year;
  const warnings = c?.items.filter((i) => !i.passed && i.severity === "warning") ?? [];
  const submit = useMutation({
    mutationFn: () => api.post<{ run: AccountingRun }>(`/close/fiscal-years/${yearId}/close`, { acknowledge_warnings: ack }),
    onSuccess: (r) => { sync(closeKeys.periods, ["close"]); setConfirming(false); toast.success(outcomeText(r.run.status, "Year closed — closing entries posted", ["pending"])); },
  });
  const blocked = blockedChecklist(submit.error);
  return (
    <Sheet open={Boolean(yearId)} onOpenChange={(o) => { if (!o) onClose(); }} width="xl" title={fy ? `Close ${fy.label}` : "Year-end close"} description={fy ? `${fmtDate(fy.start_date)} – ${fmtDate(fy.end_date)}` : undefined}
      footer={fy && canManage && fy.status === "open" && !c.pending_close_run_id && (
        <Button variant="primary" icon={<Lock className="h-4 w-4" />} disabled={!c.ready} onClick={() => setConfirming(true)}>Close the year</Button>
      )}>
      <DataState loading={check.isPending} error={check.error} onRetry={() => check.refetch()} empty={!c} emptyState={null}>
        {c && fy && (
          <div className="space-y-5">
            {fy.status === "closed"
              ? <Callout tone="info" title="Closed">{fy.closed_at ? `Closed ${fmtDateTime(fy.closed_at)}.` : ""} Income and expense balances were moved to retained earnings.</Callout>
              : c.pending_close_run_id
                ? <Callout tone="warn" title="Awaiting approval">The close of {fy.label} has been submitted and a second person must approve it.</Callout>
                : c.ready
                  ? <Callout tone="pos" title="Ready to close">Closing is irreversible once approved. {warnings.length ? `${warnings.length} warning(s) to acknowledge.` : ""}</Callout>
                  : <Callout tone="neg" title="Not ready to close">{c.blockers_failed.length} check(s) block the close.</Callout>}
            {fy.status === "open" && (
              <section>
                <h3 className="eyebrow mb-1.5">Closing entries (preview) · net <Money value={c.net_profit_minor} colored /></h3>
                {c.closing_entries.length === 0 ? <p className="text-sm text-ink-3">No income or expense balances to close.</p> : (
                  <div className="space-y-3">
                    {c.closing_entries.map((e) => (
                      <div key={e.entity_id} className="rounded-[10px] border border-line">
                        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-3 py-2 text-[13px]">
                          <span className="font-medium text-ink">{e.entity_name}</span>
                          <span className="text-ink-3">Income <Money value={e.income_minor} /> · Expense <Money value={e.expense_minor} /> · Net <Money value={e.net_profit_minor} colored /></span>
                        </div>
                        <Table>
                          <THead><tr><Th>Account</Th><Th num>Debit</Th><Th num>Credit</Th></tr></THead>
                          <tbody>
                            {e.journal.lines.map((l, i) => (
                              <Tr key={i}>
                                <Td>{names.get(l.account) ?? l.account}{l.memo && <span className="block text-xs text-ink-3">{l.memo}</span>}</Td>
                                <Td num><Money value={l.debit_minor} dashZero /></Td>
                                <Td num><Money value={l.credit_minor} dashZero /></Td>
                              </Tr>
                            ))}
                          </tbody>
                        </Table>
                      </div>
                    ))}
                  </div>
                )}
              </section>
            )}
            <section><h3 className="eyebrow mb-1.5">Checklist</h3><ChecklistView checklist={c} /></section>
            <section><h3 className="eyebrow mb-1.5">Close history</h3><PackList periodId={null} yearId={fy.id} /></section>
          </div>
        )}
      </DataState>
      {confirming && fy && (
        <Dialog open onOpenChange={(o) => { if (!o && !submit.isPending) setConfirming(false); }} title={`Close ${fy.label}?`}
          description="Posts a closing entry per entity on the last day of the year, moving income and expense to retained earnings. This cannot be undone once approved."
          footer={<><LockHint className="mr-auto" /><Button variant="ghost" onClick={() => setConfirming(false)}>Cancel</Button><Button variant="primary" disabled={warnings.length > 0 && !ack} loading={submit.isPending} onClick={() => submit.mutate()}>Close the year</Button></>}>
          <div className="space-y-3">
            {warnings.length > 0 && (
              <Callout tone="warn" title="Warnings">
                <ul className="list-disc pl-4">{warnings.map((w) => <li key={w.key}>{w.label}</li>)}</ul>
                <label className="mt-2 flex items-center gap-2 text-ink"><Checkbox checked={ack} onChange={(e) => setAck(e.target.checked)} /> Close anyway</label>
              </Callout>
            )}
            <FormError message={submit.error ? errorMessage(submit.error) : null} />
            {blocked && <ChecklistView checklist={{ ...blocked, items: blocked.items.filter((i) => !i.passed) }} />}
          </div>
        </Dialog>
      )}
    </Sheet>
  );
}
