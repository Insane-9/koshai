"use client";

import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Archive, Pencil, Plus, Power, PowerOff, Sparkles, Workflow as WorkflowIcon } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { Fact, FormError, LockHint } from "@/components/org/shared";
import { formErrors } from "@/components/org/types";
import { Button } from "@/components/ui/button";
import { Badge, Callout, Card, EmptyState, StatusBadge } from "@/components/ui/card";
import { ConfirmDialog } from "@/components/ui/confirm";
import { Field, Input, Select, Textarea } from "@/components/ui/input";
import { Dialog, Segmented, Sheet } from "@/components/ui/overlay";
import { DataState, Pagination, Table, Td, Th, THead, Tr } from "@/components/ui/table";
import { DictateButton } from "@/components/voice/dictate-button";
import { api, errorMessage, type Page as Paged } from "@/lib/api";
import { fmtDateTime, relativeTime } from "@/lib/format";
import { useSession } from "@/lib/session";
import { DefinitionEditor, parseDefinition, ProblemList, problemsOf, RenderingView } from "./editor";
import { RunSheet, RunStatus } from "./runs";
import { eventLabel, platformKeys, pretty, type Draft, type Run, type Version, type Workflow, type WorkflowStatus } from "./types";

const LIMIT = 50;
const STATUSES: WorkflowStatus[] = ["draft", "enabled", "disabled", "archived"];

export function WorkflowsTab({ openId, onOpen, onCreate }: { openId: string | null; onOpen: (id: string | null) => void; onCreate: (() => void) | null }) {
  const [status, setStatus] = useState("");
  const [offset, setOffset] = useState(0);
  const list = useQuery({
    queryKey: platformKeys.workflows(status, offset),
    queryFn: () => api.get<Paged<Workflow>>("/platform/workflows", { status, limit: LIMIT, offset }),
    placeholderData: keepPreviousData,
  });
  const rows = list.data?.items ?? [];
  return (
    <>
      <Card>
        <div className="flex flex-wrap gap-2 border-b border-line px-5 py-3">
          <Select aria-label="Filter by status" className="w-44" value={status} onChange={(e) => { setStatus(e.target.value); setOffset(0); }}>
            <option value="">Every status</option>{STATUSES.map((s) => <option key={s} value={s}>{s.charAt(0).toUpperCase() + s.slice(1)}</option>)}
          </Select>
        </div>
        <DataState loading={list.isPending} error={list.error} onRetry={() => list.refetch()} empty={rows.length === 0}
          emptyState={<EmptyState icon={<WorkflowIcon className="h-6 w-6" />} title={status ? "No workflows with this status" : "No workflows yet"}
            description="Automate the routine: “when a bill over ₹50,000 is posted, tell the finance manager”. Workflows notify, tag, remind and propose — they never post on their own."
            action={onCreate && !status ? <Button variant="primary" icon={<Plus className="h-4 w-4" />} onClick={onCreate}>New workflow</Button> : undefined} />}>
          <Table>
            <THead><tr><Th>Workflow</Th><Th>Trigger</Th><Th num>Version</Th><Th>Updated</Th><Th>Status</Th></tr></THead>
            <tbody>
              {rows.map((w) => (
                <Tr key={w.id} interactive onClick={() => onOpen(w.id)} aria-label={`Open workflow ${w.name}`}>
                  <Td><span className="font-medium text-ink">{w.name}</span>{w.source === "drafter" && <Badge tone="info" className="ml-2">Drafted from text</Badge>}
                    {w.description && <span className="block text-xs text-ink-3">{w.description}</span>}</Td>
                  <Td>{eventLabel(w.trigger_event)}</Td>
                  <Td num muted>v{w.current_version}</Td>
                  <Td muted>{relativeTime(w.updated_at)}</Td>
                  <Td><StatusBadge status={w.status === "enabled" ? "active" : w.status} /></Td>
                </Tr>
              ))}
            </tbody>
          </Table>
          <Pagination total={list.data?.total ?? 0} limit={LIMIT} offset={offset} onChange={setOffset} />
        </DataState>
      </Card>
      <WorkflowSheet workflowId={openId} onClose={() => onOpen(null)} />
    </>
  );
}

function WorkflowSheet({ workflowId, onClose }: { workflowId: string | null; onClose: () => void }) {
  const { can, session } = useSession();
  const queryClient = useQueryClient();
  const manage = can("platform.workflows.manage") && session?.role !== "auditor";
  const [editing, setEditing] = useState(false);
  const [archiving, setArchiving] = useState(false);
  const [run, setRun] = useState<string | null>(null);
  const [runOffset, setRunOffset] = useState(0);
  const detail = useQuery({ queryKey: platformKeys.workflow(workflowId), queryFn: () => api.get<Workflow>(`/platform/workflows/${workflowId}`), enabled: Boolean(workflowId) });
  const versions = useQuery({ queryKey: platformKeys.versions(workflowId), queryFn: () => api.get<Paged<Version>>(`/platform/workflows/${workflowId}/versions`), enabled: Boolean(workflowId) });
  const runs = useQuery({
    queryKey: platformKeys.runs(workflowId, "", runOffset),
    queryFn: () => api.get<Paged<Run>>(`/platform/workflows/${workflowId}/runs`, { limit: 20, offset: runOffset }),
    enabled: Boolean(workflowId),
  });
  const w = detail.data;
  const sync = () => void queryClient.invalidateQueries({ queryKey: platformKeys.all });
  const status = useMutation({
    mutationFn: (to: "enable" | "disable" | "archive") => api.post<Workflow>(`/platform/workflows/${workflowId}/${to}`, to === "enable" ? undefined : {}),
    onSuccess: (r) => { sync(); setArchiving(false); toast.success(r.status === "enabled" ? "Enabled — it runs on the next matching event" : r.status === "archived" ? "Archived" : "Disabled"); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  return (
    <>
      <Sheet open={Boolean(workflowId)} onOpenChange={(o) => { if (!o) onClose(); }} width="xl" title={w?.name ?? "Workflow"}
        description={w ? `Version ${w.current_version}` : undefined}
        footer={w && manage && w.status !== "archived" && (
          <>
            <Button variant="ghost" icon={<Archive className="h-4 w-4" />} onClick={() => setArchiving(true)}>Archive</Button>
            <Button icon={<Pencil className="h-4 w-4" />} onClick={() => setEditing(true)}>Edit</Button>
            {w.status === "enabled"
              ? <Button icon={<PowerOff className="h-4 w-4" />} loading={status.isPending} onClick={() => status.mutate("disable")}>Disable</Button>
              : <Button variant="primary" icon={<Power className="h-4 w-4" />} loading={status.isPending} onClick={() => status.mutate("enable")}>Enable</Button>}
          </>
        )}>
        <DataState loading={detail.isPending} error={detail.error} onRetry={() => detail.refetch()} empty={!w} emptyState={null}>
          {w && (
            <div className="space-y-5">
              <div className="flex flex-wrap gap-2"><StatusBadge status={w.status === "enabled" ? "active" : w.status} />{w.source === "drafter" && <Badge tone="info">Drafted from text</Badge>}</div>
              {w.status_reason && <Callout tone="warn">{w.status_reason}</Callout>}
              {w.rendering && <RenderingView rendering={w.rendering} />}
              {w.source_text && <Fact label="Asked for">“{w.source_text}”</Fact>}
              <dl className="grid grid-cols-2 gap-4">
                <Fact label="Switched on">{w.enabled_at ? fmtDateTime(w.enabled_at) : "Never"}</Fact>
              </dl>
              {manage && w.status !== "enabled" && <LockHint>Enabling asks for your authenticator code</LockHint>}
              <details className="rounded-[10px] border border-line">
                <summary className="cursor-pointer px-3 py-2 text-[13px] font-medium text-ink-2">For developers: the rule as code</summary>
                <pre className="code max-h-72 overflow-auto border-t border-line px-3 py-2 text-[11px] text-ink-2">{pretty(w.definition)}</pre>
              </details>
              <section>
                <h3 className="eyebrow mb-1.5">Runs</h3>
                <div className="rounded-[10px] border border-line">
                  <DataState loading={runs.isPending} error={runs.error} onRetry={() => runs.refetch()} empty={(runs.data?.items ?? []).length === 0}
                    emptyState={<p className="p-4 text-sm text-ink-3">It has not run yet.</p>}>
                    <Table>
                      <THead><tr><Th>When</Th><Th num>Version</Th><Th num>Attempt</Th><Th>Status</Th></tr></THead>
                      <tbody>
                        {(runs.data?.items ?? []).map((r) => (
                          <Tr key={r.id} interactive onClick={() => setRun(r.id)} aria-label={`Open run from ${fmtDateTime(r.created_at)}`}>
                            <Td>{fmtDateTime(r.created_at)}</Td><Td num muted>v{r.version}</Td><Td num muted>{r.attempt_no}</Td><Td><RunStatus status={r.status} /></Td>
                          </Tr>
                        ))}
                      </tbody>
                    </Table>
                    <Pagination total={runs.data?.total ?? 0} limit={20} offset={runOffset} onChange={setRunOffset} />
                  </DataState>
                </div>
              </section>
              <section>
                <h3 className="eyebrow mb-1.5">Versions</h3>
                <ul className="space-y-1.5 text-[13px]">
                  {(versions.data?.items ?? []).map((v) => (
                    <li key={v.version} className="rounded-[10px] border border-line px-3 py-2"><span className="font-medium text-ink">v{v.version}</span>
                      <span className="text-ink-3"> · {v.created_by_name ?? "—"} · {fmtDateTime(v.created_at)}</span><span className="block text-ink-2">{v.summary}</span></li>
                  ))}
                </ul>
              </section>
            </div>
          )}
        </DataState>
      </Sheet>
      {w && editing && <EditDialog workflow={w} onClose={() => setEditing(false)} />}
      {w && archiving && (
        <ConfirmDialog open onOpenChange={(o) => { if (!o) setArchiving(false); }} title={`Archive ${w.name}?`} description="It stops running and leaves the active list. Its history is kept."
          confirmLabel="Archive" busy={status.isPending} error={status.error ? errorMessage(status.error) : null} onConfirm={() => status.mutate("archive")}>
          <p className="text-sm text-ink-2">{w.name}</p>
        </ConfirmDialog>
      )}
      <RunSheet runId={run} onClose={() => setRun(null)} />
    </>
  );
}

function EditDialog({ workflow, onClose }: { workflow: Workflow; onClose: () => void }) {
  const queryClient = useQueryClient();
  const [name, setName] = useState(workflow.name);
  const [description, setDescription] = useState(workflow.description ?? "");
  const [text, setText] = useState(() => pretty(workflow.definition));
  const parsed = parseDefinition(text);
  const save = useMutation({
    mutationFn: () => api.patch<Workflow>(`/platform/workflows/${workflow.id}`, { name: name.trim(), description: description.trim() || null, definition: parsed.value }),
    onSuccess: (w) => { void queryClient.invalidateQueries({ queryKey: platformKeys.all }); toast.success(`Saved as v${w.current_version}`); onClose(); },
  });
  const errors = formErrors(save.error, ["name", "description"]);
  return (
    <Dialog open size="xl" onOpenChange={(o) => { if (!o && !save.isPending) onClose(); }} title={`Edit ${workflow.name}`}
      description="Saving creates a new version. Runs already in flight finish on the version they started with."
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" disabled={!name.trim() || !parsed.value} loading={save.isPending} onClick={() => save.mutate()}>Save new version</Button></>}>
      <div className="space-y-3">
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Name" error={errors.fields.name}>{(p) => <Input {...p} value={name} maxLength={120} onChange={(e) => setName(e.target.value)} />}</Field>
          <Field label="Description" optional error={errors.fields.description}>{(p) => <Input {...p} value={description} maxLength={1000} onChange={(e) => setDescription(e.target.value)} />}</Field>
        </div>
        <DefinitionEditor text={text} onChange={setText} dryRunPath={`/platform/workflows/${workflow.id}/dry-run`} />
        <ProblemList problems={problemsOf(save.error)} />
        {problemsOf(save.error).length === 0 && <FormError message={errors.general} />}
      </div>
    </Dialog>
  );
}

const STARTER = pretty({
  trigger: { event: "ledger.entry_posted", where: "event.payload.total_minor > 5000000" },
  steps: [{ id: "tell", action: "notify", with: { to: [{ type: "owner" }], title: "Entry of {{ event.payload.total_minor | inr }} posted" } }],
});

export function NewWorkflowDialog({ onClose, onCreated }: { onClose: () => void; onCreated: (id: string) => void }) {
  const queryClient = useQueryClient();
  const [mode, setMode] = useState<"words" | "json">("words");
  const [sentence, setSentence] = useState("");
  const [draft, setDraft] = useState<Draft | null>(null);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [text, setText] = useState(STARTER);
  const drafting = useMutation({
    mutationFn: () => api.post<Draft>("/platform/drafts", { text: sentence.trim() }),
    onSuccess: (d) => {
      setDraft(d);
      if (d.definition && !d.refused) { setText(pretty(d.definition)); if (!name.trim() && d.name) setName(d.name); }
    },
  });
  const parsed = parseDefinition(text);
  const save = useMutation({
    mutationFn: () => api.post<Workflow>("/platform/workflows", {
      name: name.trim(), description: description.trim() || null, definition: parsed.value,
      source: draft && !draft.refused && mode === "words" ? "drafter" : "manual", source_text: draft && mode === "words" ? draft.text : null,
    }),
    onSuccess: (w) => { void queryClient.invalidateQueries({ queryKey: platformKeys.all }); toast.success("Saved as a draft — enable it when ready"); onCreated(w.id); },
  });
  const errors = formErrors(save.error, ["name", "description"]);
  const haveDefinition = mode === "json" || Boolean(draft?.definition && !draft.refused);
  return (
    <Dialog open size="xl" onOpenChange={(o) => { if (!o && !save.isPending) onClose(); }} title="New workflow"
      description="Say or type the rule. It stays off until you try it and switch it on."
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" disabled={!name.trim() || !parsed.value || !haveDefinition} loading={save.isPending} onClick={() => save.mutate()}>Save draft</Button></>}>
      <div className="space-y-4" data-no-voice>
        <Segmented value={mode} onChange={setMode} options={[{ value: "words", label: "Describe it" }, { value: "json", label: "Advanced" }]} />
        {mode === "words" && (
          <div className="space-y-2">
            <Field label="What should happen?" hint="English or Hinglish. The draft is checked by rules; nothing is saved until you save it.">
              {(p) => (
                <div className="relative">
                  <Textarea {...p} rows={2} value={sentence} maxLength={2000} onChange={(e) => setSentence(e.target.value)} placeholder="When a bill over ₹50,000 is posted, tell me and the finance manager" autoFocus className="pr-12" />
                  <DictateButton value={sentence} onChange={setSentence} maxLength={2000} disabled={drafting.isPending} className="absolute bottom-2 right-2 h-8 w-8" />
                </div>
              )}
            </Field>
            <Button size="sm" icon={<Sparkles className="h-3.5 w-3.5" />} disabled={!sentence.trim()} loading={drafting.isPending} onClick={() => drafting.mutate()}>Draft it</Button>
            {drafting.error && <FormError message={errorMessage(drafting.error)} />}
            {draft && (
              <div className="space-y-2">
                <div className="flex flex-wrap items-center gap-2"><Badge tone="info">Draft</Badge><span className="text-xs text-ink-3">{draft.message}</span></div>
                {draft.refused && <Callout tone="warn" title="Not drafted">{draft.problems.map((p) => p.message).join(" ") || draft.message}</Callout>}
                {!draft.refused && <ProblemList problems={draft.problems} />}
                              </div>
            )}
          </div>
        )}
        {haveDefinition && (
          <>
            <div className="grid gap-3 sm:grid-cols-2">
              <Field label="Name" error={errors.fields.name}>{(p) => <Input {...p} value={name} maxLength={120} onChange={(e) => setName(e.target.value)} />}</Field>
              <Field label="Description" optional error={errors.fields.description}>{(p) => <Input {...p} value={description} maxLength={1000} onChange={(e) => setDescription(e.target.value)} />}</Field>
            </div>
            <DefinitionEditor text={text} onChange={setText} startOpen={mode === "json"} />
          </>
        )}
        <ProblemList problems={problemsOf(save.error)} />
        {problemsOf(save.error).length === 0 && <FormError message={errors.general} />}
      </div>
    </Dialog>
  );
}

