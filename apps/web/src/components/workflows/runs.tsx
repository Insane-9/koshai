"use client";

import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, History, RotateCcw, X } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { Fact } from "@/components/org/shared";
import { Button } from "@/components/ui/button";
import { Badge, Callout, Card, EmptyState } from "@/components/ui/card";
import { ConfirmDialog } from "@/components/ui/confirm";
import { Field, Input, Select } from "@/components/ui/input";
import { Sheet } from "@/components/ui/overlay";
import { PlainFacts } from "@/components/ui/plain-facts";
import { DataState, Money, Pagination, Table, Td, Th, THead, Tr } from "@/components/ui/table";
import { api, errorMessage, type Page as Paged } from "@/lib/api";
import { fmtDate, fmtDateTime, inr } from "@/lib/format";
import { useSession } from "@/lib/session";
import { eventLabel, platformKeys, RUN_TONE, type Proposal, type Run } from "./types";

const LIMIT = 50;
const RUN_STATUSES = ["queued", "running", "waiting", "awaiting_confirmation", "succeeded", "failed", "cancelled"];

export function RunStatus({ status }: { status: string }) {
  return <Badge tone={RUN_TONE[status] ?? "neutral"} dot>{status.replace(/_/g, " ")}</Badge>;
}

export function RunsTab({ openId, onOpen }: { openId: string | null; onOpen: (id: string | null) => void }) {
  const [status, setStatus] = useState("");
  const [offset, setOffset] = useState(0);
  const list = useQuery({
    queryKey: platformKeys.runs(null, status, offset),
    queryFn: () => api.get<Paged<Run>>("/platform/runs", { status, limit: LIMIT, offset }),
    placeholderData: keepPreviousData,
  });
  const rows = list.data?.items ?? [];
  return (
    <>
      <Card>
        <div className="flex gap-2 border-b border-line px-5 py-3">
          <Select aria-label="Filter by status" className="w-56" value={status} onChange={(e) => { setStatus(e.target.value); setOffset(0); }}>
            <option value="">Every status</option>{RUN_STATUSES.map((s) => <option key={s} value={s}>{s.replace(/_/g, " ")}</option>)}
          </Select>
        </div>
        <DataState loading={list.isPending} error={list.error} onRetry={() => list.refetch()} empty={rows.length === 0}
          emptyState={<EmptyState icon={<History className="h-6 w-6" />} title="No runs" description="Each time an enabled workflow’s trigger fires, a run appears here with every step it took." />}>
          <Table>
            <THead><tr><Th>When</Th><Th>Workflow</Th><Th>Trigger</Th><Th num>Took</Th><Th>Status</Th></tr></THead>
            <tbody>
              {rows.map((r) => (
                <Tr key={r.id} interactive onClick={() => onOpen(r.id)} aria-label={`Open run of ${r.workflow_name}`}>
                  <Td className="whitespace-nowrap">{fmtDateTime(r.created_at)}</Td>
                  <Td className="text-ink">{r.workflow_name} <span className="text-xs text-ink-3">v{r.version}</span></Td>
                  <Td>{eventLabel(r.trigger_event_type)}</Td>
                  <Td num muted>{r.elapsed_ms === null ? "—" : `${r.elapsed_ms} ms`}</Td>
                  <Td><RunStatus status={r.status} />{r.error_code && <span className="block text-xs text-neg">{r.error_code}</span>}</Td>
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

export function RunSheet({ runId, onClose }: { runId: string | null; onClose: () => void }) {
  const { can, session } = useSession();
  const queryClient = useQueryClient();
  const manage = can("platform.workflows.manage") && session?.role !== "auditor";
  const detail = useQuery({ queryKey: platformKeys.run(runId), queryFn: () => api.get<Run>(`/platform/runs/${runId}`), enabled: Boolean(runId) });
  const r = detail.data;
  const retry = useMutation({
    mutationFn: () => api.post<Run>(`/platform/runs/${runId}/retry`),
    onSuccess: () => { void queryClient.invalidateQueries({ queryKey: platformKeys.all }); toast.success("Retry queued"); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  return (
    <Sheet open={Boolean(runId)} onOpenChange={(o) => { if (!o) onClose(); }} width="lg" title={r ? `Run of ${r.workflow_name}` : "Run"}
      description={r ? `${fmtDateTime(r.created_at)} · v${r.version} · attempt ${r.attempt_no}` : undefined}
      footer={r && manage && r.status === "failed" && <Button variant="primary" icon={<RotateCcw className="h-4 w-4" />} loading={retry.isPending} onClick={() => retry.mutate()}>Retry</Button>}>
      <DataState loading={detail.isPending} error={detail.error} onRetry={() => detail.refetch()} empty={!r} emptyState={null}>
        {r && (
          <div className="space-y-5">
            <RunStatus status={r.status} />
            {r.error && <Callout tone="neg" title={r.error_code ?? "Failed"}>{r.error}</Callout>}
            {r.status === "awaiting_confirmation" && <Callout tone="warn">A step proposed a journal. It waits in Proposals for a person to confirm or decline.</Callout>}
            <dl className="grid grid-cols-2 gap-4">
              <Fact label="Trigger">{eventLabel(r.trigger_event_type)}</Fact>
              <Fact label="Finished">{r.finished_at ? fmtDateTime(r.finished_at) : "—"}</Fact>
              {r.next_wake_at && <Fact label="Resumes">{fmtDateTime(r.next_wake_at)}</Fact>}
              {r.retry_of && <Fact label="Retry of"><span className="code text-xs">{r.retry_of.slice(0, 8)}</span></Fact>}
            </dl>
            {r.trigger_payload && <section><h3 className="eyebrow mb-1.5">What started it</h3><PlainFacts data={r.trigger_payload} /></section>}
            <section>
              <h3 className="eyebrow mb-1.5">Steps</h3>
              <ol className="space-y-2">
                {(r.steps ?? []).map((s) => (
                  <li key={s.step_id} className="rounded-[10px] border border-line px-3 py-2 text-[13px]">
                    <div className="flex flex-wrap items-center gap-2"><span className="font-medium text-ink">{eventLabel(s.action)}</span><RunStatus status={s.status} />{s.attempts > 1 && <span className="text-xs text-ink-3">{s.attempts} attempts</span>}</div>
                    {s.error && <p className="mt-1 text-xs text-neg">{s.error_code}: {s.error}</p>}
                    {s.output !== null && s.output !== undefined && <PlainFacts data={{ result: s.output }} className="mt-1.5" />}
                  </li>
                ))}
              </ol>
            </section>
          </div>
        )}
      </DataState>
    </Sheet>
  );
}

/* --------------------------------- proposals --------------------------------- */

export function ProposalsTab() {
  const { can, session } = useSession();
  const queryClient = useQueryClient();
  const decide = can("ledger.journal.create") && session?.role !== "auditor";
  const [status, setStatus] = useState("awaiting_confirmation");
  const [offset, setOffset] = useState(0);
  const [declining, setDeclining] = useState<Proposal | null>(null);
  const [reason, setReason] = useState("");
  const [open, setOpen] = useState<Proposal | null>(null);
  const list = useQuery({
    queryKey: platformKeys.proposals(status, offset),
    queryFn: () => api.get<Paged<Proposal>>("/platform/proposals", { status, limit: LIMIT, offset }),
    placeholderData: keepPreviousData,
  });
  const sync = () => { for (const k of [platformKeys.all, ["journals"], ["approvals"], ["reports"], ["dashboard"], ["accounts"]]) void queryClient.invalidateQueries({ queryKey: k }); };
  const confirm = useMutation({
    mutationFn: (id: string) => api.post<Proposal & { approval_status?: string | null }>(`/platform/proposals/${id}/confirm`),
    onSuccess: (p) => { sync(); setOpen(null); toast.success(p.approval_status === "approved" ? "Confirmed and posted" : "Sent for approval — a second person must approve"); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const decline = useMutation({
    mutationFn: () => api.post(`/platform/proposals/${declining!.id}/decline`, { reason: reason.trim() || "Declined" }),
    onSuccess: () => { sync(); setDeclining(null); setOpen(null); setReason(""); toast.success("Declined"); },
  });
  const rows = list.data?.items ?? [];
  return (
    <>
      <Callout tone="info" className="mb-4">Workflows can only propose journals. Nothing reaches the books until a person confirms it here — and then it still goes through normal approval.</Callout>
      <Card>
        <div className="flex gap-2 border-b border-line px-5 py-3">
          <Select aria-label="Filter by status" className="w-56" value={status} onChange={(e) => { setStatus(e.target.value); setOffset(0); }}>
            <option value="awaiting_confirmation">Waiting for you</option><option value="submitted">Confirmed</option><option value="declined">Declined</option><option value="">All</option>
          </Select>
        </div>
        <DataState loading={list.isPending} error={list.error} onRetry={() => list.refetch()} empty={rows.length === 0}
          emptyState={<EmptyState icon={<Check className="h-6 w-6" />} title={status === "awaiting_confirmation" ? "Nothing waiting" : "No proposals"} description="Journals proposed by workflows appear here for a person to confirm." />}>
          <Table>
            <THead><tr><Th>Proposed</Th><Th>Narration</Th><Th>Workflow</Th><Th num>Amount</Th><Th>Status</Th></tr></THead>
            <tbody>
              {rows.map((p) => (
                <Tr key={p.id} interactive onClick={() => setOpen(p)} aria-label={`Open proposal ${p.narration}`}>
                  <Td className="whitespace-nowrap">{fmtDateTime(p.created_at)}</Td>
                  <Td className="text-ink">{p.narration}</Td>
                  <Td muted>{p.workflow_name}</Td>
                  <Td num><Money value={p.amount_minor} /></Td>
                  <Td><RunStatus status={p.status} /></Td>
                </Tr>
              ))}
            </tbody>
          </Table>
          <Pagination total={list.data?.total ?? 0} limit={LIMIT} offset={offset} onChange={setOffset} />
        </DataState>
      </Card>
      <Sheet open={Boolean(open)} onOpenChange={(o) => { if (!o) setOpen(null); }} title={open?.narration ?? "Proposal"} description={open ? `From ${open.workflow_name} · ${fmtDate(open.journal.entry_date)}` : undefined}
        footer={open && decide && open.status === "awaiting_confirmation" && (
          <><Button variant="ghost" icon={<X className="h-4 w-4" />} onClick={() => setDeclining(open)}>Decline</Button>
            <Button variant="accent" icon={<Check className="h-4 w-4" />} loading={confirm.isPending} onClick={() => confirm.mutate(open.id)}>Confirm journal</Button></>
        )}>
        {open && (
          <div className="space-y-4">
            <div className="flex gap-2"><RunStatus status={open.status} /><Badge tone="info">Proposed by a workflow</Badge></div>
            <div className="rounded-[10px] border border-line">
              <Table>
                <THead><tr><Th>Account</Th><Th num>Debit</Th><Th num>Credit</Th></tr></THead>
                <tbody>{open.journal.lines.map((l, i) => <Tr key={i}><Td className="code text-xs">{l.account}</Td><Td num><Money value={l.debit_minor} dashZero /></Td><Td num><Money value={l.credit_minor} dashZero /></Td></Tr>)}</tbody>
              </Table>
            </div>
            {open.decline_reason && <Fact label="Declined because">{open.decline_reason}</Fact>}
            {open.approval_request_id && <Fact label="Approval">{open.approval_status ?? "requested"}</Fact>}
          </div>
        )}
      </Sheet>
      {declining && (
        <ConfirmDialog open onOpenChange={(o) => { if (!o) setDeclining(null); }} title="Decline this proposal?" description="The workflow run ends here and nothing is posted."
          confirmLabel="Decline" busy={decline.isPending} error={decline.error ? errorMessage(decline.error) : null} onConfirm={() => decline.mutate()}>
          <p className="mb-2 text-sm text-ink-2">{declining.narration} · {inr(declining.amount_minor)}</p>
          <Field label="Reason" optional>{(p) => <Input {...p} value={reason} maxLength={500} onChange={(e) => setReason(e.target.value)} />}</Field>
        </ConfirmDialog>
      )}
    </>
  );
}
