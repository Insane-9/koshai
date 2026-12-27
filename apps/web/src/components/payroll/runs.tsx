"use client";

import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Banknote, Calculator, CheckCircle2, Download, FileSpreadsheet, ListChecks, Plus, Send, Trash2, XCircle } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { AccountSelect } from "@/components/account-select";
import { UnverifiedBadge, useLedgerSync } from "@/components/control/shared";
import { EntrySheet } from "@/components/ledger/entry-sheet";
import { Fact, FormError, LockHint } from "@/components/org/shared";
import { formErrors } from "@/components/org/types";
import { Button } from "@/components/ui/button";
import { Badge, Callout, Card, EmptyState, StatusBadge } from "@/components/ui/card";
import { ConfirmDialog } from "@/components/ui/confirm";
import { Field, Input, MoneyInput, Select, Textarea } from "@/components/ui/input";
import { Dialog, Sheet } from "@/components/ui/overlay";
import { DataState, Money, Pagination, Table, Td, Th, THead, Tr } from "@/components/ui/table";
import { api, errorMessage, type Page as Paged } from "@/lib/api";
import { fmtDate, fmtMonth, todayIST } from "@/lib/format";
import { factText } from "@/lib/plain-facts";
import { useSession } from "@/lib/session";
import { Citations, PayslipSheet } from "./payslip";
import {
  LEVY_LABEL, payrollKeys, RUN_STATUS_LABEL, type Employee, type PayComponent, type PayslipSummary, type Run, type RunInput, type RunStatus, type StatutorySummary,
} from "./types";

const LIMIT = 50;
const STATUSES: RunStatus[] = ["draft", "computed", "submitted", "approved", "posted", "paid", "cancelled"];

export function RunStatusBadge({ status }: { status: RunStatus }) {
  return <StatusBadge status={status} />;
}

const runTitle = (r: Pick<Run, "title" | "kind" | "period_start">) =>
  r.title ?? `${fmtMonth(r.period_start)}${r.kind === "off_cycle" ? " · off-cycle" : ""}`;

export function RunsTab({ openId, onOpen, onCreate }: { openId: string | null; onOpen: (id: string | null) => void; onCreate: (() => void) | null }) {
  const [status, setStatus] = useState("");
  const [offset, setOffset] = useState(0);
  const list = useQuery({
    queryKey: payrollKeys.runs(status, offset),
    queryFn: () => api.get<Paged<Run>>("/payroll/runs", { status, limit: LIMIT, offset }),
    placeholderData: keepPreviousData,
  });
  const rows = list.data?.items ?? [];
  return (
    <>
      <Card>
        <div className="flex flex-wrap items-center gap-2 border-b border-line px-5 py-3">
          <Select aria-label="Filter by status" className="w-48" value={status} onChange={(e) => { setStatus(e.target.value); setOffset(0); }}>
            <option value="">All statuses</option>
            {STATUSES.map((s) => <option key={s} value={s}>{RUN_STATUS_LABEL[s]}</option>)}
          </Select>
        </div>
        <DataState loading={list.isPending} error={list.error} onRetry={() => list.refetch()} empty={rows.length === 0}
          emptyState={<EmptyState icon={<Banknote className="h-6 w-6" />} title={status ? "No runs with this status" : "No payroll runs yet"}
            description="A run computes every active employee’s pay for a month, is approved, posts one journal and produces the bank file."
            action={onCreate && !status ? <Button variant="primary" icon={<Plus className="h-4 w-4" />} onClick={onCreate}>New run</Button> : undefined} />}>
          <Table>
            <THead><tr><Th>Run</Th><Th>Pay date</Th><Th num>People</Th><Th num>Gross</Th><Th num>Net pay</Th><Th>Rules</Th><Th>Status</Th></tr></THead>
            <tbody>
              {rows.map((r) => (
                <Tr key={r.id} interactive onClick={() => onOpen(r.id)} aria-label={`Open payroll run ${runTitle(r)}`}>
                  <Td><span className="font-medium text-ink">{runTitle(r)}</span><span className="block text-xs text-ink-3">{r.entity_name}</span></Td>
                  <Td>{fmtDate(r.pay_date)}</Td>
                  <Td num>{r.employee_count}</Td>
                  <Td num><Money value={r.gross_minor} /></Td>
                  <Td num><Money value={r.net_minor} /></Td>
                  <Td>{r.status === "draft" ? <span className="text-ink-3">—</span> : r.unverified_rules ? <UnverifiedBadge short /> : <Badge tone="pos">Confirmed</Badge>}</Td>
                  <Td><RunStatusBadge status={r.status} /></Td>
                </Tr>
              ))}
            </tbody>
          </Table>
          <Pagination total={list.data?.total ?? 0} limit={LIMIT} offset={offset} onChange={setOffset} />
        </DataState>
      </Card>
      <RunSheet runId={openId} onClose={() => onOpen(null)} />
    </>
  );
}

/* ------------------------------------ detail ---------------------------------- */

type Dialogs = "inputs" | "pay" | "cancel" | null;

function RunSheet({ runId, onClose }: { runId: string | null; onClose: () => void }) {
  const { can, session } = useSession();
  const sync = useLedgerSync();
  const manage = can("payroll.run.manage") && session?.role !== "auditor";
  const [dialog, setDialog] = useState<Dialogs>(null);
  const [payslip, setPayslip] = useState<string | null>(null);
  const [entry, setEntry] = useState<string | null>(null);
  const [slipOffset, setSlipOffset] = useState(0);

  const detail = useQuery({ queryKey: payrollKeys.run(runId), queryFn: () => api.get<Run>(`/payroll/runs/${runId}`), enabled: Boolean(runId) });
  const r = detail.data;
  const computed = r && r.status !== "draft" && r.status !== "cancelled";
  const slips = useQuery({
    queryKey: [...payrollKeys.runPayslips(runId), slipOffset],
    queryFn: () => api.get<Paged<PayslipSummary>>(`/payroll/runs/${runId}/payslips`, { limit: LIMIT, offset: slipOffset }),
    enabled: Boolean(computed),
  });
  const summary = useQuery({
    queryKey: payrollKeys.runSummary(runId),
    queryFn: () => api.get<StatutorySummary>(`/payroll/runs/${runId}/statutory-summary`),
    enabled: Boolean(computed),
  });

  const act = useMutation({
    mutationFn: (action: "compute" | "submit" | "post" | "bank-file") => api.post<Run>(`/payroll/runs/${runId}/${action}`),
    onSuccess: (res, action) => {
      sync(payrollKeys.all);
      if (action === "compute") toast.success("Computed — review the payslips before submitting");
      else if (action === "submit") toast.success(res.status === "posted" ? "Approved and posted to the books" : "Sent for approval — a second person must approve");
      else if (action === "post") toast.success("Payroll journal posted");
      else toast.success("Bank file ready");
    },
    onError: (e) => toast.error(errorMessage(e)),
  });

  const downloadBankFile = async () => {
    try {
      await api.download(`/payroll/runs/${runId}/bank-file`, undefined, "payroll-bank.csv");
    } catch (e) {
      toast.error(errorMessage(e));
    }
  };

  const t = r?.totals;
  const unverifiedDues = (summary.data?.dues ?? []).some((d) => !d.rule?.verified);
  const pii = can("payroll.pii.read");

  return (
    <>
      <Sheet open={Boolean(runId)} onOpenChange={(o) => { if (!o) onClose(); }} width="xl"
        title={r ? `Payroll — ${runTitle(r)}` : "Payroll run"}
        description={r ? `${r.entity_name} · ${fmtDate(r.period_start)} – ${fmtDate(r.period_end)} · pays ${fmtDate(r.pay_date)}` : undefined}
        footer={r && manage && (
          <>
            {!["approved", "posted", "paid", "cancelled"].includes(r.status) && (
              <Button variant="ghost" icon={<XCircle className="h-4 w-4" />} onClick={() => setDialog("cancel")}>Cancel run</Button>
            )}
            {(r.status === "draft" || r.status === "computed") && (
              <>
                <Button icon={<ListChecks className="h-4 w-4" />} onClick={() => setDialog("inputs")}>Attendance & one-time pay</Button>
                <Button variant={r.status === "draft" ? "primary" : "secondary"} icon={<Calculator className="h-4 w-4" />} loading={act.isPending && act.variables === "compute"} onClick={() => act.mutate("compute")}>
                  {r.status === "draft" ? "Compute" : "Recompute"}
                </Button>
              </>
            )}
            {r.status === "computed" && <Button variant="primary" icon={<Send className="h-4 w-4" />} loading={act.isPending && act.variables === "submit"} onClick={() => act.mutate("submit")}>Submit for approval</Button>}
            {r.status === "approved" && <Button variant="primary" loading={act.isPending && act.variables === "post"} onClick={() => act.mutate("post")}>Post journal</Button>}
            {(r.status === "posted" || r.status === "paid") && pii && (
              r.has_bank_file
                ? <Button icon={<Download className="h-4 w-4" />} onClick={() => void downloadBankFile()}>Bank file</Button>
                : <Button icon={<FileSpreadsheet className="h-4 w-4" />} loading={act.isPending && act.variables === "bank-file"} onClick={() => act.mutate("bank-file")}>Make bank file</Button>
            )}
            {r.status === "posted" && <Button variant="primary" icon={<CheckCircle2 className="h-4 w-4" />} onClick={() => setDialog("pay")}>Mark paid</Button>}
          </>
        )}>
        <DataState loading={detail.isPending} error={detail.error} onRetry={() => detail.refetch()} empty={!r} emptyState={null}>
          {r && (
            <div className="space-y-6">
              <div className="flex flex-wrap items-center gap-2">
                <RunStatusBadge status={r.status} />
                {computed && (r.unverified_rules ? <UnverifiedBadge /> : <Badge tone="pos">Every rule confirmed by your CA</Badge>)}
                {r.kind === "off_cycle" && <Badge tone="info">Off-cycle</Badge>}
              </div>
              {r.status === "draft" && <Callout tone="info">Enter loss-of-pay days and overtime if any, then compute. Nothing is posted until the run is approved.</Callout>}
              {r.status === "submitted" && <Callout tone="warn" title="Awaiting approval">Salaries, bank details and attendance of everyone in this run are locked until it is approved or sent back.</Callout>}
              {r.status === "cancelled" && r.cancel_reason && <Callout tone="neutral" title="Cancelled">{r.cancel_reason}</Callout>}
              {(r.warnings ?? []).length > 0 && (
                <Callout tone="warn" title="Check before submitting">
                  <ul className="list-disc space-y-0.5 pl-4">{r.warnings!.map((w, i) => <li key={i}>{w.employee_code ? <span className="code mr-1">{w.employee_code}</span> : null}{w.message ?? factText("warning", w).text}</li>)}</ul>
                </Callout>
              )}

              {computed && t && (
                <dl className="grid grid-cols-2 gap-4 rounded-[12px] border border-line p-4 sm:grid-cols-4">
                  <Fact label="Gross"><Money value={t.gross_minor} /></Fact>
                  <Fact label="Deductions"><Money value={t.total_deductions_minor} /></Fact>
                  <Fact label="Net pay"><Money value={t.net_minor} className="font-semibold" /></Fact>
                  <Fact label="Cost to company"><Money value={t.employer_cost_minor} /></Fact>
                </dl>
              )}

              {computed && (
                <section className="space-y-2">
                  <div className="flex flex-wrap items-center gap-2"><h3 className="eyebrow">Statutory dues from this run</h3>{unverifiedDues && <UnverifiedBadge />}</div>
                  <DataState loading={summary.isPending} error={summary.error} onRetry={() => summary.refetch()} empty={(summary.data?.dues ?? []).length === 0}
                    emptyState={<p className="text-sm text-ink-3">Nothing is due from this run.</p>}>
                    <div className="rounded-[10px] border border-line">
                      <Table>
                        <THead><tr><Th>Levy</Th><Th>Due by</Th><Th num>Amount</Th><Th>Rule</Th></tr></THead>
                        <tbody>
                          {(summary.data?.dues ?? []).map((d, i) => (
                            <Tr key={`${d.levy}-${d.state}-${i}`}>
                              <Td className="text-ink">{LEVY_LABEL[d.levy] ?? d.levy}{d.state ? ` · ${d.state}` : ""}</Td>
                              <Td>{fmtDate(d.due_date)}</Td>
                              <Td num><Money value={d.amount_minor} /></Td>
                              <Td>{d.rule ? <span className="text-xs text-ink-3" title={d.rule.source_ref}>{d.rule.title}{!d.rule.verified && <UnverifiedBadge short className="ml-1.5 align-middle" />}</span> : <span className="text-xs text-ink-3">—</span>}</Td>
                            </Tr>
                          ))}
                        </tbody>
                      </Table>
                    </div>
                    {(summary.data?.establishment_charges ?? []).map((c) => (
                      <p key={c.code} className="text-xs text-ink-3">
                        Provident fund includes <Money value={c.amount_minor} /> of {c.label.toLowerCase()}{c.formula ? ` (${c.formula})` : ""}; it is not on any payslip.
                      </p>
                    ))}
                  </DataState>
                </section>
              )}

              {computed && (
                <section className="space-y-2">
                  <h3 className="eyebrow">Payslips</h3>
                  <div className="rounded-[10px] border border-line">
                    <DataState loading={slips.isPending} error={slips.error} onRetry={() => slips.refetch()} empty={(slips.data?.items ?? []).length === 0}
                      emptyState={<EmptyState title="No payslips" description="No active employee had a salary structure in force for this month." />}>
                      <Table>
                        <THead><tr><Th>Employee</Th><Th num>Gross</Th><Th num>Deductions</Th><Th num>Net</Th></tr></THead>
                        <tbody>
                          {(slips.data?.items ?? []).map((s) => (
                            <Tr key={s.id} interactive onClick={() => setPayslip(s.id)} aria-label={`Open payslip for ${s.full_name}`}>
                              <Td><span className="text-ink">{s.full_name}</span> <span className="code text-xs text-ink-3">{s.employee_code}</span>
                                {s.shortfall_minor > 0 && <Badge tone="warn" className="ml-2">Shortfall carried</Badge>}</Td>
                              <Td num><Money value={s.gross_minor} /></Td>
                              <Td num><Money value={s.total_deductions_minor} /></Td>
                              <Td num><Money value={s.net_minor} /></Td>
                            </Tr>
                          ))}
                        </tbody>
                      </Table>
                      <Pagination total={slips.data?.total ?? 0} limit={LIMIT} offset={slipOffset} onChange={setSlipOffset} />
                    </DataState>
                  </div>
                </section>
              )}

              {(r.rules_snapshot ?? []).length > 0 && <Citations rules={r.rules_snapshot!} />}

              <div className="flex flex-wrap gap-2">
                {r.journal_entry_id && <Button size="sm" variant="ghost" onClick={() => setEntry(r.journal_entry_id)}>View payroll journal</Button>}
                {r.payment_entry_id && <Button size="sm" variant="ghost" onClick={() => setEntry(r.payment_entry_id)}>View payment entry</Button>}
              </div>
              {manage && ["computed", "approved", "posted"].includes(r.status) && <LockHint>Submitting, posting, paying and the bank file ask for your authenticator code</LockHint>}
            </div>
          )}
        </DataState>
      </Sheet>
      {r && dialog === "inputs" && <InputsDialog run={r} onClose={() => setDialog(null)} />}
      {r && dialog === "pay" && <PayDialog run={r} onClose={() => setDialog(null)} />}
      {r && dialog === "cancel" && <CancelRunDialog run={r} onClose={() => setDialog(null)} />}
      <PayslipSheet payslipId={payslip} onClose={() => setPayslip(null)} />
      <EntrySheet entryId={entry} onClose={() => setEntry(null)} onNavigate={setEntry} />
    </>
  );
}

/* ------------------------------------ dialogs --------------------------------- */

/** Worked out by the run or by a final settlement, so adding them by hand would pay them twice. */
const WORKED_OUT_CODES = new Set(["ARREARS", "GRATUITY", "NOTICE_PAY", "NOTICE_RECOVERY", "OVERTIME"]);

interface OneTimeDraft { component_code: string; amount_minor: number | null; note: string }
interface InputDraft { lop: string; ot: string; oneTime: OneTimeDraft[] }

function InputsDialog({ run, onClose }: { run: Run; onClose: () => void }) {
  const queryClient = useQueryClient();
  const employees = useQuery({
    queryKey: ["payroll", "employees", "active", run.entity_id],
    queryFn: () => api.get<Paged<Employee>>("/payroll/employees", { status: "active", entity_id: run.entity_id, limit: 200 }),
  });
  const inputs = useQuery({ queryKey: payrollKeys.runInputs(run.id), queryFn: () => api.get<Paged<RunInput>>(`/payroll/runs/${run.id}/inputs`) });
  const components = useQuery({ queryKey: payrollKeys.components, queryFn: () => api.get<Paged<PayComponent>>("/payroll/components") });
  const [edits, setEdits] = useState<Record<string, InputDraft>>({});
  const saved = new Map((inputs.data?.items ?? []).map((i) => [i.employee_id, i]));
  const allComponents = components.data?.items ?? [];
  const byCode = new Map(allComponents.map((c) => [c.code, c]));
  const oneTimeComponents = allComponents.filter((c) => c.recurring === false && c.active !== false && !WORKED_OUT_CODES.has(c.code));

  const value = (id: string): InputDraft => {
    const cur = edits[id];
    if (cur) return cur;
    const prev = saved.get(id);
    return {
      lop: String(prev?.lop_days ?? "0"),
      ot: String(prev?.overtime_hours ?? "0"),
      oneTime: (prev?.one_time ?? []).map((x) => ({ component_code: x.component_code, amount_minor: x.amount_minor, note: x.note ?? "" })),
    };
  };
  const valid = (v: string, max: number) => /^\d+(\.\d{1,2})?$/.test(v.trim()) && Number(v) <= max;
  const validOneTime = (x: OneTimeDraft) => Boolean(x.component_code) && x.amount_minor !== null && x.amount_minor > 0 && x.note.trim().length <= 500;
  const changed = Object.keys(edits);
  const allValid = changed.every((id) => valid(edits[id]!.lop, 31) && valid(edits[id]!.ot, 744) && edits[id]!.oneTime.every(validOneTime));
  const save = useMutation({
    mutationFn: () => api.put(`/payroll/runs/${run.id}/inputs`, {
      items: changed.map((id) => ({
        employee_id: id,
        lop_days: edits[id]!.lop.trim(),
        overtime_hours: edits[id]!.ot.trim(),
        one_time: edits[id]!.oneTime.map((x) => ({
          component_code: x.component_code,
          amount_minor: x.amount_minor!,
          note: x.note.trim() || null,
        })),
      })),
    }),
    onSuccess: () => { void queryClient.invalidateQueries({ queryKey: payrollKeys.all }); toast.success("Saved — recompute the run to apply"); onClose(); },
  });
  const errors = formErrors(save.error, []);
  const list = employees.data?.items ?? [];

  const updateRow = (id: string, patch: Partial<InputDraft>) => {
    const cur = value(id);
    setEdits((m) => ({ ...m, [id]: { ...cur, ...patch } }));
  };

  return (
    <Dialog open size="lg" onOpenChange={(o) => { if (!o && !save.isPending) onClose(); }} title="Attendance & one-time pay"
      description={`Days without pay, overtime hours and one-time items for ${fmtMonth(run.period_start)}. Only changed rows are saved.`}
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" disabled={changed.length === 0 || !allValid} loading={save.isPending} onClick={() => save.mutate()}>Save</Button></>}>
      <DataState loading={employees.isPending || inputs.isPending} error={employees.error ?? inputs.error} empty={list.length === 0}
        emptyState={<EmptyState title="No active employees" description="Add employees before entering attendance." />}>
        <div className="divide-y divide-line rounded-[10px] border border-line">
          {list.map((e) => {
            const v = value(e.id);
            return (
              <div key={e.id} className="space-y-3 p-3">
                <div className="flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
                  <div className="min-w-0">
                    <span className="text-sm font-medium text-ink">{e.full_name}</span>{" "}
                    <span className="code text-xs text-ink-3">{e.employee_code}</span>
                  </div>
                  <div className="flex flex-wrap items-end gap-2">
                    <label className="space-y-1 text-xs text-ink-2">
                      <span className="block">Days without pay</span>
                      <Input aria-label={`Loss-of-pay days for ${e.full_name}`} aria-invalid={!valid(v.lop, 31)}
                        className="num w-28 text-right" inputMode="decimal" value={v.lop}
                        onChange={(ev) => updateRow(e.id, { lop: ev.target.value })} />
                    </label>
                    <label className="space-y-1 text-xs text-ink-2">
                      <span className="block">Overtime hours</span>
                      <Input aria-label={`Overtime hours for ${e.full_name}`} aria-invalid={!valid(v.ot, 744)}
                        className="num w-28 text-right" inputMode="decimal" value={v.ot}
                        onChange={(ev) => updateRow(e.id, { ot: ev.target.value })} />
                    </label>
                    <Button variant="ghost" size="sm" icon={<Plus className="h-4 w-4" />}
                      disabled={components.isPending || oneTimeComponents.length === 0}
                      onClick={() => updateRow(e.id, {
                        oneTime: [...v.oneTime, { component_code: (oneTimeComponents.find((c) => c.code === "VARIABLE") ?? oneTimeComponents[0])?.code ?? "", amount_minor: null, note: "" }],
                      })}>
                      One-time item
                    </Button>
                  </div>
                </div>
                {v.oneTime.length > 0 && (
                  <div className="space-y-2 border-t border-line pt-2.5">
                    {v.oneTime.map((item, idx) => {
                      const setItem = (patch: Partial<OneTimeDraft>) => {
                        const next = v.oneTime.map((row, j) => (j === idx ? { ...row, ...patch } : row));
                        updateRow(e.id, { oneTime: next });
                      };
                      const extraOption = item.component_code && !oneTimeComponents.some((c) => c.code === item.component_code);
                      return (
                        <div key={idx} className="grid grid-cols-1 items-center gap-2 sm:grid-cols-[minmax(0,1.2fr)_130px_minmax(0,1fr)_auto]">
                          <Select aria-label={`One-time component for ${e.full_name} item ${idx + 1}`} value={item.component_code}
                            onChange={(ev) => setItem({ component_code: ev.target.value })}>
                            {extraOption && (
                              <option value={item.component_code}>{byCode.get(item.component_code)?.name ?? item.component_code}</option>
                            )}
                            {oneTimeComponents.map((c) => (
                              <option key={c.code} value={c.code}>{c.name} ({c.kind === "earning" ? "earning" : "deduction"})</option>
                            ))}
                          </Select>
                          <MoneyInput aria-label={`Amount for ${e.full_name} item ${idx + 1}`}
                            aria-invalid={item.amount_minor === null || item.amount_minor <= 0}
                            value={item.amount_minor}
                            onValueChange={(minor) => setItem({ amount_minor: minor })} />
                          <Input aria-label={`Note for ${e.full_name} item ${idx + 1}`} placeholder="Note (optional)" maxLength={500}
                            value={item.note} onChange={(ev) => setItem({ note: ev.target.value })} />
                          <Button variant="ghost" size="icon" aria-label={`Remove one-time item ${idx + 1} for ${e.full_name}`}
                            onClick={() => updateRow(e.id, { oneTime: v.oneTime.filter((_, j) => j !== idx) })}>
                            <Trash2 className="h-4 w-4 text-ink-3" />
                          </Button>
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      </DataState>
      <FormError message={errors.general} className="mt-3" />
    </Dialog>
  );
}

function PayDialog({ run, onClose }: { run: Run; onClose: () => void }) {
  const sync = useLedgerSync();
  const [paidOn, setPaidOn] = useState(todayIST());
  const [bank, setBank] = useState("");
  const pay = useMutation({
    mutationFn: () => api.post<Run>(`/payroll/runs/${run.id}/pay`, { paid_on: paidOn, ...(bank ? { bank_account: bank } : {}) }),
    onSuccess: () => { sync(payrollKeys.all); toast.success("Marked paid — payment posted"); onClose(); },
  });
  const errors = formErrors(pay.error, ["paid_on", "bank_account"]);
  return (
    <Dialog open onOpenChange={(o) => { if (!o && !pay.isPending) onClose(); }} title="Mark salaries as paid"
      description="Record that the bank has paid out the net salaries. Posts Salaries payable Dr / Bank Cr."
      footer={<><LockHint className="mr-auto" /><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" disabled={!paidOn} loading={pay.isPending} onClick={() => pay.mutate()}>Mark paid</Button></>}>
      <div className="space-y-3">
        <div className="flex justify-between rounded-[10px] bg-surface-2 px-3 py-2 text-sm"><span className="text-ink-3">Net pay</span><Money value={run.net_minor} /></div>
        <Field label="Paid on" error={errors.fields.paid_on}>{(p) => <Input {...p} type="date" value={paidOn} max={todayIST()} onChange={(e) => setPaidOn(e.target.value)} />}</Field>
        <Field label="Paid from" hint="Leave blank for the primary bank account." error={errors.fields.bank_account}>
          {(p) => <AccountSelect {...p} value={bank} onChange={(e) => setBank(e.target.value)} filter={(a) => a.type === "asset" && a.is_cash} placeholder="Primary bank account" />}
        </Field>
        <FormError message={errors.general} />
      </div>
    </Dialog>
  );
}

function CancelRunDialog({ run, onClose }: { run: Run; onClose: () => void }) {
  const sync = useLedgerSync();
  const [reason, setReason] = useState("");
  const cancel = useMutation({
    mutationFn: () => api.post<Run>(`/payroll/runs/${run.id}/cancel`, { reason: reason.trim() }),
    onSuccess: () => { sync(payrollKeys.all); toast.success("Run cancelled"); onClose(); },
  });
  return (
    <ConfirmDialog open onOpenChange={(o) => { if (!o) onClose(); }} title={`Cancel ${runTitle(run)}?`}
      description="The run and its provisional payslips are discarded. Nothing has been posted, so nothing is reversed."
      confirmLabel="Cancel run" busy={cancel.isPending} error={cancel.error ? errorMessage(cancel.error) : null}
      onConfirm={() => { if (reason.trim().length >= 3) cancel.mutate(); }}>
      <Field label="Reason" hint="At least 3 characters.">{(p) => <Textarea {...p} rows={2} value={reason} maxLength={1000} onChange={(e) => setReason(e.target.value)} autoFocus />}</Field>
    </ConfirmDialog>
  );
}

export function NewRunDialog({ onClose, onCreated }: { onClose: () => void; onCreated: (id: string) => void }) {
  const queryClient = useQueryClient();
  const [month, setMonth] = useState(() => todayIST().slice(0, 7));
  const [kind, setKind] = useState<"regular" | "off_cycle">("regular");
  const [payDate, setPayDate] = useState("");
  const [title, setTitle] = useState("");
  const create = useMutation({
    mutationFn: () => api.post<Run>("/payroll/runs", { period: `${month}-01`, kind, pay_date: payDate || null, title: title.trim() || null }),
    onSuccess: (r) => { void queryClient.invalidateQueries({ queryKey: payrollKeys.all }); toast.success("Run created"); onCreated(r.id); },
  });
  const errors = formErrors(create.error, ["period", "kind", "pay_date", "title"]);
  return (
    <Dialog open onOpenChange={(o) => { if (!o && !create.isPending) onClose(); }} title="New payroll run"
      description="Creates a draft for the month. Compute it to see every payslip before anything is approved."
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" disabled={!/^\d{4}-\d{2}$/.test(month)} loading={create.isPending} onClick={() => create.mutate()}>Create run</Button></>}>
      <div className="space-y-3">
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Month" error={errors.fields.period}>{(p) => <Input {...p} type="month" value={month} onChange={(e) => setMonth(e.target.value)} />}</Field>
          <Field label="Kind" error={errors.fields.kind} hint={kind === "off_cycle" ? "Bonuses or one-time payments outside the monthly run." : undefined}>
            {(p) => <Select {...p} value={kind} onChange={(e) => setKind(e.target.value as "regular" | "off_cycle")}><option value="regular">Regular monthly</option><option value="off_cycle">Off-cycle</option></Select>}
          </Field>
          <Field label="Pay date" optional error={errors.fields.pay_date} hint="Defaults to the last day of the month.">{(p) => <Input {...p} type="date" value={payDate} onChange={(e) => setPayDate(e.target.value)} />}</Field>
          <Field label="Title" optional error={errors.fields.title}>{(p) => <Input {...p} value={title} maxLength={120} onChange={(e) => setTitle(e.target.value)} placeholder="Diwali bonus" />}</Field>
        </div>
        <FormError message={errors.general} />
      </div>
    </Dialog>
  );
}
