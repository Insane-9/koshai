"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, Siren } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Badge, Callout, Card, EmptyState, Skeleton, StatusBadge } from "@/components/ui/card";
import { Field, Input, Select, Textarea } from "@/components/ui/input";
import { Dialog, Sheet } from "@/components/ui/overlay";
import { DescriptionList } from "@/components/ui/page";
import { DataState, Table, Td, Th, THead, Tr } from "@/components/ui/table";
import { api, errorMessage } from "@/lib/api";
import { fmtDateTime, relativeTime, titleCase } from "@/lib/format";
import { useSession } from "@/lib/session";
import { useNow } from "@/lib/use-now";
import { isUnavailable } from "./types";

type IncidentStatus = "open" | "contained" | "reported" | "closed";
type Severity = "SEV-1" | "SEV-2" | "SEV-3";

export interface Incident {
  id: string;
  number: number;
  title: string;
  description: string | null;
  severity: Severity;
  status: IncidentStatus;
  source: "manual" | "automated";
  aware_at: string;
  response_due_at: string;
  contained_at: string | null;
  closed_at: string | null;
  personal_data_affected: boolean | null;
}

interface Milestone { key: string; label: string; due_at: string | null; status?: string }
interface Citation { code: string; title: string; source_ref: string; source_url: string | null; verification_status: string }
interface Deadline {
  authority?: string | null;
  verification_status?: string | null;
  citation?: Citation | null;
  in_force?: boolean;
  commencement_date?: string | null;
  milestones: Milestone[];
}
interface IncidentDetail extends Incident {
  timeline: { id: number; at: string; kind: string; message: string; actor_kind: string }[];
  deadlines: Record<string, Deadline>;
}

export const incidentKeys = { all: ["trust", "incidents"] as const, detail: (id: string | null) => ["trust", "incidents", "detail", id] as const };
export const incidentNumber = (n: number) => `INC-${String(n).padStart(4, "0")}`;
const SEVERITY_TONE: Record<Severity, "neg" | "warn" | "info"> = { "SEV-1": "neg", "SEV-2": "warn", "SEV-3": "info" };
const SEVERITY_HELP: Record<Severity, string> = {
  "SEV-1": "SEV-1 — data exposed or books compromised",
  "SEV-2": "SEV-2 — serious, contained to one area",
  "SEV-3": "SEV-3 — minor or suspected",
};
const NEXT_STATUS: Record<IncidentStatus, { value: IncidentStatus; label: string }[]> = {
  open: [{ value: "contained", label: "Mark contained" }, { value: "closed", label: "Close" }],
  contained: [{ value: "reported", label: "Mark reported" }, { value: "closed", label: "Close" }],
  reported: [{ value: "closed", label: "Close" }],
  closed: [{ value: "open", label: "Re-open" }],
};

function OpenIncidentDialog({ onClose }: { onClose: () => void }) {
  const queryClient = useQueryClient();
  const [title, setTitle] = useState("");
  const [severity, setSeverity] = useState<Severity>("SEV-2");
  const [description, setDescription] = useState("");
  const [personal, setPersonal] = useState("unknown");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async () => {
    setBusy(true);
    setError(null);
    try {
      const created = await api.post<Incident>("/trust/incidents", {
        title: title.trim(), severity, description: description.trim() || null,
        personal_data_affected: personal === "unknown" ? null : personal === "yes",
      });
      await queryClient.invalidateQueries({ queryKey: incidentKeys.all });
      toast.success(`${incidentNumber(created.number)} opened`, { description: "The clock for any statutory reporting started now." });
      onClose();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog
      open
      onOpenChange={(open) => { if (!open && !busy) onClose(); }}
      size="md"
      title="Open an incident"
      description="Record that you are aware of a security problem. The time of awareness is fixed from this moment and cannot be edited later."
      footer={
        <>
          <Button variant="ghost" disabled={busy} onClick={onClose}>Cancel</Button>
          <Button variant="primary" loading={busy} disabled={title.trim().length < 3} onClick={() => void submit()}>Open incident</Button>
        </>
      }
    >
      <div className="space-y-4">
        <Field label="What happened">
          {(props) => <Input {...props} value={title} onChange={(e) => setTitle(e.target.value)} maxLength={200} autoFocus placeholder="e.g. Lost laptop with an active session" />}
        </Field>
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Severity">
            {(props) => (
              <Select {...props} value={severity} onChange={(e) => setSeverity(e.target.value as Severity)}>
                {(Object.keys(SEVERITY_HELP) as Severity[]).map((s) => <option key={s} value={s}>{SEVERITY_HELP[s]}</option>)}
              </Select>
            )}
          </Field>
          <Field label="Personal data affected?" hint="Decides which reporting duties apply.">
            {(props) => (
              <Select {...props} value={personal} onChange={(e) => setPersonal(e.target.value)}>
                <option value="unknown">Not assessed yet</option>
                <option value="yes">Yes</option>
                <option value="no">No</option>
              </Select>
            )}
          </Field>
        </div>
        <Field label="Details" optional>
          {(props) => <Textarea {...props} rows={4} value={description} onChange={(e) => setDescription(e.target.value)} maxLength={8000} placeholder="What you know so far, and how you found out." />}
        </Field>
        {error && <Callout tone="neg" title="The incident was not opened">{error}</Callout>}
      </div>
    </Dialog>
  );
}

function IncidentSheet({ incidentId, onClose, canManage }: { incidentId: string | null; onClose: () => void; canManage: boolean }) {
  const queryClient = useQueryClient();
  const [busy, setBusy] = useState<IncidentStatus | null>(null);
  const detail = useQuery({
    queryKey: incidentKeys.detail(incidentId),
    queryFn: () => api.get<IncidentDetail>(`/trust/incidents/${incidentId}`),
    enabled: Boolean(incidentId),
  });
  const incident = detail.data && detail.data.id === incidentId ? detail.data : undefined;

  const setStatus = async (status: IncidentStatus) => {
    if (!incident) return;
    setBusy(status);
    try {
      await api.patch(`/trust/incidents/${incident.id}`, { status });
      await queryClient.invalidateQueries({ queryKey: incidentKeys.all });
      toast.success(`${incidentNumber(incident.number)} is now ${status}`);
    } catch (error) {
      toast.error("Could not update the incident", { description: errorMessage(error) });
    } finally {
      setBusy(null);
    }
  };

  const deadlines = Object.entries(incident?.deadlines ?? {});
  return (
    <Sheet
      open={Boolean(incidentId)}
      onOpenChange={(open) => { if (!open) onClose(); }}
      title={incident ? <span className="flex items-center gap-2"><span className="num text-ink-3">{incidentNumber(incident.number)}</span> {incident.title}</span> : "Incident"}
      description={incident ? `Aware since ${fmtDateTime(incident.aware_at)}` : undefined}
      footer={incident && canManage ? (
        <>{NEXT_STATUS[incident.status].map((next) => (
          <Button key={next.value} variant={next.value === "closed" || next.value === "open" ? "secondary" : "primary"} loading={busy === next.value} disabled={busy !== null} onClick={() => void setStatus(next.value)}>{next.label}</Button>
        ))}</>
      ) : undefined}
    >
      {incidentId && !incident && detail.isPending && <div className="space-y-3" aria-busy="true" aria-label="Loading incident"><Skeleton className="h-6 w-1/2" /><Skeleton className="h-24 w-full" /><Skeleton className="h-32 w-full" /></div>}
      {detail.error && !incident && (
        <Callout tone="neg" title="Could not load this incident">{errorMessage(detail.error)}<div className="mt-2"><Button size="sm" onClick={() => void detail.refetch()}>Try again</Button></div></Callout>
      )}
      {incident && (
        <div className="space-y-6">
          <div className="flex flex-wrap items-center gap-2">
            <StatusBadge status={incident.status} />
            <Badge tone={SEVERITY_TONE[incident.severity]}>{incident.severity}</Badge>
            {incident.source === "automated" && <Badge>Opened automatically</Badge>}
          </div>
          {incident.description && <p className="whitespace-pre-wrap break-words text-sm leading-relaxed text-ink-2">{incident.description}</p>}
          <DescriptionList items={[
            { label: "Response due", value: fmtDateTime(incident.response_due_at) },
            { label: "Personal data affected", value: incident.personal_data_affected === null ? "Not assessed yet" : incident.personal_data_affected ? "Yes" : "No" },
            ...(incident.contained_at ? [{ label: "Contained", value: fmtDateTime(incident.contained_at) }] : []),
            ...(incident.closed_at ? [{ label: "Closed", value: fmtDateTime(incident.closed_at) }] : []),
          ]} />

          {deadlines.length > 0 && (
            <section className="space-y-3">
              <h3 className="eyebrow">Reporting deadlines</h3>
              {deadlines.map(([key, deadline]) => (
                <div key={key} className="rounded-[12px] border border-line p-3.5">
                  <div className="flex flex-wrap items-center gap-2">
                    <p className="text-[13.5px] font-semibold text-ink">{deadline.authority ?? key.toUpperCase()}</p>
                    {deadline.verification_status !== "verified" && <Badge tone="warn">Unverified — confirm with your CA</Badge>}
                    {deadline.in_force === false && <Badge>Not yet in force{deadline.commencement_date ? ` (from ${deadline.commencement_date})` : ""}</Badge>}
                  </div>
                  {deadline.citation && <p className="mt-0.5 text-xs text-ink-3">{deadline.citation.source_ref}</p>}
                  <ul className="mt-2 space-y-1.5 text-[13px] text-ink-2">
                    {deadline.milestones.map((m) => (
                      <li key={m.key} className="flex items-start justify-between gap-4"><span className="min-w-0">{m.label}</span><span className="num shrink-0 text-ink">{m.due_at ? fmtDateTime(m.due_at) : "—"}</span></li>
                    ))}
                  </ul>
                </div>
              ))}
            </section>
          )}

          <section className="space-y-3">
            <h3 className="eyebrow">Timeline</h3>
            <ol className="space-y-3">
              {incident.timeline.map((entry) => (
                <li key={entry.id} className="border-l-2 border-line pl-3">
                  <p className="whitespace-pre-wrap break-words text-[13px] leading-relaxed text-ink">{entry.message}</p>
                  <p className="text-xs text-ink-3">{titleCase(entry.kind)} · {fmtDateTime(entry.at)}{entry.actor_kind !== "user" ? " · automatic" : ""}</p>
                </li>
              ))}
            </ol>
          </section>
        </div>
      )}
    </Sheet>
  );
}

/** The incident register: what went wrong, when the workspace became aware, and where the response stands. */
export function IncidentsTab() {
  const { can } = useSession();
  const now = useNow();
  const canManage = can("trust.manage");
  const [creating, setCreating] = useState<number | null>(null);
  const [openId, setOpenId] = useState<string | null>(null);
  const incidents = useQuery({ queryKey: incidentKeys.all, queryFn: () => api.get<{ items: Incident[]; total: number }>("/trust/incidents", { limit: 100 }) });
  const rows = incidents.data?.items ?? [];
  const button = canManage ? <Button variant="primary" icon={<Plus className="h-4 w-4" />} onClick={() => setCreating(Date.now())}>Open incident</Button> : undefined;

  if (isUnavailable(incidents.error)) {
    return (
      <Card>
        <EmptyState icon={<Siren className="h-5 w-5" />} title="The incident register is not available on this server yet"
          description="It is part of the audit service, which this deployment is not running. Until it is, record incidents outside the app and revoke sessions or keys from the other tabs." />
      </Card>
    );
  }

  return (
    <div className="space-y-4">
      <Card>
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-line px-5 py-3">
          <p className="min-w-0 max-w-2xl flex-1 basis-60 text-[13px] leading-relaxed text-ink-3">
            Security problems being handled, with the moment you became aware — the start of any statutory reporting clock.
          </p>
          {button}
        </div>
        <DataState
          loading={incidents.isPending}
          error={incidents.error}
          onRetry={() => void incidents.refetch()}
          empty={rows.length === 0}
          emptyState={<EmptyState icon={<Siren className="h-5 w-5" />} title="No incidents" description="Nothing has been raised. If you suspect a breach — a lost device, a leaked key, an unexpected entry — open an incident so the response is on record." action={button} />}
        >
          <Table>
            <THead>
              <tr><Th>Incident</Th><Th>Severity</Th><Th className="hidden sm:table-cell">Aware</Th><Th className="hidden md:table-cell">Response due</Th><Th>Status</Th></tr>
            </THead>
            <tbody>
              {rows.map((incident) => {
                const live = incident.status === "open";
                const overdue = live && new Date(incident.response_due_at).getTime() <= now;
                return (
                  <Tr key={incident.id} interactive onClick={() => setOpenId(incident.id)} aria-label={`Open ${incidentNumber(incident.number)}: ${incident.title}`}>
                    <Td><span className="num mr-2 text-ink-3">{incidentNumber(incident.number)}</span><span className="break-words font-medium text-ink">{incident.title}</span></Td>
                    <Td><Badge tone={SEVERITY_TONE[incident.severity]}>{incident.severity}</Badge></Td>
                    <Td muted className="hidden whitespace-nowrap sm:table-cell">{relativeTime(incident.aware_at)}</Td>
                    <Td className="hidden whitespace-nowrap md:table-cell">
                      {live ? <span className={overdue ? "font-medium text-neg" : "text-ink-2"}>{overdue ? "Overdue · " : ""}{fmtDateTime(incident.response_due_at)}</span> : <span className="text-ink-3">—</span>}
                    </Td>
                    <Td><StatusBadge status={incident.status} /></Td>
                  </Tr>
                );
              })}
            </tbody>
          </Table>
        </DataState>
      </Card>
      {creating !== null && canManage && <OpenIncidentDialog key={creating} onClose={() => setCreating(null)} />}
      <IncidentSheet incidentId={openId} onClose={() => setOpenId(null)} canManage={canManage} />
    </div>
  );
}
