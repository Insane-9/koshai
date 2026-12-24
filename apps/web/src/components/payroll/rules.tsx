"use client";

import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FileText, Scale, ShieldCheck } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { UnverifiedBadge } from "@/components/control/shared";
import { FormError, LockHint } from "@/components/org/shared";
import { formErrors } from "@/components/org/types";
import { Button } from "@/components/ui/button";
import { Badge, Callout, Card, EmptyState } from "@/components/ui/card";
import { Field, Input, Select, Textarea } from "@/components/ui/input";
import { Dialog } from "@/components/ui/overlay";
import { DataState, Money, Pagination, Table, Td, Th, THead, Tr } from "@/components/ui/table";
import { api, type Page as Paged } from "@/lib/api";
import { fmtDate, fmtMonth } from "@/lib/format";
import { useSession } from "@/lib/session";
import { PayslipSheet } from "./payslip";
import { payrollKeys, type PayslipSummary, type StatutoryRule } from "./types";

export function RulesTab() {
  const { can, session } = useSession();
  const attest = can("payroll.rules.manage") && session?.role !== "auditor";
  const [target, setTarget] = useState<StatutoryRule | null>(null);
  const rules = useQuery({
    queryKey: payrollKeys.rules,
    queryFn: () => api.get<Paged<StatutoryRule> & { unverified: number; disclaimer: string }>("/payroll/statutory/rules"),
  });
  const rows = rules.data?.items ?? [];
  return (
    <div className="space-y-4">
      {(rules.data?.unverified ?? 0) > 0 && (
        <Callout tone="warn" title={<span className="flex flex-wrap items-center gap-2">{rules.data!.unverified} of {rows.length} rules are unverified <UnverifiedBadge /></span>}>
          {rules.data!.disclaimer} A confirmation by your own CA clears the flag for this workspace only; the shipped rule stays unverified.
        </Callout>
      )}
      <Card>
        <DataState loading={rules.isPending} error={rules.error} onRetry={() => rules.refetch()} empty={rows.length === 0}
          emptyState={<EmptyState icon={<Scale className="h-6 w-6" />} title="No rules in force" description="No payroll rules are in force for today." />}>
          <Table>
            <THead><tr><Th>Rule</Th><Th>Applies in</Th><Th>In force from</Th><Th>Status</Th><Th className="text-right"><span className="sr-only">Actions</span></Th></tr></THead>
            <tbody>
              {rows.map((r) => (
                <Tr key={r.rule_id}>
                  <Td><span className="text-ink">{r.title}</span><span className="block text-xs text-ink-3">{r.source_ref}</span></Td>
                  <Td muted>{r.jurisdiction === "IN" ? "All India" : r.jurisdiction.replace("IN-", "")}</Td>
                  <Td>{fmtDate(r.effective_from)}</Td>
                  <Td>
                    {r.attestation === "confirmed" ? <Badge tone="pos"><ShieldCheck className="h-3 w-3" />Confirmed by your CA</Badge>
                      : r.attestation === "disputed" ? <Badge tone="neg">Disputed by your CA</Badge>
                        : r.verified ? <Badge tone="pos">Verified</Badge> : <UnverifiedBadge short />}
                  </Td>
                  <Td className="text-right">{attest && <Button size="sm" variant="ghost" onClick={() => setTarget(r)}>Record CA review</Button>}</Td>
                </Tr>
              ))}
            </tbody>
          </Table>
        </DataState>
      </Card>
      {target && <AttestDialog rule={target} onClose={() => setTarget(null)} />}
    </div>
  );
}

function AttestDialog({ rule, onClose }: { rule: StatutoryRule; onClose: () => void }) {
  const queryClient = useQueryClient();
  const [status, setStatus] = useState<"confirmed" | "disputed">("confirmed");
  const [reviewer, setReviewer] = useState("");
  const [membership, setMembership] = useState("");
  const [note, setNote] = useState("");
  const save = useMutation({
    mutationFn: () => api.post(`/payroll/statutory/rules/${rule.rule_id}/attest`, {
      status, reviewer_name: reviewer.trim(), reviewer_membership_no: membership.trim() || null, note: note.trim() || null,
    }),
    onSuccess: () => { void queryClient.invalidateQueries({ queryKey: payrollKeys.all }); toast.success("CA review recorded"); onClose(); },
  });
  const errors = formErrors(save.error, ["status", "reviewer_name", "reviewer_membership_no", "note"]);
  return (
    <Dialog open onOpenChange={(o) => { if (!o && !save.isPending) onClose(); }} title="Record your CA’s review"
      description="Only record a review your Chartered Accountant actually did. It is kept in the audit trail with their name."
      footer={<><LockHint className="mr-auto" /><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" disabled={!reviewer.trim()} loading={save.isPending} onClick={() => save.mutate()}>Record review</Button></>}>
      <div className="space-y-3">
        <p className="rounded-[10px] bg-surface-2 px-3 py-2 text-[13px] text-ink-2">{rule.title}<span className="block text-xs text-ink-3">{rule.source_ref}</span></p>
        <Field label="Outcome" error={errors.fields.status}>{(p) => <Select {...p} value={status} onChange={(e) => setStatus(e.target.value as "confirmed" | "disputed")}><option value="confirmed">Confirmed — the rule is correct</option><option value="disputed">Disputed — the rule is wrong</option></Select>}</Field>
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="CA’s name" error={errors.fields.reviewer_name}>{(p) => <Input {...p} value={reviewer} maxLength={200} onChange={(e) => setReviewer(e.target.value)} />}</Field>
          <Field label="ICAI membership no." optional error={errors.fields.reviewer_membership_no}>{(p) => <Input {...p} value={membership} maxLength={40} onChange={(e) => setMembership(e.target.value)} />}</Field>
        </div>
        <Field label="Note" optional error={errors.fields.note}>{(p) => <Textarea {...p} rows={2} value={note} maxLength={500} onChange={(e) => setNote(e.target.value)} />}</Field>
        <FormError message={errors.general} />
      </div>
    </Dialog>
  );
}

const LIMIT = 24;

export function MyPayslipsTab({ openId, onOpen }: { openId: string | null; onOpen: (id: string | null) => void }) {
  const [offset, setOffset] = useState(0);
  const list = useQuery({
    queryKey: payrollKeys.mine(offset),
    queryFn: () => api.get<Paged<PayslipSummary>>("/payroll/me/payslips", { limit: LIMIT, offset }),
    placeholderData: keepPreviousData,
  });
  const rows = list.data?.items ?? [];
  return (
    <>
      <Card>
        <DataState loading={list.isPending} error={list.error} onRetry={() => list.refetch()} empty={rows.length === 0}
          emptyState={<EmptyState icon={<FileText className="h-6 w-6" />} title="No payslips yet" description="Your payslips appear here once a payroll run that includes you is approved." />}>
          <Table>
            <THead><tr><Th>Month</Th><Th>Number</Th><Th num>Gross</Th><Th num>Deductions</Th><Th num>Net pay</Th><Th /></tr></THead>
            <tbody>
              {rows.map((s) => (
                <Tr key={s.id} interactive onClick={() => onOpen(s.id)} aria-label={`Open payslip for ${fmtMonth(s.period_start)}`}>
                  <Td className="font-medium text-ink">{fmtMonth(s.period_start)}{s.kind !== "regular" && <Badge className="ml-2">{s.kind.replace(/_/g, " ")}</Badge>}</Td>
                  <Td muted><span className="code text-xs">{s.number}</span></Td>
                  <Td num><Money value={s.gross_minor} /></Td>
                  <Td num><Money value={s.total_deductions_minor} /></Td>
                  <Td num><Money value={s.net_minor} /></Td>
                  <Td>{s.unverified_rules && <UnverifiedBadge short />}</Td>
                </Tr>
              ))}
            </tbody>
          </Table>
          <Pagination total={list.data?.total ?? 0} limit={LIMIT} offset={offset} onChange={setOffset} />
        </DataState>
      </Card>
      <PayslipSheet payslipId={openId} onClose={() => onOpen(null)} />
    </>
  );
}
