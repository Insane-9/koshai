"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Archive, Download, Trash2 } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { FormError, LockHint } from "@/components/org/shared";
import { formErrors } from "@/components/org/types";
import { Button } from "@/components/ui/button";
import { Badge, Callout, Card, CardBody, CardHeader, StatusBadge } from "@/components/ui/card";
import { ConfirmDialog } from "@/components/ui/confirm";
import { Field, Input } from "@/components/ui/input";
import { Dialog } from "@/components/ui/overlay";
import { DataState, Table, Td, Th, THead, Tr } from "@/components/ui/table";
import { api, errorMessage, type Page as Paged } from "@/lib/api";
import { fmtDateTime, shortHash } from "@/lib/format";
import { useSession } from "@/lib/session";
import { auditKeys, type Offboarding, type WorkspaceExport } from "./types";

const size = (bytes: number | null) => (bytes === null ? "—" : bytes > 1_048_576 ? `${(bytes / 1_048_576).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1024))} KB`);

/** Workspace export and the crypto-shred offboarding flow (owner, step-up). */
export function LifecycleTab() {
  const { can, session } = useSession();
  const queryClient = useQueryClient();
  const manage = can("trust.manage") && session?.role !== "auditor";
  const workspaceName = session?.workspace?.name ?? "";
  const [dialog, setDialog] = useState<"request" | "confirm" | "cancel" | null>(null);
  const [downloading, setDownloading] = useState<string | null>(null);
  const exports = useQuery({ queryKey: auditKeys.exports, queryFn: () => api.get<Paged<WorkspaceExport>>("/trust/exports"), refetchInterval: (q) => (q.state.data?.items.some((e) => e.status === "queued") ? 5000 : false) });
  const off = useQuery({ queryKey: auditKeys.offboarding, queryFn: () => api.get<Offboarding>("/trust/offboarding") });
  const sync = () => void queryClient.invalidateQueries({ queryKey: ["trust"] });
  const request = useMutation({
    mutationFn: () => api.post("/trust/exports"),
    onSuccess: () => { sync(); toast.success("Export queued — it appears here when ready"); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const cancel = useMutation({
    mutationFn: (id: string) => api.post(`/trust/offboarding/${id}/cancel`),
    onSuccess: () => { sync(); setDialog(null); toast.success("Deletion cancelled"); },
  });
  const download = async (id: string) => {
    setDownloading(id);
    try { await api.download(`/trust/exports/${id}/download`, undefined, "koshai-export.zip"); } catch (e) { toast.error(errorMessage(e)); } finally { setDownloading(null); }
  };
  const pending = off.data?.pending ?? null;
  return (
    <div className="space-y-5">
      <Card>
        <CardHeader title="Export all data" description="A complete archive of this workspace — books, documents and audit trail — for your records or to move elsewhere."
          action={manage ? <Button size="sm" icon={<Archive className="h-3.5 w-3.5" />} loading={request.isPending} onClick={() => request.mutate()}>Request export</Button> : undefined} />
        <DataState loading={exports.isPending} error={exports.error} onRetry={() => exports.refetch()} empty={(exports.data?.items ?? []).length === 0}
          emptyState={<p className="px-5 pb-5 text-sm text-ink-3">No exports yet.</p>}>
          <Table>
            <THead><tr><Th>Requested</Th><Th>By</Th><Th>Status</Th><Th>Size</Th><Th>Checksum</Th><Th /></tr></THead>
            <tbody>
              {(exports.data?.items ?? []).map((e) => (
                <Tr key={e.id}>
                  <Td>{fmtDateTime(e.requested_at)}</Td>
                  <Td muted>{e.requested_by_name ?? "—"}</Td>
                  <Td><StatusBadge status={e.status} />{e.error && <span className="block text-xs text-neg">{e.error}</span>}</Td>
                  <Td muted>{size(e.size_bytes)}</Td>
                  <Td>{e.sha256 ? <span className="code text-xs text-ink-3">{shortHash(e.sha256, 10)}</span> : "—"}</Td>
                  <Td className="text-right">{manage && e.status === "ready" && <Button size="sm" icon={<Download className="h-3.5 w-3.5" />} loading={downloading === e.id} onClick={() => void download(e.id)}>Download</Button>}</Td>
                </Tr>
              ))}
            </tbody>
          </Table>
        </DataState>
        {manage && <p className="px-5 pb-4 text-xs text-ink-3"><LockHint>Requesting and downloading ask for your authenticator code</LockHint></p>}
      </Card>

      <Card className="border-neg/30">
        <CardHeader title="Delete this workspace" description="Destroys the encryption keys for every record, so the data can never be read again — including from backups." />
        <CardBody className="space-y-3">
          <DataState loading={off.isPending} error={off.error} onRetry={() => off.refetch()} empty={false} emptyState={null}>
            {pending ? (
              <>
                <Callout tone="neg" title="Deletion requested">
                  {pending.requested_by_name ?? "An owner"} asked on {fmtDateTime(pending.requested_at)}. It can be confirmed from {fmtDateTime(pending.confirm_after)} and lapses on {fmtDateTime(pending.expires_at)}. Every owner was told.
                </Callout>
                {manage && (
                  <div className="flex flex-wrap gap-2">
                    <Button onClick={() => setDialog("cancel")}>Cancel deletion</Button>
                    <Button variant="danger" icon={<Trash2 className="h-4 w-4" />} disabled={!pending.can_confirm} onClick={() => setDialog("confirm")}
                      title={pending.can_confirm ? undefined : "The waiting period has not passed yet"}>Delete permanently</Button>
                    {!pending.can_confirm && <Badge tone="warn">Waiting period</Badge>}
                  </div>
                )}
              </>
            ) : manage ? (
              <>
                <p className="text-sm text-ink-2">Export your data first. After you ask, there is a waiting period before anyone can confirm, and every owner is told.</p>
                <Button variant="danger" icon={<Trash2 className="h-4 w-4" />} onClick={() => setDialog("request")}>Request deletion</Button>
              </>
            ) : <p className="text-sm text-ink-3">No deletion has been requested.</p>}
          </DataState>
        </CardBody>
      </Card>
      {dialog === "request" && <TypeNameDialog mode="request" workspaceName={workspaceName} onClose={() => setDialog(null)} />}
      {dialog === "confirm" && pending && <TypeNameDialog mode="confirm" requestId={pending.id} acknowledgement={off.data?.acknowledgement ?? ""} workspaceName={workspaceName} onClose={() => setDialog(null)} />}
      {dialog === "cancel" && pending && (
        <ConfirmDialog open tone="primary" onOpenChange={(o) => { if (!o) setDialog(null); }} title="Cancel the deletion?" description="The workspace stays as it is."
          confirmLabel="Cancel deletion" cancelLabel="Keep request" busy={cancel.isPending} error={cancel.error ? errorMessage(cancel.error) : null} onConfirm={() => cancel.mutate(pending.id)}>
          <p className="text-sm text-ink-2">{workspaceName}</p>
        </ConfirmDialog>
      )}
    </div>
  );
}

function TypeNameDialog({ mode, workspaceName, requestId, acknowledgement = "", onClose }: {
  mode: "request" | "confirm"; workspaceName: string; requestId?: string; acknowledgement?: string; onClose: () => void;
}) {
  const queryClient = useQueryClient();
  const [name, setName] = useState("");
  const [ack, setAck] = useState("");
  const run = useMutation({
    mutationFn: () => mode === "request"
      ? api.post("/trust/offboarding", { workspace_name: name })
      : api.post(`/trust/offboarding/${requestId}/confirm`, { workspace_name: name, acknowledgement: ack }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["trust"] });
      toast.success(mode === "request" ? "Deletion requested — every owner has been told" : "Workspace deleted");
      onClose();
      // A full reload, not a router push: the deleted workspace's cached data must not survive in memory.
      // eslint-disable-next-line @next/next/no-location-assign-relative-destination
      if (mode === "confirm") window.location.assign("/login");
    },
  });
  const errors = formErrors(run.error, ["workspace_name", "acknowledgement"]);
  const valid = name === workspaceName && (mode === "request" || ack.trim() === acknowledgement);
  return (
    <Dialog open onOpenChange={(o) => { if (!o && !run.isPending) onClose(); }} title={mode === "request" ? "Request deletion of this workspace" : "Delete this workspace permanently"}
      description={mode === "request" ? "Nothing is deleted yet. After the waiting period an owner must confirm." : "This cannot be undone. The data becomes unreadable for everyone, including KoshAI."}
      footer={<><LockHint className="mr-auto" /><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="danger" disabled={!valid} loading={run.isPending} onClick={() => run.mutate()}>{mode === "request" ? "Request deletion" : "Delete permanently"}</Button></>}>
      <div className="space-y-3">
        <Field label={<>Type the workspace name, <span className="font-semibold text-ink">{workspaceName}</span></>} error={errors.fields.workspace_name}>
          {(p) => <Input {...p} autoComplete="off" value={name} onChange={(e) => setName(e.target.value)} />}
        </Field>
        {mode === "confirm" && (
          <Field label={<>Type: <span className="font-semibold text-ink">{acknowledgement}</span></>} error={errors.fields.acknowledgement}>
            {(p) => <Input {...p} autoComplete="off" value={ack} onChange={(e) => setAck(e.target.value)} />}
          </Field>
        )}
        <FormError message={errors.general} />
      </div>
    </Dialog>
  );
}
