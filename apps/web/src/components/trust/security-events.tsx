"use client";

import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import { CircleCheck, ShieldAlert, ShieldCheck } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Badge, Card, EmptyState, StatusBadge } from "@/components/ui/card";
import { Field, Textarea } from "@/components/ui/input";
import { Dialog, Segmented } from "@/components/ui/overlay";
import { DataState, Pagination, Table, Td, Th, THead, Tr } from "@/components/ui/table";
import { Tooltip } from "@/components/ui/tooltip";
import { api, errorMessage } from "@/lib/api";
import { fmtDateTime, relativeTime, titleCase } from "@/lib/format";
import { useSession } from "@/lib/session";
import { isUnavailable } from "./types";

export interface SecurityEvent {
  id: number;
  at: string;
  kind: string;
  severity: "info" | "low" | "medium" | "high" | "critical" | string;
  user_id: string | null;
  ip: string | null;
  detail: Record<string, unknown> | null;
  resolution_note: string | null;
  resolved_at: string | null;
}

export const securityEventKeys = {
  all: ["trust", "events"] as const,
  list: (unresolved: boolean, offset: number) => ["trust", "events", unresolved, offset] as const,
};

const KIND_LABELS: Record<string, string> = {
  new_device: "Sign-in from a new device",
  rls_violation: "Blocked attempt to read another workspace’s data",
  mass_export: "Unusually large export",
  bank_change_attempt: "Vendor bank details change attempted",
  chain_mismatch: "Ledger hash chain mismatch",
};
export const securityEventLabel = (kind: string) => KIND_LABELS[kind] ?? titleCase(kind);

const LIMIT = 50;
type Filter = "open" | "all";

/** Things the system noticed on its own. Each one stays open until someone records what it was. */
export function SecurityEventsTab() {
  const { can } = useSession();
  const queryClient = useQueryClient();
  const canManage = can("trust.manage");
  const [filter, setFilter] = useState<Filter>("open");
  const [offset, setOffset] = useState(0);
  const [resolving, setResolving] = useState<SecurityEvent | null>(null);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  const events = useQuery({
    queryKey: securityEventKeys.list(filter === "open", offset),
    queryFn: () => api.get<{ items: SecurityEvent[]; total: number }>("/trust/events", { unresolved_only: filter === "open", limit: LIMIT, offset }),
    placeholderData: keepPreviousData,
  });
  const rows = events.data?.items ?? [];

  const resolve = async () => {
    if (!resolving) return;
    setBusy(true);
    setProblem(null);
    try {
      await api.post(`/trust/events/${resolving.id}/resolve`, { note: note.trim() });
      await queryClient.invalidateQueries({ queryKey: securityEventKeys.all });
      toast.success("Event resolved", { description: "Your note is kept with it and in the audit log." });
      setResolving(null);
    } catch (error) {
      setProblem(errorMessage(error));
    } finally {
      setBusy(false);
    }
  };

  if (isUnavailable(events.error)) {
    return (
      <Card>
        <EmptyState icon={<ShieldAlert className="h-5 w-5" />} title="Security events are not available on this server yet"
          description="Automatic detection is part of the audit service, which this deployment is not running. Sign-in history under Sessions is complete in the meantime." />
      </Card>
    );
  }

  return (
    <div className="space-y-4">
      <Card>
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-line px-5 py-3">
          <p className="min-w-0 max-w-2xl flex-1 basis-60 text-[13px] leading-relaxed text-ink-3">
            What the system flagged by itself: new devices, blocked cross-workspace reads, large exports, integrity failures. Resolve each with a note saying what it was.
          </p>
          <Segmented<Filter> size="sm" value={filter} onChange={(value) => { setFilter(value); setOffset(0); }}
            options={[{ value: "open", label: "Unresolved" }, { value: "all", label: "All" }]} />
        </div>
        <DataState
          loading={events.isPending}
          error={events.error}
          onRetry={() => void events.refetch()}
          empty={rows.length === 0}
          emptyState={
            filter === "open"
              ? <EmptyState icon={<ShieldCheck className="h-5 w-5" />} title="Nothing waiting for review" description="Every security event has been looked at. New ones appear here as they happen."
                  action={<Button onClick={() => setFilter("all")}>Show resolved events</Button>} />
              : <EmptyState icon={<ShieldAlert className="h-5 w-5" />} title="No security events recorded" description="Sign-ins from new devices, blocked access attempts and integrity checks are logged here automatically." />
          }
        >
          <Table>
            <THead>
              <tr>
                <Th>Event</Th>
                <Th>Severity</Th>
                <Th className="hidden md:table-cell">IP address</Th>
                <Th className="hidden sm:table-cell">When</Th>
                <Th>Status</Th>
              </tr>
            </THead>
            <tbody>
              {rows.map((event) => (
                <Tr key={event.id}>
                  <Td>
                    <p className="text-ink">{securityEventLabel(event.kind)}</p>
                    {event.resolution_note && <p className="mt-0.5 max-w-md break-words text-xs text-ink-3">Note: {event.resolution_note}</p>}
                    <p className="mt-0.5 text-xs text-ink-3 sm:hidden">{relativeTime(event.at)}</p>
                  </Td>
                  <Td><StatusBadge status={event.severity} /></Td>
                  <Td className="code hidden text-[12.5px] text-ink-2 md:table-cell">{event.ip ?? "—"}</Td>
                  <Td muted className="hidden whitespace-nowrap sm:table-cell">
                    <Tooltip content={fmtDateTime(event.at)}><time dateTime={event.at} tabIndex={0}>{relativeTime(event.at)}</time></Tooltip>
                  </Td>
                  <Td className="whitespace-nowrap">
                    {event.resolved_at ? (
                      <Badge tone="pos"><CircleCheck className="h-3 w-3" /> Resolved</Badge>
                    ) : canManage ? (
                      <Button size="sm" onClick={() => { setNote(""); setProblem(null); setResolving(event); }} aria-label={`Resolve: ${securityEventLabel(event.kind)}`}>Resolve</Button>
                    ) : <Badge tone="warn" dot>Unresolved</Badge>}
                  </Td>
                </Tr>
              ))}
            </tbody>
          </Table>
          <Pagination total={Number(events.data?.total ?? 0)} limit={LIMIT} offset={offset} onChange={setOffset} />
        </DataState>
      </Card>

      <Dialog
        open={resolving !== null}
        onOpenChange={(open) => { if (!open && !busy) setResolving(null); }}
        size="sm"
        title="Resolve this event"
        description="Say what it turned out to be. The note is permanent and visible to auditors."
        footer={
          <>
            <Button variant="ghost" disabled={busy} onClick={() => setResolving(null)}>Cancel</Button>
            <Button variant="primary" loading={busy} disabled={note.trim().length < 3} onClick={() => void resolve()}>Mark resolved</Button>
          </>
        }
      >
        {resolving && (
          <div className="space-y-4">
            <div className="rounded-[10px] border border-line bg-surface-2/50 px-3.5 py-3">
              <p className="text-sm font-medium text-ink">{securityEventLabel(resolving.kind)}</p>
              <p className="mt-0.5 text-xs text-ink-3">{fmtDateTime(resolving.at)}{resolving.ip ? ` · ${resolving.ip}` : ""}</p>
            </div>
            <Field label="What was it?" error={problem}>
              {(props) => <Textarea {...props} value={note} onChange={(e) => setNote(e.target.value)} maxLength={2000} autoFocus placeholder="e.g. Rohan’s new laptop — confirmed with him" />}
            </Field>
          </div>
        )}
      </Dialog>
    </div>
  );
}
