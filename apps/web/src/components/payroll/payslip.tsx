"use client";

import { useQuery } from "@tanstack/react-query";
import { Download } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { UnverifiedBadge } from "@/components/control/shared";
import { Fact } from "@/components/org/shared";
import { Button } from "@/components/ui/button";
import { Badge, Callout } from "@/components/ui/card";
import { Sheet } from "@/components/ui/overlay";
import { DataState, Money } from "@/components/ui/table";
import { api, errorMessage } from "@/lib/api";
import { fmtDate } from "@/lib/format";
import { factText } from "@/lib/plain-facts";
import { payrollKeys, type Payslip, type PayslipLine, type RuleRef } from "./types";

function Lines({ title, lines, total, extra }: { title: string; lines: PayslipLine[]; total?: number; extra?: (l: PayslipLine) => React.ReactNode }) {
  if (lines.length === 0) return null;
  return (
    <section>
      <h3 className="eyebrow mb-1.5">{title}</h3>
      <dl className="divide-y divide-line/70 rounded-[10px] border border-line text-sm">
        {lines.map((l, i) => (
          <div key={`${l.code}-${i}`} className="flex items-start justify-between gap-4 px-3 py-2">
            <dt className="min-w-0 text-ink-2">{l.label}{extra?.(l)}</dt>
            <dd><Money value={l.amount_minor} /></dd>
          </div>
        ))}
        {total !== undefined && (
          <div className="flex justify-between gap-4 bg-surface-2/60 px-3 py-2 font-medium"><dt>Total</dt><dd><Money value={total} /></dd></div>
        )}
      </dl>
    </section>
  );
}

/** Every rule a payslip cites, with its verification state. */
export function Citations({ rules }: { rules: RuleRef[] }) {
  if (rules.length === 0) return null;
  return (
    <section>
      <h3 className="eyebrow mb-1.5">Rules applied</h3>
      <ul className="space-y-1.5">
        {rules.map((r) => (
          <li key={r.rule_id} className="rounded-[10px] border border-line px-3 py-2 text-[13px]">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-medium text-ink">{r.title}</span>
              {r.verified ? <Badge tone="pos">{r.attestation === "confirmed" ? "Confirmed by your CA" : "Verified"}</Badge> : <UnverifiedBadge short />}
            </div>
            <p className="mt-0.5 text-xs text-ink-3">{r.source_ref} · in force from {fmtDate(r.effective_from)}</p>
          </li>
        ))}
      </ul>
    </section>
  );
}

export function PayslipSheet({ payslipId, onClose }: { payslipId: string | null; onClose: () => void }) {
  const [downloading, setDownloading] = useState(false);
  const detail = useQuery({
    queryKey: payrollKeys.payslip(payslipId),
    queryFn: () => api.get<Payslip>(`/payroll/payslips/${payslipId}`),
    enabled: Boolean(payslipId),
  });
  const s = detail.data;
  const download = async () => {
    if (!s) return;
    setDownloading(true);
    try {
      await api.download(`/payroll/payslips/${s.id}/pdf`, undefined, `payslip-${s.number}.pdf`);
    } catch (e) {
      toast.error(errorMessage(e));
    } finally {
      setDownloading(false);
    }
  };
  const earnings = [...(s?.earnings ?? []), ...(s?.arrears ?? [])];
  const adjustments = s?.adjustments ?? [];
  return (
    <Sheet open={Boolean(payslipId)} onOpenChange={(o) => { if (!o) onClose(); }} width="lg"
      title={s ? `Payslip ${s.number}` : "Payslip"}
      description={s ? `${s.employee?.full_name ?? s.full_name ?? ""} · ${fmtDate(s.period_start)} – ${fmtDate(s.period_end)}` : undefined}
      footer={s && <Button icon={<Download className="h-4 w-4" />} loading={downloading} onClick={() => void download()}>Download PDF</Button>}>
      <DataState loading={detail.isPending} error={detail.error} onRetry={() => detail.refetch()} empty={!s} emptyState={null}>
        {s && (
          <div className="space-y-5">
            <div className="flex flex-wrap items-center gap-2">
              {s.finalised_at ? <Badge tone="pos">Final</Badge> : <Badge tone="info">Provisional — run not posted yet</Badge>}
              {s.unverified_rules && <UnverifiedBadge />}
              {s.tax && <Badge>{s.tax.option === "new" ? "New" : s.tax.option} tax regime · TY {s.tax.tax_year}</Badge>}
            </div>
            {s.unverified_rules && s.disclaimer && <Callout tone="warn">{s.disclaimer}</Callout>}

            <dl className="grid grid-cols-3 gap-4 rounded-[12px] border border-line p-4">
              <Fact label="Earnings"><Money value={s.total_earnings_minor} /></Fact>
              <Fact label="Deductions"><Money value={s.total_deductions_minor} /></Fact>
              <Fact label="Net pay"><Money value={s.net_minor} className="text-base font-semibold" /></Fact>
            </dl>
            {s.attendance && (
              <p className="text-[13px] text-ink-3">Paid days {s.attendance.paid_days} of {s.attendance.days_in_month}{Number(s.attendance.lop_days) > 0 ? ` · loss of pay ${s.attendance.lop_days} days` : ""} · work state {s.work_state}</p>
            )}

            <Lines title="Earnings" lines={earnings} total={s.total_earnings_minor} />
            <Lines title="Deductions" lines={s.deductions ?? []} total={s.total_deductions_minor}
              extra={(l) => (l.shortfall_minor ? <span className="block text-xs text-warn">Short by <Money value={l.shortfall_minor} /> — carried forward</span> : l.statutory ? <span className="ml-1.5 text-xs text-ink-3">statutory</span> : null)} />

            {adjustments.length > 0 && (
              <section>
                <h3 className="eyebrow mb-1.5">Adjustments</h3>
                <ul className="divide-y divide-line/70 rounded-[10px] border border-line text-sm">
                  {adjustments.map((a, i) => (
                    <li key={`${a.code}-${i}`} className="flex items-start justify-between gap-4 px-3 py-2">
                      <span className="text-ink-2">{a.label}<span className="block text-xs text-ink-3">{a.kind === "deduction" ? "Deduction" : "Earning"} · from {a.provider.replace(/_/g, " ")}</span>
                        {a.carried_forward_minor > 0 && <span className="block text-xs text-warn">Asked <Money value={a.requested_minor} />; <Money value={a.carried_forward_minor} /> carried to next month so net pay stays above zero</span>}
                      </span>
                      <Money value={a.applied_minor} />
                    </li>
                  ))}
                </ul>
              </section>
            )}

            <Lines title="Employer contributions (not deducted from pay)" lines={s.employer_contributions ?? []} />
            {(s.carry_forwards ?? []).length > 0 && <Lines title="Carried forward to next month" lines={s.carry_forwards!.map((c) => ({ ...c }))} />}
            {(s.warnings ?? []).length > 0 && (
              <Callout tone="warn" title="Warnings">
                <ul className="list-disc pl-4">{s.warnings!.map((w, i) => <li key={i}>{typeof w === "string" ? w : w.message ?? factText("warning", w).text}</li>)}</ul>
              </Callout>
            )}
            {s.employee && (
              <dl className="grid grid-cols-2 gap-4">
                <Fact label="PAN"><span className="code">{s.employee.pan_masked ?? "—"}</span></Fact>
                <Fact label="UAN"><span className="code">{s.employee.uan_masked ?? "—"}</span></Fact>
                <Fact label="Bank account"><span className="code">{s.employee.bank_account_masked ?? "—"}</span></Fact>
                <Fact label="Pay date">{fmtDate(s.pay_date)}</Fact>
              </dl>
            )}
            <Citations rules={s.citations ?? []} />
          </div>
        )}
      </DataState>
    </Sheet>
  );
}
