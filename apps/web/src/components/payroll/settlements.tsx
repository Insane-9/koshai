"use client";

import { keepPreviousData, useMutation, useQuery } from "@tanstack/react-query";
import {
  Calculator, CheckCircle2, PauseCircle, Pencil, PlayCircle, Plus, Send, Trash2, UserMinus, XCircle,
} from "lucide-react";
import { useState, type ReactNode } from "react";
import { toast } from "sonner";
import { AccountSelect } from "@/components/account-select";
import { UnverifiedBadge, useLedgerSync } from "@/components/control/shared";
import { EntrySheet } from "@/components/ledger/entry-sheet";
import { Fact, FormError, LockHint } from "@/components/org/shared";
import { formErrors } from "@/components/org/types";
import { Button } from "@/components/ui/button";
import { Badge, Callout, Card, EmptyState, StatusBadge } from "@/components/ui/card";
import { ConfirmDialog } from "@/components/ui/confirm";
import { Checkbox, Field, Input, MoneyInput, Select, Textarea } from "@/components/ui/input";
import { Dialog, Sheet } from "@/components/ui/overlay";
import { DataState, Money, Pagination, Table, Td, Th, THead, Tr } from "@/components/ui/table";
import { api, errorMessage, type Page as Paged } from "@/lib/api";
import { fmtDate, titleCase, todayIST } from "@/lib/format";
import { factText } from "@/lib/plain-facts";
import { useSession } from "@/lib/session";
import { Citations, PayslipSheet } from "./payslip";
import {
  EXIT_REASON_LABEL, payrollKeys, SETTLEMENT_STATUS_LABEL, type Employee, type ExitReason, type FnfInput,
  type MinimumWageCheck, type PayComponent, type PayrollWarning, type PayslipAdjustment, type PayslipLine,
  type RuleRef, type RunTotals, type Settlement, type SettlementGratuity, type SettlementPreview, type SettlementStatus,
} from "./types";

const LIMIT = 50;
const STATUSES: SettlementStatus[] = ["computed", "submitted", "approved", "paid", "cancelled"];
const EXIT_REASONS: ExitReason[] = ["resignation", "termination", "retirement", "death", "disablement", "contract_end"];
/** Worked out from the days above, so adding them by hand would count them twice. */
const WORKED_OUT_CODES = new Set(["GRATUITY", "LEAVE_ENCASHMENT", "NOTICE_PAY", "NOTICE_RECOVERY"]);

const GRATUITY_BASIS_LABEL: Record<string, string> = {
  continuous_service: "Completed the required years of continuous service",
  final_year_rounding: "Completed the final part-year threshold",
  service_requirement_waived: "Service requirement waived for this exit reason",
  fixed_term_pro_rata: "Fixed-term pro-rata eligibility",
  fixed_term: "Fixed-term eligibility",
  insufficient_service: "Service is shorter than the required minimum",
  employment_type_not_covered: "Employment type is not covered by gratuity rules",
  exit_reason_not_qualifying: "This exit reason does not qualify for gratuity",
  not_covered_by_policy: "Employment type is not covered by gratuity rules",
};

const isValidDays = (raw: string, allowBlank = false) => {
  const trimmed = raw.trim();
  if (trimmed === "") return allowBlank;
  return /^\d+(\.\d{1,2})?$/.test(trimmed) && Number(trimmed) <= 366;
};

const formatDaysInput = (val: string | number | undefined) => {
  if (val === undefined || val === null || val === "") return "0";
  const num = Number(val);
  return Number.isFinite(num) ? String(num) : String(val);
};

/* ------------------------------------ list ----------------------------------- */

export function SettlementsTab({ openId, onOpen, onCreate }: { openId: string | null; onOpen: (id: string | null) => void; onCreate: (() => void) | null }) {
  const [status, setStatus] = useState("");
  const [offset, setOffset] = useState(0);
  const list = useQuery({
    queryKey: payrollKeys.settlements(status, offset),
    queryFn: () => api.get<Paged<Settlement>>("/payroll/fnf", { status, limit: LIMIT, offset }),
    placeholderData: keepPreviousData,
  });
  const rows = list.data?.items ?? [];
  return (
    <>
      <Card>
        <div className="flex flex-wrap items-center gap-2 border-b border-line px-5 py-3">
          <Select aria-label="Filter by status" className="w-48" value={status} onChange={(e) => { setStatus(e.target.value); setOffset(0); }}>
            <option value="">All statuses</option>
            {STATUSES.map((s) => <option key={s} value={s}>{SETTLEMENT_STATUS_LABEL[s]}</option>)}
          </Select>
        </div>
        <DataState loading={list.isPending} error={list.error} onRetry={() => list.refetch()} empty={rows.length === 0}
          emptyState={<EmptyState icon={<UserMinus className="h-6 w-6" />} title={status ? "No settlements with this status" : "No leaving settlements yet"}
            description="When an employee leaves, work out their final pay, leave encashment, gratuity and recoveries here before posting and paying."
            action={onCreate && !status ? <Button variant="primary" icon={<Plus className="h-4 w-4" />} onClick={onCreate}>Settle a leaver</Button> : undefined} />}>
          <Table>
            <THead><tr><Th>Employee</Th><Th>Last working day</Th><Th>Reason</Th><Th num>Net</Th><Th>Status</Th></tr></THead>
            <tbody>
              {rows.map((s) => (
                <Tr key={s.id} interactive onClick={() => onOpen(s.id)} aria-label={`Open settlement for ${s.full_name ?? s.employee_code ?? "employee"}`}>
                  <Td>
                    <span className="font-medium text-ink">{s.full_name ?? "—"}</span>{" "}
                    {s.employee_code && <span className="code text-xs text-ink-3">{s.employee_code}</span>}
                  </Td>
                  <Td>{fmtDate(s.last_working_day)}</Td>
                  <Td muted>{EXIT_REASON_LABEL[s.exit_reason] ?? titleCase(s.exit_reason)}</Td>
                  <Td num>
                    <Money value={s.net_minor} />
                    {s.recoverable_minor > 0 && <span className="block text-xs text-warn">Recover <Money value={s.recoverable_minor} /></span>}
                  </Td>
                  <Td>
                    <div className="flex flex-wrap items-center gap-1.5">
                      <StatusBadge status={s.status} />
                      {s.on_hold && <Badge tone="warn" dot>On hold</Badge>}
                    </div>
                  </Td>
                </Tr>
              ))}
            </tbody>
          </Table>
          <Pagination total={list.data?.total ?? 0} limit={LIMIT} offset={offset} onChange={setOffset} />
        </DataState>
      </Card>
      <SettlementSheet settlementId={openId} onClose={() => onOpen(null)} />
    </>
  );
}

/* ---------------------------------- breakdown -------------------------------- */

function Lines({ title, lines, total, extra }: { title: string; lines: PayslipLine[]; total?: number; extra?: (l: PayslipLine) => ReactNode }) {
  if (lines.length === 0) return null;
  return (
    <section>
      <h3 className="eyebrow mb-1.5">{title}</h3>
      <dl className="divide-y divide-line/70 rounded-[10px] border border-line text-sm">
        {lines.map((l, i) => (
          <div key={`${l.code}-${i}`} className="flex items-start justify-between gap-4 px-3 py-2">
            <dt className="min-w-0 text-ink-2">{l.label}{extra?.(l)}</dt>
            <dd className="shrink-0"><Money value={l.amount_minor} /></dd>
          </div>
        ))}
        {total !== undefined && (
          <div className="flex justify-between gap-4 bg-surface-2/60 px-3 py-2 font-medium"><dt>Total</dt><dd><Money value={total} /></dd></div>
        )}
      </dl>
    </section>
  );
}

function warningText(w: string | PayrollWarning): string {
  return typeof w === "string" ? w : w.message ?? factText("warning", w).text;
}

interface BreakdownProps {
  totals: Pick<RunTotals, "gross_minor" | "total_earnings_minor" | "total_deductions_minor" | "net_minor"> | null | undefined;
  earnings: PayslipLine[] | null | undefined;
  deductions: PayslipLine[] | null | undefined;
  employerContributions: PayslipLine[] | null | undefined;
  adjustments?: PayslipAdjustment[] | null | undefined;
  gratuity: SettlementGratuity | null | undefined;
  recoverableMinor: number;
  minimumWageCheck: MinimumWageCheck | null | undefined;
  warnings: (string | PayrollWarning)[] | null | undefined;
  citations: RuleRef[] | null | undefined;
  forfeitureReason?: string | null;
}

function SettlementBreakdown({
  totals, earnings, deductions, employerContributions, adjustments, gratuity, recoverableMinor,
  minimumWageCheck, warnings, citations, forfeitureReason,
}: BreakdownProps) {
  const warningList = warnings ?? [];
  const adjList = adjustments ?? [];
  return (
    <div className="space-y-5">
      {minimumWageCheck && !minimumWageCheck.ok && (
        <Callout tone="neg" title="Below minimum-wage reference">
          Monthly gross pay (<Money value={minimumWageCheck.monthly_gross_rate_minor} />) is below the state reference (<Money value={minimumWageCheck.reference_monthly_minor} />) by <Money value={minimumWageCheck.shortfall_minor} />. Revise the employee&apos;s salary before submitting.
        </Callout>
      )}
      {recoverableMinor > 0 && (
        <Callout tone="warn" title="Recoverable from employee">
          Deductions were higher than earnings by <Money value={recoverableMinor} />. Net payable stays at ₹0.00; recover the remaining balance separately.
        </Callout>
      )}
      {warningList.length > 0 && (
        <Callout tone="warn" title="Check before submitting">
          <ul className="list-disc space-y-0.5 pl-4">{warningList.map((w, i) => <li key={i}>{warningText(w)}</li>)}</ul>
        </Callout>
      )}

      {totals && (
        <dl className="grid grid-cols-2 gap-4 rounded-[12px] border border-line p-4 sm:grid-cols-4">
          <Fact label="Gross pay"><Money value={totals.gross_minor} /></Fact>
          <Fact label="Total earnings"><Money value={totals.total_earnings_minor} /></Fact>
          <Fact label="Deductions"><Money value={totals.total_deductions_minor} /></Fact>
          <Fact label="Net payable"><Money value={totals.net_minor} className="font-semibold" /></Fact>
          <Fact label="Recoverable amount" className="col-span-2 sm:col-span-4"><Money value={recoverableMinor} /></Fact>
        </dl>
      )}

      <Lines title="Earnings" lines={earnings ?? []} total={totals?.total_earnings_minor} />
      <Lines title="Deductions" lines={deductions ?? []} total={totals?.total_deductions_minor}
        extra={(l) => (l.shortfall_minor ? <span className="block text-xs text-warn">Short by <Money value={l.shortfall_minor} /> — recoverable separately</span> : l.statutory ? <span className="ml-1.5 text-xs text-ink-3">statutory</span> : null)} />

      {adjList.length > 0 && (
        <section>
          <h3 className="eyebrow mb-1.5">Adjustments</h3>
          <ul className="divide-y divide-line/70 rounded-[10px] border border-line text-sm">
            {adjList.map((a, i) => (
              <li key={`${a.code}-${i}`} className="flex items-start justify-between gap-4 px-3 py-2">
                <span className="min-w-0 text-ink-2">
                  {a.label}
                  <span className="block text-xs text-ink-3">{a.kind === "deduction" ? "Deduction" : "Earning"} · from {a.provider.replace(/_/g, " ")}</span>
                  {a.carried_forward_minor > 0 && <span className="block text-xs text-warn">Asked <Money value={a.requested_minor} />; <Money value={a.carried_forward_minor} /> unrecovered</span>}
                </span>
                <Money value={a.applied_minor} className="shrink-0" />
              </li>
            ))}
          </ul>
        </section>
      )}

      {gratuity && (
        <section>
          <h3 className="eyebrow mb-1.5">Gratuity</h3>
          <dl className="grid grid-cols-2 gap-4 rounded-[10px] border border-line p-3.5 text-sm">
            <Fact label="Amount"><Money value={gratuity.amount_minor} /></Fact>
            <Fact label="Eligibility">
              {gratuity.forfeited ? "Withheld" : gratuity.eligible ? "Eligible" : "Not eligible"}
            </Fact>
            {gratuity.basis && (
              <Fact label="Reason" className="col-span-2">{GRATUITY_BASIS_LABEL[gratuity.basis] ?? titleCase(gratuity.basis)}</Fact>
            )}
            {gratuity.forfeited && forfeitureReason && (
              <Fact label="Withholding reason" className="col-span-2">{forfeitureReason}</Fact>
            )}
            {gratuity.service && (
              <Fact label="Length of service">
                {gratuity.service.completed_years}y {gratuity.service.completed_months % 12}m ({gratuity.service.total_days} days)
              </Fact>
            )}
            {gratuity.eligible && gratuity.years_for_amount && (
              <Fact label="Years counted">{gratuity.years_for_amount}</Fact>
            )}
            {gratuity.monthly_wages_minor !== undefined && gratuity.monthly_wages_minor > 0 && (
              <Fact label="Monthly wages used"><Money value={gratuity.monthly_wages_minor} /></Fact>
            )}
            {gratuity.capped_at_ceiling && gratuity.ceiling_minor !== undefined && (
              <Fact label="Ceiling applied" className="col-span-2">Capped at <Money value={gratuity.ceiling_minor} /></Fact>
            )}
          </dl>
        </section>
      )}

      <Lines title="Employer contributions (not deducted from pay)" lines={employerContributions ?? []} />
      <Citations rules={citations ?? []} />
    </div>
  );
}

/* ------------------------------------ detail ---------------------------------- */

type SheetDialog = "edit" | "hold" | "release" | "pay" | "cancel" | null;

function SettlementSheet({ settlementId, onClose }: { settlementId: string | null; onClose: () => void }) {
  const { can, session } = useSession();
  const sync = useLedgerSync();
  const manage = can("payroll.run.manage") && session?.role !== "auditor";
  const [dialog, setDialog] = useState<SheetDialog>(null);
  const [entry, setEntry] = useState<string | null>(null);
  const [payslip, setPayslip] = useState<string | null>(null);

  const detail = useQuery({
    queryKey: payrollKeys.settlement(settlementId),
    queryFn: () => api.get<Settlement>(`/payroll/fnf/${settlementId}`),
    enabled: Boolean(settlementId),
  });
  const s = detail.data;

  const submit = useMutation({
    mutationFn: () => api.post<Settlement>(`/payroll/fnf/${settlementId}/submit`),
    onSuccess: (res) => {
      sync(payrollKeys.all);
      toast.success(res.status === "approved" ? "Approved and posted to the books" : "Sent for approval — a second person must approve");
    },
    onError: (e) => toast.error(errorMessage(e)),
  });

  const name = s?.employee?.full_name ?? s?.full_name;
  const code = s?.employee?.employee_code ?? s?.employee_code;
  const canHold = s && ["computed", "submitted", "approved"].includes(s.status);
  const canCancel = s && (s.status === "computed" || s.status === "submitted");

  return (
    <>
      <Sheet open={Boolean(settlementId)} onOpenChange={(o) => { if (!o) onClose(); }} width="xl"
        title={name ? `Settlement — ${name}` : "Leaving settlement"}
        description={s ? `${code ? `${code} · ` : ""}Last working day ${fmtDate(s.last_working_day)} · ${EXIT_REASON_LABEL[s.exit_reason] ?? titleCase(s.exit_reason)}` : undefined}
        footer={s && manage && (
          <div className="flex w-full flex-wrap items-center justify-end gap-2">
            {canCancel && <Button variant="ghost" icon={<XCircle className="h-4 w-4" />} onClick={() => setDialog("cancel")}>Cancel settlement</Button>}
            {canHold && !s.on_hold && <Button variant="ghost" icon={<PauseCircle className="h-4 w-4" />} onClick={() => setDialog("hold")}>Put on hold</Button>}
            {canHold && s.on_hold && <Button icon={<PlayCircle className="h-4 w-4" />} onClick={() => setDialog("release")}>Release hold</Button>}
            {s.status === "computed" && (
              <>
                <Button icon={<Pencil className="h-4 w-4" />} onClick={() => setDialog("edit")}>Change inputs</Button>
                <Button variant="primary" icon={<Send className="h-4 w-4" />} loading={submit.isPending}
                  disabled={s.on_hold || s.minimum_wage_check?.ok === false}
                  title={s.on_hold ? "Release the hold before submitting" : undefined}
                  onClick={() => submit.mutate()}>
                  Submit for approval
                </Button>
              </>
            )}
            {s.status === "approved" && (
              <Button variant="primary" icon={<CheckCircle2 className="h-4 w-4" />} disabled={s.on_hold}
                title={s.on_hold ? "Release the hold before paying" : undefined}
                onClick={() => setDialog("pay")}>
                Mark paid
              </Button>
            )}
          </div>
        )}>
        <DataState loading={detail.isPending} error={detail.error} onRetry={() => detail.refetch()} empty={!s} emptyState={null}>
          {s && (
            <div className="space-y-6">
              <div className="flex flex-wrap items-center gap-2">
                <StatusBadge status={s.status} />
                {s.on_hold && <Badge tone="warn" dot>On hold</Badge>}
                {s.unverified_rules ? <UnverifiedBadge /> : <Badge tone="pos">Every rule confirmed by your CA</Badge>}
              </div>

              {s.on_hold && (
                <Callout tone="warn" title="Settlement on hold">
                  {s.hold_reason || "Held pending a dispute. Release the hold before it can move forward."}
                </Callout>
              )}
              {s.status === "computed" && !s.on_hold && (
                <Callout tone="info">Review the figures below before submitting. Nothing is posted until the settlement is approved.</Callout>
              )}
              {s.status === "submitted" && (
                <Callout tone="warn" title="Awaiting approval">This employee&apos;s salary and bank details are locked until the settlement is approved or sent back.</Callout>
              )}
              {s.status === "approved" && !s.on_hold && (
                <Callout tone="info" title="Approved and posted">The settlement journal is in the books. Mark it paid once the bank transfer goes out.</Callout>
              )}
              {s.status === "paid" && (
                <Callout tone="pos" title="Paid">Paid on {fmtDate(s.paid_at)}. The employee is now marked as exited.</Callout>
              )}
              {s.status === "cancelled" && (
                <Callout tone="neutral" title="Cancelled">Cancelled on {fmtDate(s.cancelled_at)}. Nothing was posted to the books.</Callout>
              )}

              <dl className="grid grid-cols-2 gap-4">
                <Fact label="Employee">{name ?? "—"}{code ? ` (${code})` : ""}</Fact>
                <Fact label="Employment type">{s.employee?.employment_type ? titleCase(s.employee.employment_type.replace(/_/g, " ")) : "—"}</Fact>
                <Fact label="Joined">{fmtDate(s.employee?.joining_date)}</Fact>
                <Fact label="Last working day">{fmtDate(s.last_working_day)}</Fact>
                <Fact label="Reason for leaving">{EXIT_REASON_LABEL[s.exit_reason] ?? titleCase(s.exit_reason)}</Fact>
                <Fact label="Paid days">
                  {s.attendance
                    ? `${s.attendance.paid_days} of ${s.attendance.days_in_month}${Number(s.attendance.lop_days) > 0 ? ` (${s.attendance.lop_days} without pay)` : ""}`
                    : "—"}
                </Fact>
                {Number(s.inputs?.leave_encashment_days ?? 0) > 0 && (
                  <Fact label="Leave encashed">{s.inputs!.leave_encashment_days} days</Fact>
                )}
                {Number(s.inputs?.notice_pay_days ?? 0) > 0 && (
                  <Fact label="Notice paid in lieu">{s.inputs!.notice_pay_days} days</Fact>
                )}
                {Number(s.inputs?.notice_recovery_days ?? 0) > 0 && (
                  <Fact label="Notice recovered">{s.inputs!.notice_recovery_days} days</Fact>
                )}
              </dl>

              <SettlementBreakdown
                totals={s.totals ?? { gross_minor: s.gross_minor, total_earnings_minor: s.total_earnings_minor, total_deductions_minor: s.total_deductions_minor, net_minor: s.net_minor }}
                earnings={s.earnings}
                deductions={s.deductions}
                employerContributions={s.employer_contributions}
                adjustments={s.adjustments}
                gratuity={s.gratuity}
                recoverableMinor={s.recoverable_minor}
                minimumWageCheck={s.minimum_wage_check}
                warnings={s.warnings}
                citations={s.citations}
                forfeitureReason={s.inputs?.forfeiture_reason}
              />

              {(s.journal_entry_id || s.payment_entry_id || s.payslip_id) && (
                <div className="flex flex-wrap gap-2">
                  {s.journal_entry_id && <Button size="sm" variant="ghost" onClick={() => setEntry(s.journal_entry_id)}>View settlement journal</Button>}
                  {s.payment_entry_id && <Button size="sm" variant="ghost" onClick={() => setEntry(s.payment_entry_id)}>View payment entry</Button>}
                  {s.payslip_id && <Button size="sm" variant="ghost" onClick={() => setPayslip(s.payslip_id!)}>View final payslip</Button>}
                </div>
              )}

              {manage && (s.status === "computed" || s.status === "approved" || s.on_hold) && (
                <LockHint>Submitting, releasing a hold and paying ask for your authenticator code</LockHint>
              )}
            </div>
          )}
        </DataState>
      </Sheet>
      {s && dialog === "edit" && <SettlementFormDialog settlement={s} onClose={() => setDialog(null)} onSaved={() => setDialog(null)} />}
      {s && dialog === "hold" && <HoldDialog settlement={s} mode="hold" onClose={() => setDialog(null)} />}
      {s && dialog === "release" && <HoldDialog settlement={s} mode="release" onClose={() => setDialog(null)} />}
      {s && dialog === "pay" && <PaySettlementDialog settlement={s} onClose={() => setDialog(null)} />}
      {s && dialog === "cancel" && <CancelSettlementDialog settlement={s} onClose={() => setDialog(null)} />}
      <PayslipSheet payslipId={payslip} onClose={() => setPayslip(null)} />
      <EntrySheet entryId={entry} onClose={() => setEntry(null)} onNavigate={setEntry} />
    </>
  );
}

/* ----------------------------------- dialogs ---------------------------------- */

function HoldDialog({ settlement, mode, onClose }: { settlement: Settlement; mode: "hold" | "release"; onClose: () => void }) {
  const sync = useLedgerSync();
  const [reason, setReason] = useState("");
  const [tooShort, setTooShort] = useState(false);
  const run = useMutation({
    mutationFn: () => api.post<Settlement>(`/payroll/fnf/${settlement.id}/${mode}`, { reason: reason.trim() }),
    onSuccess: () => {
      sync(payrollKeys.all);
      toast.success(mode === "hold" ? "Settlement placed on hold" : "Hold released");
      onClose();
    },
  });
  const isHold = mode === "hold";
  const name = settlement.employee?.full_name ?? settlement.full_name ?? "this employee";
  return (
    <ConfirmDialog open onOpenChange={(o) => { if (!o) onClose(); }}
      title={isHold ? `Put ${name}’s settlement on hold?` : `Release the hold for ${name}?`}
      description={isHold
        ? "While held, the settlement cannot be submitted, approved or paid. Release the hold once the dispute is resolved."
        : "Allows the settlement to move forward again. Kept in the audit trail."}
      confirmLabel={isHold ? "Put on hold" : "Release hold"}
      tone="primary"
      busy={run.isPending}
      error={run.error ? errorMessage(run.error) : null}
      onConfirm={() => { if (reason.trim().length >= 3) run.mutate(); else setTooShort(true); }}>
      <div className="space-y-3">
        {!isHold && settlement.hold_reason && (
          <p className="rounded-[10px] bg-surface-2 px-3 py-2 text-xs text-ink-2">Held because: {settlement.hold_reason}</p>
        )}
        <Field label="Reason" hint="At least 3 characters. Kept in the audit trail."
          error={tooShort && reason.trim().length < 3 ? "Give a reason of at least 3 characters." : null}>
          {(p) => <Textarea {...p} rows={2} value={reason} maxLength={1000} onChange={(e) => setReason(e.target.value)} autoFocus />}
        </Field>
        {!isHold && <LockHint />}
      </div>
    </ConfirmDialog>
  );
}

function PaySettlementDialog({ settlement, onClose }: { settlement: Settlement; onClose: () => void }) {
  const sync = useLedgerSync();
  const [paidOn, setPaidOn] = useState(todayIST());
  const [bank, setBank] = useState("");
  const pay = useMutation({
    mutationFn: () => api.post<Settlement>(`/payroll/fnf/${settlement.id}/pay`, { paid_on: paidOn, ...(bank ? { bank_account: bank } : {}) }),
    onSuccess: () => { sync(payrollKeys.all); toast.success(settlement.net_minor > 0 ? "Marked paid and posted to the books" : "Settlement closed. There was nothing to pay"); onClose(); },
  });
  const errors = formErrors(pay.error, ["paid_on", "bank_account"]);
  return (
    <Dialog open onOpenChange={(o) => { if (!o && !pay.isPending) onClose(); }} title="Mark settlement as paid"
      description="Record that the bank transfer was sent. Posts Salaries payable Dr / Bank Cr and marks the employee exited."
      footer={<div className="flex w-full flex-wrap items-center justify-end gap-2"><LockHint className="mr-auto" /><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" disabled={!paidOn} loading={pay.isPending} onClick={() => pay.mutate()}>Mark paid</Button></div>}>
      <div className="space-y-3">
        <div className="flex justify-between rounded-[10px] bg-surface-2 px-3 py-2 text-sm"><span className="text-ink-3">Net payable</span><Money value={settlement.net_minor} /></div>
        <Field label="Paid on" error={errors.fields.paid_on}>{(p) => <Input {...p} type="date" value={paidOn} max={todayIST()} onChange={(e) => setPaidOn(e.target.value)} />}</Field>
        <Field label="Paid from" hint="Leave blank for the primary bank account." error={errors.fields.bank_account}>
          {(p) => <AccountSelect {...p} value={bank} onChange={(e) => setBank(e.target.value)} filter={(a) => a.type === "asset" && a.is_cash} placeholder="Primary bank account" />}
        </Field>
        <FormError message={errors.general} />
      </div>
    </Dialog>
  );
}

function CancelSettlementDialog({ settlement, onClose }: { settlement: Settlement; onClose: () => void }) {
  const sync = useLedgerSync();
  const [reason, setReason] = useState("");
  const [tooShort, setTooShort] = useState(false);
  const cancel = useMutation({
    mutationFn: () => api.post<Settlement>(`/payroll/fnf/${settlement.id}/cancel`, { reason: reason.trim() }),
    onSuccess: () => { sync(payrollKeys.all); toast.success("Settlement cancelled"); onClose(); },
  });
  const name = settlement.employee?.full_name ?? settlement.full_name ?? "this employee";
  return (
    <ConfirmDialog open onOpenChange={(o) => { if (!o) onClose(); }} title={`Cancel settlement for ${name}?`}
      description="The settlement is discarded and the employee stays on payroll. Nothing was posted, so nothing is reversed."
      confirmLabel="Cancel settlement" busy={cancel.isPending} error={cancel.error ? errorMessage(cancel.error) : null}
      onConfirm={() => { if (reason.trim().length >= 3) cancel.mutate(); else setTooShort(true); }}>
      <Field label="Reason" hint="At least 3 characters." error={tooShort && reason.trim().length < 3 ? "Give a reason of at least 3 characters." : null}>
        {(p) => <Textarea {...p} rows={2} value={reason} maxLength={1000} onChange={(e) => setReason(e.target.value)} autoFocus />}
      </Field>
    </ConfirmDialog>
  );
}

/* ----------------------------- create / edit form ----------------------------- */

interface OneTimeDraft { key: number; component_code: string; amount_minor: number | null; note: string }
type NoticeMode = "none" | "pay" | "recover";

function initialNoticeMode(inputs: FnfInput | undefined): NoticeMode {
  if (!inputs) return "none";
  if (Number(inputs.notice_pay_days ?? 0) > 0) return "pay";
  if (Number(inputs.notice_recovery_days ?? 0) > 0) return "recover";
  return "none";
}

function SettlementFormDialog({ settlement, onClose, onSaved }: { settlement?: Settlement; onClose: () => void; onSaved: (id: string) => void }) {
  const sync = useLedgerSync();
  const isEdit = Boolean(settlement);
  const existing = settlement?.inputs;

  const [employeeId, setEmployeeId] = useState(settlement?.employee_id ?? "");
  const [lastWorkingDay, setLastWorkingDay] = useState(settlement?.last_working_day ?? todayIST());
  const [exitReason, setExitReason] = useState<ExitReason>(settlement?.exit_reason ?? "resignation");
  const [lopDays, setLopDays] = useState(() => formatDaysInput(existing?.lop_days));
  const [leaveDays, setLeaveDays] = useState(() => formatDaysInput(existing?.leave_encashment_days));
  const [noticeMode, setNoticeMode] = useState<NoticeMode>(() => initialNoticeMode(existing));
  const [noticeDays, setNoticeDays] = useState(() => {
    const mode = initialNoticeMode(existing);
    if (mode === "pay") return formatDaysInput(existing?.notice_pay_days);
    if (mode === "recover") return formatDaysInput(existing?.notice_recovery_days);
    return "";
  });
  const [gratuityForfeited, setGratuityForfeited] = useState(Boolean(existing?.gratuity_forfeited));
  const [forfeitureReason, setForfeitureReason] = useState(existing?.forfeiture_reason ?? "");
  const [oneTime, setOneTime] = useState<OneTimeDraft[]>(() =>
    (existing?.one_time ?? []).map((item, i) => ({
      key: i + 1, component_code: item.component_code, amount_minor: item.amount_minor, note: item.note ?? "",
    })),
  );
  const [nextKey, setNextKey] = useState((existing?.one_time?.length ?? 0) + 1);
  const [previewResult, setPreviewResult] = useState<SettlementPreview | null>(null);
  const [previewStale, setPreviewStale] = useState(false);

  const employees = useQuery({
    queryKey: ["payroll", "employees", "picker"],
    queryFn: () => api.get<Paged<Employee>>("/payroll/employees", { status: "active", limit: 200 }),
    enabled: !isEdit,
    staleTime: 60_000,
  });
  const components = useQuery({
    queryKey: payrollKeys.components,
    queryFn: () => api.get<Paged<PayComponent>>("/payroll/components"),
    staleTime: 60_000,
  });

  const oneTimeComponents = (components.data?.items ?? []).filter(
    (c) => c.active !== false && c.recurring === false && !WORKED_OUT_CODES.has(c.code),
  );
  const additions = oneTimeComponents.filter((c) => c.kind === "earning");
  const deductions = oneTimeComponents.filter((c) => c.kind === "deduction");

  const markDirty = () => {
    if (previewResult) setPreviewStale(true);
  };

  const buildPayload = (): FnfInput => ({
    employee_id: employeeId,
    last_working_day: lastWorkingDay,
    exit_reason: exitReason,
    lop_days: lopDays.trim() || "0",
    leave_encashment_days: leaveDays.trim() || "0",
    leave_exempt_minor: existing?.leave_exempt_minor ?? 0,
    notice_pay_days: noticeMode === "pay" ? (noticeDays.trim() || "0") : "0",
    notice_recovery_days: noticeMode === "recover" ? (noticeDays.trim() || "0") : "0",
    gratuity_forfeited: gratuityForfeited,
    forfeiture_reason: gratuityForfeited ? forfeitureReason.trim() : null,
    one_time: oneTime.map((item) => ({
      component_code: item.component_code,
      amount_minor: item.amount_minor ?? 0,
      note: item.note.trim() || null,
    })),
  });

  const preview = useMutation({
    mutationFn: () => api.post<SettlementPreview>("/payroll/fnf/preview", buildPayload()),
    onSuccess: (res) => {
      setPreviewResult(res);
      setPreviewStale(false);
    },
  });

  const save = useMutation({
    mutationFn: () => isEdit
      ? api.put<Settlement>(`/payroll/fnf/${settlement!.id}`, buildPayload())
      : api.post<Settlement>("/payroll/fnf", buildPayload()),
    onSuccess: (res) => {
      sync(payrollKeys.all);
      toast.success(isEdit ? "Settlement updated" : "Settlement saved");
      onSaved(res.id);
    },
  });

  const activeError = save.error ?? preview.error;
  const knownFields = [
    "employee_id", "last_working_day", "exit_reason", "lop_days", "leave_encashment_days",
    "notice_pay_days", "notice_recovery_days", "gratuity_forfeited", "forfeiture_reason",
  ];
  const errors = formErrors(activeError, knownFields);

  const valid = Boolean(
    employeeId && lastWorkingDay && exitReason
    && isValidDays(lopDays, true) && isValidDays(leaveDays, true)
    && (noticeMode === "none" || (isValidDays(noticeDays, false) && Number(noticeDays) > 0))
    && (!gratuityForfeited || forfeitureReason.trim().length > 0)
    && oneTime.every((item) => item.component_code && item.amount_minor !== null && item.amount_minor > 0),
  );

  const busy = preview.isPending || save.isPending;
  const employeeList = employees.data?.items ?? [];
  const defaultCode = additions.find((c) => c.code === "VARIABLE")?.code ?? additions[0]?.code ?? deductions[0]?.code ?? "VARIABLE";

  return (
    <Dialog open size="lg" onOpenChange={(o) => { if (!o && !busy) onClose(); }}
      title={isEdit ? `Change inputs — ${settlement?.employee?.full_name ?? settlement?.full_name ?? ""}` : "Settle a leaver"}
      description="Work out an employee’s final pay, leave encashment, notice and gratuity. Nothing is posted until it is submitted and approved."
      footer={
        <div className="flex w-full flex-wrap items-center justify-end gap-2">
          <Button variant="ghost" disabled={busy} onClick={onClose}>Cancel</Button>
          <Button icon={<Calculator className="h-4 w-4" />} disabled={!valid || save.isPending} loading={preview.isPending}
            onClick={() => { save.reset(); preview.mutate(); }}>
            Work it out
          </Button>
          <Button variant="primary" disabled={!valid || preview.isPending} loading={save.isPending}
            onClick={() => { preview.reset(); save.mutate(); }}>
            {isEdit ? "Save changes" : "Save settlement"}
          </Button>
        </div>
      }>
      <div className="space-y-4">
        <div className="grid gap-3 sm:grid-cols-2">
          {isEdit ? (
            <Field label="Employee" className="sm:col-span-2">
              {(p) => (
                <Input {...p} disabled value={`${settlement?.employee?.full_name ?? settlement?.full_name ?? ""}${settlement?.employee?.employee_code ? ` (${settlement.employee.employee_code})` : ""}`} />
              )}
            </Field>
          ) : (
            <Field label="Employee" error={errors.fields.employee_id} className="sm:col-span-2">
              {(p) => (
                <Select {...p} value={employeeId} onChange={(e) => { setEmployeeId(e.target.value); markDirty(); }} disabled={employees.isPending}>
                  <option value="">{employees.isPending ? "Loading…" : employeeList.length ? "Choose an employee" : "No active employees"}</option>
                  {employeeList.map((emp) => <option key={emp.id} value={emp.id}>{emp.full_name} ({emp.employee_code})</option>)}
                </Select>
              )}
            </Field>
          )}
          <Field label="Last working day" error={errors.fields.last_working_day}>
            {(p) => <Input {...p} type="date" value={lastWorkingDay} onChange={(e) => { setLastWorkingDay(e.target.value); markDirty(); }} />}
          </Field>
          <Field label="Reason for leaving" error={errors.fields.exit_reason}>
            {(p) => (
              <Select {...p} value={exitReason} onChange={(e) => { setExitReason(e.target.value as ExitReason); markDirty(); }}>
                {EXIT_REASONS.map((r) => <option key={r} value={r}>{EXIT_REASON_LABEL[r]}</option>)}
              </Select>
            )}
          </Field>
          <Field label="Days without pay" error={errors.fields.lop_days ?? (!isValidDays(lopDays, true) ? "Enter up to 366 days." : null)}
            hint="Loss-of-pay days in the final month.">
            {(p) => <Input {...p} inputMode="decimal" value={lopDays} onChange={(e) => { setLopDays(e.target.value); markDirty(); }} />}
          </Field>
          <Field label="Leave to encash (days)" error={errors.fields.leave_encashment_days ?? (!isValidDays(leaveDays, true) ? "Enter up to 366 days." : null)}>
            {(p) => <Input {...p} inputMode="decimal" value={leaveDays} onChange={(e) => { setLeaveDays(e.target.value); markDirty(); }} />}
          </Field>
          <Field label="Notice" className={noticeMode === "none" ? "sm:col-span-2" : ""}>
            {(p) => (
              <Select {...p} value={noticeMode} onChange={(e) => {
                const next = e.target.value as NoticeMode;
                setNoticeMode(next);
                if (next === "none") setNoticeDays("");
                markDirty();
              }}>
                <option value="none">No notice adjustment</option>
                <option value="pay">Company pays in lieu of notice</option>
                <option value="recover">Recover unserved notice</option>
              </Select>
            )}
          </Field>
          {noticeMode !== "none" && (
            <Field label={noticeMode === "pay" ? "Notice days paid" : "Notice days recovered"}
              error={errors.fields.notice_pay_days ?? errors.fields.notice_recovery_days ?? (noticeDays.trim() !== "" && (!isValidDays(noticeDays, false) || Number(noticeDays) <= 0) ? "Enter more than 0 days." : null)}>
              {(p) => <Input {...p} inputMode="decimal" placeholder="30" value={noticeDays} onChange={(e) => { setNoticeDays(e.target.value); markDirty(); }} />}
            </Field>
          )}
        </div>

        <div className="space-y-2 rounded-[10px] border border-line p-3">
          <label className="flex items-center gap-2.5 text-sm font-medium text-ink">
            <Checkbox checked={gratuityForfeited} onChange={(e) => { setGratuityForfeited(e.target.checked); markDirty(); }} />
            <span>Withhold gratuity</span>
          </label>
          {gratuityForfeited && (
            <Field label="Reason for withholding gratuity" error={errors.fields.forfeiture_reason}
              hint="Allowed only where the law permits (for example, termination for misconduct).">
              {(p) => <Textarea {...p} rows={2} maxLength={500} value={forfeitureReason} onChange={(e) => { setForfeitureReason(e.target.value); markDirty(); }} placeholder="State the reason recorded for withholding gratuity" />}
            </Field>
          )}
        </div>

        <fieldset className="space-y-2">
          <legend className="eyebrow mb-1">One-time additions &amp; deductions</legend>
          {oneTime.map((row, i) => (
            <div key={row.key} className="grid grid-cols-12 items-start gap-2 rounded-[10px] border border-line p-2.5">
              <Select className="col-span-12 sm:col-span-6" aria-label={`One-time item ${i + 1}`} value={row.component_code}
                onChange={(e) => { setOneTime((list) => list.map((x) => (x.key === row.key ? { ...x, component_code: e.target.value } : x))); markDirty(); }}>
                {!oneTimeComponents.some((c) => c.code === row.component_code) && <option value={row.component_code}>{row.component_code}</option>}
                {additions.length > 0 && (
                  <optgroup label="Additions">
                    {additions.map((c) => <option key={c.code} value={c.code}>{c.name} ({c.code})</option>)}
                  </optgroup>
                )}
                {deductions.length > 0 && (
                  <optgroup label="Deductions">
                    {deductions.map((c) => <option key={c.code} value={c.code}>{c.name} ({c.code})</option>)}
                  </optgroup>
                )}
              </Select>
              <div className="col-span-10 sm:col-span-5">
                <MoneyInput aria-label={`One-time item ${i + 1} amount`} value={row.amount_minor}
                  onValueChange={(v) => { setOneTime((list) => list.map((x) => (x.key === row.key ? { ...x, amount_minor: v } : x))); markDirty(); }} />
              </div>
              <Button className="col-span-2 sm:col-span-1" size="icon" variant="ghost" aria-label={`Remove item ${i + 1}`}
                onClick={() => { setOneTime((list) => list.filter((x) => x.key !== row.key)); markDirty(); }}>
                <Trash2 className="h-4 w-4" />
              </Button>
              <Input className="col-span-12" aria-label={`One-time item ${i + 1} note`} placeholder="Note (optional)" maxLength={500} value={row.note}
                onChange={(e) => { setOneTime((list) => list.map((x) => (x.key === row.key ? { ...x, note: e.target.value } : x))); markDirty(); }} />
            </div>
          ))}
          <Button size="sm" variant="ghost" icon={<Plus className="h-3.5 w-3.5" />} disabled={oneTime.length >= 40}
            onClick={() => { setOneTime((list) => [...list, { key: nextKey, component_code: defaultCode, amount_minor: null, note: "" }]); setNextKey((k) => k + 1); markDirty(); }}>
            Add one-time item
          </Button>
        </fieldset>

        <FormError message={errors.general} />

        {previewResult && (
          <section className="space-y-4 rounded-[12px] border border-line bg-surface-2/40 p-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-[14px] font-semibold text-ink">Worked-out figures</h3>
              <div className="flex flex-wrap items-center gap-1.5">
                {previewStale && <Badge tone="warn">Inputs changed — work it out again</Badge>}
                {previewResult.unverified_rules ? <UnverifiedBadge short /> : <Badge tone="pos">Rules confirmed</Badge>}
              </div>
            </div>
            <SettlementBreakdown
              totals={previewResult.totals}
              earnings={previewResult.earnings}
              deductions={previewResult.deductions}
              employerContributions={previewResult.employer_contributions}
              adjustments={previewResult.adjustments}
              gratuity={previewResult.gratuity}
              recoverableMinor={previewResult.recoverable_from_employee_minor}
              minimumWageCheck={previewResult.minimum_wage_check}
              warnings={previewResult.warnings}
              citations={previewResult.citations}
              forfeitureReason={gratuityForfeited ? forfeitureReason.trim() : null}
            />
          </section>
        )}
      </div>
    </Dialog>
  );
}

export function NewSettlementDialog({ onClose, onCreated }: { onClose: () => void; onCreated: (id: string) => void }) {
  return <SettlementFormDialog onClose={onClose} onSaved={onCreated} />;
}
