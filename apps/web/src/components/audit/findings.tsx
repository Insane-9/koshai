"use client";

import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, ShieldAlert, ShieldCheck } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { Fact, FormError } from "@/components/org/shared";
import { formErrors } from "@/components/org/types";
import { Button } from "@/components/ui/button";
import { Badge, Callout, Card, EmptyState, StatusBadge } from "@/components/ui/card";
import { Field, Input, Select, Textarea } from "@/components/ui/input";
import { Dialog, Sheet } from "@/components/ui/overlay";
import { StatCard } from "@/components/ui/page";
import { Dashboard } from "@/components/dashboard/dashboard";
import type { DashboardWidget } from "@/components/dashboard/grid";
import { PlainFacts } from "@/components/ui/plain-facts";
import { DataState, Money, Pagination, Table, Td, Th, THead, Tr } from "@/components/ui/table";
import { api, type Page as Paged } from "@/lib/api";
import { fmtDateTime, relativeTime } from "@/lib/format";
import { useSession } from "@/lib/session";
import {
  auditKeys, FINDING_STATUS_LABEL, humanKey, SEVERITIES, type AuditSummary, type Detector, type Finding, type LogRow,
} from "./types";

const LIMIT = 50;

export function SummaryCards() {
  const summary = useQuery({ queryKey: auditKeys.summary, queryFn: () => api.get<AuditSummary>("/audit/summary") });
  const s = summary.data;
  const open = SEVERITIES.reduce((n, k) => n + (s?.open_by_severity[k] ?? 0), 0);
  const serious = (s?.open_by_severity.critical ?? 0) + (s?.open_by_severity.high ?? 0);
  const chains = s?.chains_ok ? Object.values(s.chains_ok) : [];
  const chainsOk = chains.length > 0 && chains.every(Boolean);
  const widgets: DashboardWidget[] = [
    { id: "open", title: "Open findings", aliases: ["findings", "open issues"], size: "third", render: ({ title }) => (
      <StatCard label={title} value={summary.isPending ? "…" : open} hint={serious ? `${serious} critical or high` : "None serious"} />
    ) },
    { id: "last-scan", title: "Last scan", aliases: ["scan"], size: "third", render: ({ title }) => (
      <StatCard label={title} value={s?.last_run ? relativeTime(s.last_run.started_at) : summary.isPending ? "…" : "Never"}
        hint={s?.last_run ? `${s.last_run.findings_new} new · ${s.last_run.status.replace(/_/g, " ")}` : "Run a scan to start"} />
    ) },
    { id: "chains", title: "Hash chains", aliases: ["chain", "ledger integrity"], size: "third", render: ({ title }) => (
      <StatCard label={title} value={!s?.chains_ok ? "—" : chainsOk ? "Intact" : "Broken"}
        icon={chainsOk ? <ShieldCheck className="h-4 w-4 text-pos" /> : s?.chains_ok ? <ShieldAlert className="h-4 w-4 text-neg" /> : undefined}
        hint={s?.chains_ok ? "As of the last scan" : "Checked on every scan"} />
    ) },
  ];
  return <Dashboard id="audit" name="Audit summary" widgets={widgets} className="mb-5" />;
}

export function FindingsTab({ openId, onOpen }: { openId: string | null; onOpen: (id: string | null) => void }) {
  const [status, setStatus] = useState("open");
  const [severity, setSeverity] = useState("");
  const [detector, setDetector] = useState("");
  const [offset, setOffset] = useState(0);
  const filter = { status, severity, detector, offset };
  const list = useQuery({
    queryKey: auditKeys.findings(filter),
    queryFn: () => api.get<Paged<Finding>>("/audit/findings", { status, severity, detector, limit: LIMIT, offset }),
    placeholderData: keepPreviousData,
  });
  const detectors = useQuery({ queryKey: auditKeys.detectors, queryFn: () => api.get<Paged<Detector>>("/audit/detectors"), staleTime: 60_000 });
  const titleOf = (key: string) => detectors.data?.items.find((d) => d.key === key)?.title ?? humanKey(key);
  const rows = list.data?.items ?? [];
  const reset = () => setOffset(0);
  return (
    <>
      <Card>
        <div className="flex flex-wrap gap-2 border-b border-line px-5 py-3">
          <Select aria-label="Status" className="w-44" value={status} onChange={(e) => { setStatus(e.target.value); reset(); }}>
            <option value="">Any status</option>
            {Object.entries(FINDING_STATUS_LABEL).filter(([k]) => k !== "cleared").map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </Select>
          <Select aria-label="Severity" className="w-40" value={severity} onChange={(e) => { setSeverity(e.target.value); reset(); }}>
            <option value="">Any severity</option>
            {SEVERITIES.map((s) => <option key={s} value={s}>{humanKey(s)}</option>)}
          </Select>
          <Select aria-label="Detector" className="w-56" value={detector} onChange={(e) => { setDetector(e.target.value); reset(); }}>
            <option value="">Every detector</option>
            {(detectors.data?.items ?? []).map((d) => <option key={d.key} value={d.key}>{d.title}</option>)}
          </Select>
        </div>
        <DataState loading={list.isPending} error={list.error} onRetry={() => list.refetch()} empty={rows.length === 0}
          emptyState={<EmptyState icon={<CheckCircle2 className="h-6 w-6" />} title={status === "open" ? "Nothing open" : "No findings match"}
            description="Detectors look for duplicates, splits under approval bands, backdating, Benford anomalies, broken hash chains and more. Run a scan to check now." />}>
          <Table>
            <THead><tr><Th>Finding</Th><Th>Detector</Th><Th num>Amount</Th><Th>Last seen</Th><Th>Status</Th></tr></THead>
            <tbody>
              {rows.map((f) => (
                <Tr key={f.id} interactive onClick={() => onOpen(f.id)} aria-label={`Open finding ${f.title}`}>
                  <Td><div className="flex items-start gap-2"><StatusBadge status={f.severity} /><span className="text-ink">{f.title}</span></div></Td>
                  <Td muted>{titleOf(f.detector)}</Td>
                  <Td num><Money value={f.amount_minor} /></Td>
                  <Td muted>{relativeTime(f.last_seen_at)}{f.seen_count > 1 ? ` · ×${f.seen_count}` : ""}</Td>
                  <Td><Badge tone={f.status === "open" ? "warn" : f.status === "acknowledged" ? "info" : "neutral"}>{FINDING_STATUS_LABEL[f.status] ?? f.status}</Badge></Td>
                </Tr>
              ))}
            </tbody>
          </Table>
          <Pagination total={list.data?.total ?? 0} limit={LIMIT} offset={offset} onChange={setOffset} />
        </DataState>
      </Card>
      <FindingSheet findingId={openId} titleOf={titleOf} onClose={() => onOpen(null)} />
    </>
  );
}

export function LogList({ items }: { items: LogRow[] }) {
  if (items.length === 0) return <p className="text-sm text-ink-3">No history yet.</p>;
  return (
    <ol className="space-y-2 border-l border-line pl-4">
      {items.map((h) => (
        <li key={h.id} className="text-[13px]">
          <span className="font-medium text-ink">{humanKey(h.action.split(".").slice(1).join(" ") || h.action)}</span>
          <span className="text-ink-3"> · {h.actor_name ?? h.actor_kind} · {fmtDateTime(h.at)}</span>
          {typeof h.detail?.note === "string" && <p className="text-ink-2">{h.detail.note}</p>}
        </li>
      ))}
    </ol>
  );
}

function FindingSheet({ findingId, titleOf, onClose }: { findingId: string | null; titleOf: (k: string) => string; onClose: () => void }) {
  const { can, session } = useSession();
  const manage = can("audit.manage") && session?.role !== "auditor";
  const [deciding, setDeciding] = useState<"acknowledged" | "resolved" | "false_positive" | "open" | null>(null);
  const detail = useQuery({ queryKey: auditKeys.finding(findingId), queryFn: () => api.get<Finding>(`/audit/findings/${findingId}`), enabled: Boolean(findingId) });
  const f = detail.data;
  const closed = f && (f.status === "resolved" || f.status === "false_positive");
  return (
    <>
      <Sheet open={Boolean(findingId)} onOpenChange={(o) => { if (!o) onClose(); }} title={f?.title ?? "Finding"} description={f ? titleOf(f.detector) : undefined}
        footer={f && manage && (closed
          ? <Button onClick={() => setDeciding("open")}>Reopen</Button>
          : <>
            <Button variant="ghost" onClick={() => setDeciding("false_positive")}>False positive</Button>
            {f.status === "open" && <Button onClick={() => setDeciding("acknowledged")}>Acknowledge</Button>}
            <Button variant="primary" onClick={() => setDeciding("resolved")}>Mark resolved</Button>
          </>)}>
        <DataState loading={detail.isPending} error={detail.error} onRetry={() => detail.refetch()} empty={!f} emptyState={null}>
          {f && (
            <div className="space-y-5">
              <div className="flex flex-wrap gap-2"><StatusBadge status={f.severity} /><Badge>{FINDING_STATUS_LABEL[f.status] ?? f.status}</Badge>{f.cleared_at && <Badge tone="pos">Condition cleared {relativeTime(f.cleared_at)}</Badge>}</div>
              <p className="text-sm leading-relaxed text-ink-2">{f.explanation}</p>
              <dl className="grid grid-cols-2 gap-4">
                {f.amount_minor !== null && <Fact label="Amount"><Money value={f.amount_minor} /></Fact>}
                <Fact label="First seen">{fmtDateTime(f.first_seen_at)}</Fact>
                <Fact label="Last seen">{fmtDateTime(f.last_seen_at)} · seen {f.seen_count}×</Fact>
                {f.resolution_note && <Fact label="Resolution note" className="col-span-2">{f.resolution_note}</Fact>}
              </dl>
              <section>
                <h3 className="eyebrow mb-1.5">What we found</h3>
                <PlainFacts data={f.evidence} empty={<p className="text-sm text-ink-3">Everything is in the explanation above.</p>} />
              </section>
              <section><h3 className="eyebrow mb-1.5">History</h3><LogList items={f.history ?? []} /></section>
            </div>
          )}
        </DataState>
      </Sheet>
      {f && deciding && <DecideDialog finding={f} status={deciding} onClose={() => setDeciding(null)} />}
    </>
  );
}

const DECIDE_COPY = {
  acknowledged: { title: "Acknowledge this finding", confirm: "Acknowledge", hint: "Someone is looking into it. It stays open." },
  resolved: { title: "Mark as resolved", confirm: "Mark resolved", hint: "The underlying problem was fixed." },
  false_positive: { title: "Mark as a false positive", confirm: "Mark false positive", hint: "Nothing was wrong. Say why — at least 3 characters." },
  open: { title: "Reopen this finding", confirm: "Reopen", hint: "It goes back to the open list." },
} as const;

function DecideDialog({ finding, status, onClose }: { finding: Finding; status: keyof typeof DECIDE_COPY; onClose: () => void }) {
  const queryClient = useQueryClient();
  const copy = DECIDE_COPY[status];
  const [note, setNote] = useState("");
  const [suppress, setSuppress] = useState("");
  const [scope, setScope] = useState("detector");
  const days = suppress.trim() ? Number(suppress) : null;
  const decide = useMutation({
    mutationFn: () => api.post(`/audit/findings/${finding.id}/decide`, {
      status, note: note.trim() || null, ...(days ? { suppress_days: days, suppress_scope: scope } : {}),
    }),
    onSuccess: () => { void queryClient.invalidateQueries({ queryKey: auditKeys.all }); toast.success("Finding updated"); onClose(); },
  });
  const errors = formErrors(decide.error, ["note", "suppress_days", "suppress_scope"]);
  const canSuppress = status === "false_positive" || status === "resolved";
  const valid = (status !== "false_positive" || note.trim().length >= 3) && (days === null || (Number.isInteger(days) && days >= 1 && days <= 366));
  return (
    <Dialog open onOpenChange={(o) => { if (!o && !decide.isPending) onClose(); }} title={copy.title} description={copy.hint}
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" disabled={!valid} loading={decide.isPending} onClick={() => decide.mutate()}>{copy.confirm}</Button></>}>
      <div className="space-y-3">
        <Field label="Note" optional={status !== "false_positive"} error={errors.fields.note}>{(p) => <Textarea {...p} rows={3} value={note} maxLength={2000} onChange={(e) => setNote(e.target.value)} autoFocus />}</Field>
        {canSuppress && (
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="Mute similar findings for" optional hint="Days, up to 366. Suppressions expire on their own." error={errors.fields.suppress_days}>
              {(p) => <Input {...p} inputMode="numeric" value={suppress} onChange={(e) => setSuppress(e.target.value.replace(/\D/g, ""))} placeholder="e.g. 30" />}
            </Field>
            <Field label="Mute scope" error={errors.fields.suppress_scope}>
              {(p) => <Select {...p} value={scope} disabled={!days} onChange={(e) => setScope(e.target.value)}>
                <option value="detector">This detector</option><option value="party">This party only</option><option value="account">This account only</option><option value="user">This person only</option>
              </Select>}
            </Field>
          </div>
        )}
        {days ? <Callout tone="warn">New findings from this detector{scope !== "detector" ? ` for this ${scope}` : ""} will be recorded but not raised for {days} days.</Callout> : null}
        <FormError message={errors.general} />
      </div>
    </Dialog>
  );
}
