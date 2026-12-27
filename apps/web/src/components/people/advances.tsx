"use client";

import { keepPreviousData, useMutation, useQuery } from "@tanstack/react-query";
import { Ban, HandCoins, Plus, Send, UserX, Wallet, XCircle } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { AccountSelect } from "@/components/account-select";
import { useLedgerSync } from "@/components/control/shared";
import { EntrySheet } from "@/components/ledger/entry-sheet";
import { Fact, FormError, LockHint } from "@/components/org/shared";
import { formErrors } from "@/components/org/types";
import { Button } from "@/components/ui/button";
import { Badge, Callout, Card, EmptyState } from "@/components/ui/card";
import { Meter } from "@/components/ui/charts";
import { ConfirmDialog } from "@/components/ui/confirm";
import { Field, Input, MoneyInput, Select, Textarea } from "@/components/ui/input";
import { Dialog, Sheet } from "@/components/ui/overlay";
import { DataState, Money, Pagination, Table, Td, Th, THead, Tr } from "@/components/ui/table";
import { api, errorMessage, type Page as Paged } from "@/lib/api";
import { fmtDate, inr, todayIST } from "@/lib/format";
import { useSession } from "@/lib/session";
import { ADVANCE_STATUS_LABEL, ADVANCE_STATUS_TONE, peopleKeys, type Advance, type AdvanceRecoverySource, type EmployeeRef } from "./types";

const RECOVERY_SOURCE_LABEL: Record<AdvanceRecoverySource, string> = {
  payroll: "From salary",
  fnf: "Final settlement",
  direct: "Paid back",
};

const LIMIT = 50;

export function AdvanceStatusBadge({ status }: { status: Advance["status"] }) {
  return <Badge tone={ADVANCE_STATUS_TONE[status] ?? "neutral"} dot>{ADVANCE_STATUS_LABEL[status] ?? status}</Badge>;
}

export function AdvancesTab({ openId, onOpen, onCreate }: { openId: string | null; onOpen: (id: string | null) => void; onCreate: (() => void) | null }) {
  const [offset, setOffset] = useState(0);
  const list = useQuery({
    queryKey: peopleKeys.advances(offset),
    queryFn: () => api.get<Paged<Advance>>("/people/advances", { limit: LIMIT, offset }),
    placeholderData: keepPreviousData,
  });
  const rows = list.data?.items ?? [];
  return (
    <>
      <Card>
        <DataState loading={list.isPending} error={list.error} onRetry={() => list.refetch()} empty={rows.length === 0}
          emptyState={<EmptyState icon={<HandCoins className="h-6 w-6" />} title="No salary advances"
            description="Interest-free advances paid by the company and recovered in instalments from salary."
            action={onCreate ? <Button variant="primary" icon={<Plus className="h-4 w-4" />} onClick={onCreate}>New advance</Button> : undefined} />}>
          <Table>
            <THead><tr><Th>Employee</Th><Th>Paid on</Th><Th num>Advance</Th><Th num>Per month</Th><Th num>Outstanding</Th><Th>Status</Th></tr></THead>
            <tbody>
              {rows.map((a) => (
                <Tr key={a.id} interactive onClick={() => onOpen(a.id)} aria-label={`Open advance for ${a.employee_name}`}>
                  <Td><span className="font-medium text-ink">{a.employee_name}</span> <span className="code text-xs text-ink-3">{a.employee_code}</span></Td>
                  <Td>{fmtDate(a.disbursed_on)}</Td>
                  <Td num><Money value={a.amount_minor} /></Td>
                  <Td num><Money value={a.instalment_minor} /></Td>
                  <Td num><Money value={a.remaining_minor} dashZero /></Td>
                  <Td><AdvanceStatusBadge status={a.status} /></Td>
                </Tr>
              ))}
            </tbody>
          </Table>
          <Pagination total={list.data?.total ?? 0} limit={LIMIT} offset={offset} onChange={setOffset} />
        </DataState>
      </Card>
      <AdvanceSheet advanceId={openId} onClose={() => onOpen(null)} />
    </>
  );
}

type Action = "cancel" | "no_show" | "write_off" | "recovery" | null;

function AdvanceSheet({ advanceId, onClose }: { advanceId: string | null; onClose: () => void }) {
  const { can, session } = useSession();
  const sync = useLedgerSync();
  const manage = can("payroll.advances.manage") && session?.role !== "auditor";
  const [entry, setEntry] = useState<string | null>(null);
  const [action, setAction] = useState<Action>(null);
  const detail = useQuery({
    queryKey: peopleKeys.advance(advanceId),
    queryFn: () => api.get<Advance>(`/people/advances/${advanceId}`),
    enabled: Boolean(advanceId),
  });
  const a = detail.data;

  const submit = useMutation({
    mutationFn: () => api.post<Advance>(`/people/advances/${advanceId}/submit`),
    onSuccess: (r) => {
      sync(peopleKeys.all);
      toast.success(r.status === "disbursed" ? "Approved — disbursement posted" : "Sent for approval — a second person must approve");
    },
    onError: (e) => toast.error(errorMessage(e)),
  });

  const outstanding = a?.remaining_minor ?? 0;
  const canCancel = a && ["draft", "submitted", "rejected"].includes(a.status);
  const canNoShow = a?.status === "disbursed";
  const canWriteOff = a && ["recovery_due", "shortfall", "disbursed"].includes(a.status) && outstanding > 0;
  const canRecover = a && ["disbursed", "recovery_due", "shortfall", "written_off"].includes(a.status) && outstanding > 0;

  return (
    <>
      <Sheet open={Boolean(advanceId)} onOpenChange={(o) => { if (!o) onClose(); }}
        title={a ? `Advance to ${a.employee_name}` : "Salary advance"}
        description={a ? `${a.employee_code} · ${["draft", "submitted", "rejected", "cancelled"].includes(a.status) ? "to be paid" : "paid"} ${fmtDate(a.disbursed_on)}` : undefined}
        footer={a && manage && (
          <>
            {canCancel && <Button variant="ghost" icon={<XCircle className="h-4 w-4" />} onClick={() => setAction("cancel")}>Withdraw</Button>}
            {canNoShow && <Button variant="ghost" icon={<UserX className="h-4 w-4" />} onClick={() => setAction("no_show")}>Mark no-show</Button>}
            {canWriteOff && <Button variant="ghost" icon={<Ban className="h-4 w-4" />} onClick={() => setAction("write_off")}>Write off</Button>}
            {canRecover && <Button icon={<Wallet className="h-4 w-4" />} onClick={() => setAction("recovery")}>Record repayment</Button>}
            {(a.status === "draft" || a.status === "rejected") && (
              <Button variant="primary" icon={<Send className="h-4 w-4" />} loading={submit.isPending} onClick={() => submit.mutate()}>Submit for approval</Button>
            )}
          </>
        )}>
        <DataState loading={detail.isPending} error={detail.error} onRetry={() => detail.refetch()} empty={!a} emptyState={null}>
          {a && (
            <div className="space-y-5">
              <div className="flex flex-wrap items-center gap-2">
                <AdvanceStatusBadge status={a.status} />
                <Badge>Interest-free · company funded</Badge>
              </div>
              <div className="rounded-[12px] border border-line p-4">
                <div className="flex items-baseline justify-between gap-4">
                  <span className="eyebrow">Recovered</span>
                  <span className="num text-sm text-ink-2">{inr(a.recovered_minor)} of {inr(a.amount_minor)}</span>
                </div>
                <Meter className="mt-2" value={a.recovered_minor} max={a.amount_minor} tone={a.status === "recovery_due" ? "neg" : a.status === "settled" ? "pos" : "accent"} />
              </div>
              <dl className="grid grid-cols-2 gap-4">
                <Fact label="Advance"><Money value={a.amount_minor} /></Fact>
                <Fact label="Monthly recovery"><Money value={a.instalment_minor} /></Fact>
                <Fact label="Outstanding"><Money value={a.remaining_minor} /></Fact>
                {a.written_off_minor > 0 && <Fact label="Written off"><Money value={a.written_off_minor} /></Fact>}
                <Fact label="Reason" className="col-span-2">{a.reason}</Fact>
                {a.close_reason && <Fact label={a.status === "cancelled" ? "Withdrawn because" : "Note"} className="col-span-2">{a.close_reason}</Fact>}
              </dl>
              {a.status === "submitted" && <Callout tone="warn" title="Awaiting approval">Nothing is paid until a second person approves. It then posts Employee advances Dr / Bank Cr.</Callout>}
              {a.status === "disbursed" && <Callout tone="info">Recovered automatically from each payslip, never taking net pay below zero; a shortfall carries forward.</Callout>}
              {a.status === "recovery_due" && (
                <Callout tone="neg" title="Recovery due">Payroll cannot recover this. Record a repayment when the money comes back, or write the balance off as a bad debt (needs approval).</Callout>
              )}
              {((a.recoveries ?? []).length > 0 || !["draft", "submitted", "rejected", "cancelled"].includes(a.status)) && (
                <section>
                  <h3 className="eyebrow mb-1.5">Repayments</h3>
                  {(a.recoveries ?? []).length === 0 ? (
                    <p className="text-sm text-ink-3">No repayments recorded yet.</p>
                  ) : (
                    <ul className="divide-y divide-line/70 rounded-[10px] border border-line text-sm">
                      {a.recoveries!.map((rec) => (
                        <li key={rec.id} className="flex flex-wrap items-center justify-between gap-2 px-3 py-2">
                          <div className="min-w-0">
                            <div className="flex flex-wrap items-center gap-2 text-ink">
                              <span>{RECOVERY_SOURCE_LABEL[rec.source] ?? rec.source}</span>
                              {rec.payslip_number && <span className="code text-xs text-ink-3">{rec.payslip_number}</span>}
                            </div>
                            <div className="text-xs text-ink-3">{fmtDate(rec.recovered_on)}</div>
                          </div>
                          <div className="flex shrink-0 items-center gap-2">
                            {rec.source === "direct" && rec.entry_id && (
                              <Button size="sm" variant="ghost" onClick={() => setEntry(rec.entry_id)}>View entry</Button>
                            )}
                            <Money value={rec.amount_minor} />
                          </div>
                        </li>
                      ))}
                    </ul>
                  )}
                </section>
              )}
              <div className="flex flex-wrap gap-2">
                {a.posted_entry_id && <Button size="sm" variant="ghost" onClick={() => setEntry(a.posted_entry_id)}>View disbursement entry</Button>}
                {a.writeoff_entry_id && <Button size="sm" variant="ghost" onClick={() => setEntry(a.writeoff_entry_id)}>View write-off entry</Button>}
              </div>
              {manage && (a.status === "draft" || a.status === "rejected") && <LockHint>Submitting asks for your authenticator code</LockHint>}
            </div>
          )}
        </DataState>
      </Sheet>
      {a && (action === "cancel" || action === "no_show" || action === "write_off") && (
        <ReasonDialog advance={a} kind={action} onClose={() => setAction(null)} />
      )}
      {a && action === "recovery" && <RecoveryDialog advance={a} onClose={() => setAction(null)} />}
      <EntrySheet entryId={entry} onClose={() => setEntry(null)} onNavigate={setEntry} />
    </>
  );
}

const REASON_COPY = {
  cancel: {
    title: "Withdraw this advance?", confirm: "Withdraw advance", path: "cancel",
    description: "Use this when the person no longer needs it before it is paid. Nothing has been posted, so nothing is reversed.",
    done: () => "Advance withdrawn",
  },
  no_show: {
    title: "Mark as a no-show?", confirm: "Mark no-show", path: "no-show",
    description: "The advance was paid but the person never joined or left before any recovery. Payroll deductions stop and a recovery task is raised.",
    done: () => "Marked as a no-show — recovery task raised",
  },
  write_off: {
    title: "Write off the balance?", confirm: "Write off", path: "write-off",
    description: "Posts the outstanding balance to bad debts after approval. You can still record a repayment later; it is booked as other income.",
    done: (a: Advance) => (a.status === "written_off" ? "Written off and posted" : "Write-off sent for approval — a second person must approve"),
  },
} as const;

function ReasonDialog({ advance, kind, onClose }: { advance: Advance; kind: "cancel" | "no_show" | "write_off"; onClose: () => void }) {
  const sync = useLedgerSync();
  const copy = REASON_COPY[kind];
  const [reason, setReason] = useState("");
  const [tooShort, setTooShort] = useState(false);
  const run = useMutation({
    mutationFn: () => api.post<Advance>(`/people/advances/${advance.id}/${copy.path}`, { reason: reason.trim() }),
    onSuccess: (a) => { sync(peopleKeys.all); toast.success(copy.done(a)); onClose(); },
  });
  return (
    <ConfirmDialog open onOpenChange={(o) => { if (!o) onClose(); }} title={copy.title} description={copy.description}
      confirmLabel={copy.confirm} busy={run.isPending} error={run.error ? errorMessage(run.error) : null}
      onConfirm={() => { if (reason.trim().length >= 3) run.mutate(); else setTooShort(true); }}>
      <div className="space-y-3">
        <p className="text-sm text-ink-2">{advance.employee_name} · <span className="num">{inr(kind === "cancel" ? advance.amount_minor : advance.remaining_minor)}</span>{kind === "cancel" ? "" : " outstanding"}</p>
        <Field label="Reason" hint="At least 3 characters. Kept in the audit trail." error={tooShort && reason.trim().length < 3 ? "Give a reason of at least 3 characters." : null}>
          {(p) => <Textarea {...p} rows={2} value={reason} maxLength={1000} onChange={(e) => setReason(e.target.value)} autoFocus />}
        </Field>
        {kind === "write_off" && <LockHint />}
      </div>
    </ConfirmDialog>
  );
}

function RecoveryDialog({ advance, onClose }: { advance: Advance; onClose: () => void }) {
  const sync = useLedgerSync();
  const [amount, setAmount] = useState<number | null>(advance.remaining_minor);
  const [on, setOn] = useState(todayIST());
  const [bank, setBank] = useState("");
  const run = useMutation({
    mutationFn: () => api.post<Advance>(`/people/advances/${advance.id}/recoveries`, { amount_minor: amount, received_on: on, bank_account_id: bank || null }),
    onSuccess: (a) => {
      sync(peopleKeys.all);
      toast.success(a.recovered_minor > advance.recovered_minor ? "Repayment recorded and posted" : "Repayment sent for approval — a second person must approve");
      onClose();
    },
  });
  const errors = formErrors(run.error, ["amount_minor", "received_on", "bank_account_id"]);
  const over = amount !== null && amount > advance.remaining_minor;
  return (
    <Dialog open onOpenChange={(o) => { if (!o && !run.isPending) onClose(); }} title="Record a repayment"
      description={`Money ${advance.employee_name} paid back outside payroll — a bank transfer or cash.`}
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button>
        <Button variant="primary" disabled={!amount || amount <= 0 || over || !on} loading={run.isPending} onClick={() => run.mutate()}>Record repayment</Button></>}>
      <div className="space-y-3">
        <Field label="Amount received" error={errors.fields.amount_minor ?? (over ? `Only ${inr(advance.remaining_minor)} is outstanding.` : null)} hint={`${inr(advance.remaining_minor)} outstanding`}>
          {(p) => <MoneyInput {...p} value={amount} onValueChange={setAmount} />}
        </Field>
        <Field label="Received on" error={errors.fields.received_on}>{(p) => <Input {...p} type="date" value={on} max={todayIST()} onChange={(e) => setOn(e.target.value)} />}</Field>
        <Field label="Into" hint="Leave blank for the primary bank account." error={errors.fields.bank_account_id}>
          {(p) => <AccountSelect {...p} value={bank} onChange={(e) => setBank(e.target.value)} filter={(a) => a.type === "asset" && a.is_cash} placeholder="Primary bank account" />}
        </Field>
        <FormError message={errors.general} />
      </div>
    </Dialog>
  );
}

export function NewAdvanceDialog({ onClose, onCreated }: { onClose: () => void; onCreated: (id: string) => void }) {
  const sync = useLedgerSync();
  const [employee, setEmployee] = useState("");
  const [amount, setAmount] = useState<number | null>(null);
  const [instalment, setInstalment] = useState<number | null>(null);
  const [on, setOn] = useState(todayIST());
  const [bank, setBank] = useState("");
  const [reason, setReason] = useState("");
  const employees = useQuery({
    queryKey: ["payroll", "employees", "picker"],
    queryFn: () => api.get<Paged<EmployeeRef>>("/payroll/employees", { status: "active", limit: 200 }),
    staleTime: 60_000,
  });
  const create = useMutation({
    mutationFn: () => api.post<Advance>("/people/advances", {
      employee_id: employee, amount_minor: amount, instalment_minor: instalment ?? amount, disbursed_on: on,
      bank_account_id: bank || null, reason: reason.trim(),
    }),
    onSuccess: (a) => { sync(peopleKeys.all); toast.success("Advance saved as a draft — submit it for approval to pay it"); onCreated(a.id); },
  });
  const errors = formErrors(create.error, ["employee_id", "amount_minor", "instalment_minor", "disbursed_on", "bank_account_id", "reason"]);
  const per = instalment ?? amount;
  const tooBig = amount !== null && instalment !== null && instalment > amount;
  const months = amount && per && per > 0 && !tooBig ? Math.ceil(amount / per) : null;
  const valid = employee && amount && amount > 0 && !tooBig && on && reason.trim().length >= 3;
  const list = employees.data?.items ?? [];
  return (
    <Dialog open onOpenChange={(o) => { if (!o && !create.isPending) onClose(); }} title="New salary advance"
      description="Saved as a draft. Nothing is paid until it is submitted and approved."
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button>
        <Button variant="primary" disabled={!valid} loading={create.isPending} onClick={() => create.mutate()}>Save draft</Button></>}>
      <div className="space-y-3">
        <Callout tone="info" title="Interest-free company advances only">
          KoshAI pays only interest-free advances funded by your company. Interest-bearing or externally funded loans must go through an RBI-licensed lender.
        </Callout>
        <Field label="Employee" error={errors.fields.employee_id}>
          {(p) => (
            <Select {...p} value={employee} onChange={(e) => setEmployee(e.target.value)} disabled={employees.isPending}>
              <option value="">{employees.isPending ? "Loading…" : list.length ? "Choose an employee" : "No active employees"}</option>
              {list.map((emp) => <option key={emp.id} value={emp.id}>{emp.full_name} ({emp.employee_code})</option>)}
            </Select>
          )}
        </Field>
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Advance amount" error={errors.fields.amount_minor}>{(p) => <MoneyInput {...p} value={amount} onValueChange={setAmount} />}</Field>
          <Field label="Recover per month" optional error={errors.fields.instalment_minor ?? (tooBig ? "Cannot exceed the advance." : null)}
            hint={months ? `About ${months} month${months > 1 ? "s" : ""}` : "Blank recovers it in one go"}>
            {(p) => <MoneyInput {...p} value={instalment} onValueChange={setInstalment} />}
          </Field>
          <Field label="Pay on" error={errors.fields.disbursed_on}>{(p) => <Input {...p} type="date" value={on} onChange={(e) => setOn(e.target.value)} />}</Field>
          <Field label="Pay from" error={errors.fields.bank_account_id}>
            {(p) => <AccountSelect {...p} value={bank} onChange={(e) => setBank(e.target.value)} filter={(a) => a.type === "asset" && a.is_cash} placeholder="Primary bank account" />}
          </Field>
        </div>
        <Field label="Reason" error={errors.fields.reason}>{(p) => <Input {...p} value={reason} maxLength={1000} onChange={(e) => setReason(e.target.value)} placeholder="Relocation, medical emergency…" />}</Field>
        <FormError message={errors.general} />
      </div>
    </Dialog>
  );
}
