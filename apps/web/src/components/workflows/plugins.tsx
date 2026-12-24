"use client";

import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Copy, KeyRound, Pause, Play, Plug, Repeat, Send, Trash2 } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { Fact, FormError, LockHint } from "@/components/org/shared";
import { formErrors } from "@/components/org/types";
import { Button } from "@/components/ui/button";
import { Badge, Callout, Card, CardHeader, EmptyState, StatusBadge } from "@/components/ui/card";
import { ConfirmDialog } from "@/components/ui/confirm";
import { Field, Input, Textarea } from "@/components/ui/input";
import { Dialog, Sheet } from "@/components/ui/overlay";
import { PlainFacts } from "@/components/ui/plain-facts";
import { DataState, Pagination, Table, Td, Th, THead, Tr } from "@/components/ui/table";
import { api, errorMessage, type Page as Paged } from "@/lib/api";
import { fmtDateTime, relativeTime } from "@/lib/format";
import { platformKeys, type Catalogue, type ConsentSummary, type Delivery, type Manifest, type Plugin } from "./types";

/* --------------------------------- catalogue --------------------------------- */

export function CatalogueTab() {
  const cat = useQuery({ queryKey: platformKeys.catalogue, queryFn: () => api.get<Catalogue>("/platform/catalogue"), staleTime: 5 * 60_000 });
  const c = cat.data;
  return (
    <DataState loading={cat.isPending} error={cat.error} onRetry={() => cat.refetch()} empty={!c} emptyState={null}>
      {c && (
        <div className="grid gap-5 lg:grid-cols-2">
          <Card>
            <CardHeader title={`Events (${c.events.length})`} description="What can start a workflow, and the fields its payload carries." />
            <ul className="divide-y divide-line/70 border-t border-line">
              {c.events.map((e) => (
                <li key={e.type} className="px-5 py-3">
                  <div className="flex flex-wrap items-center gap-2"><span className="font-medium text-ink">{e.title}</span><span className="code text-xs text-ink-3">{e.type}</span>{!e.documented && <Badge>Observed</Badge>}</div>
                  <p className="text-[13px] text-ink-3">{e.description}</p>
                  {e.payload.length > 0 && <p className="mt-1 text-xs text-ink-3">{e.payload.map((f) => <span key={f.field} className="mr-2 inline-block" title={f.description}><span className="code text-ink-2">{f.field}</span> {f.type}</span>)}</p>}
                </li>
              ))}
            </ul>
          </Card>
          <Card>
            <CardHeader title={`Actions (${c.actions.length})`} description={c.unsafe_actions} />
            <ul className="divide-y divide-line/70 border-t border-line">
              {c.actions.map((a) => (
                <li key={a.name} className="px-5 py-3">
                  <div className="flex flex-wrap items-center gap-2"><span className="font-medium text-ink">{a.title}</span><span className="code text-xs text-ink-3">{a.name}</span><Badge>{a.required_permission}</Badge></div>
                  <p className="text-[13px] text-ink-3">{a.description}</p>
                  {a.params_schema.properties && <p className="mt-1 text-xs text-ink-3">Parameters: {Object.keys(a.params_schema.properties).map((k) => <span key={k} className="code mr-1.5 text-ink-2">{k}{a.params_schema.required?.includes(k) ? "*" : ""}</span>)}</p>}
                </li>
              ))}
            </ul>
          </Card>
        </div>
      )}
    </DataState>
  );
}

/* ---------------------------------- plugins ---------------------------------- */

function Secret({ label, value }: { label: string; value: string }) {
  return (
    <div className="space-y-1">
      <span className="eyebrow">{label}</span>
      <div className="flex items-center gap-2 rounded-[8px] border border-line bg-surface-2 px-3 py-2">
        <code className="code min-w-0 flex-1 break-all text-xs text-ink">{value}</code>
        <Button size="icon" variant="ghost" aria-label={`Copy ${label}`} onClick={() => void navigator.clipboard.writeText(value).then(() => toast.success("Copied"))}><Copy className="h-4 w-4" /></Button>
      </div>
    </div>
  );
}

/** Shown exactly once after install or rotation; not dismissible by accident. */
function SecretsDialog({ secrets, onClose }: { secrets: { api_key?: string; signing_secret: string; notice: string }; onClose: () => void }) {
  return (
    <Dialog open dismissible={false} onOpenChange={() => undefined} title="Store these now" description={secrets.notice}
      footer={<Button variant="primary" onClick={onClose}>I have stored them</Button>}>
      <div className="space-y-3">
        {secrets.api_key && <Secret label="API key" value={secrets.api_key} />}
        <Secret label="Webhook signing secret" value={secrets.signing_secret} />
      </div>
    </Dialog>
  );
}

export function PluginsTab({ openId, onOpen, installing, onInstallClose }: { openId: string | null; onOpen: (id: string | null) => void; installing: boolean; onInstallClose: () => void }) {
  const list = useQuery({ queryKey: platformKeys.plugins, queryFn: () => api.get<Paged<Plugin>>("/platform/plugins") });
  const rows = list.data?.items ?? [];
  return (
    <>
      <Card>
        <DataState loading={list.isPending} error={list.error} onRetry={() => list.refetch()} empty={rows.length === 0}
          emptyState={<EmptyState icon={<Plug className="h-6 w-6" />} title="No plugins" description="A plugin receives signed webhooks for the events it declares, and gets a read-only API key for the scopes you approve." />}>
          <Table>
            <THead><tr><Th>Plugin</Th><Th>Endpoint</Th><Th>Scopes</Th><Th>Status</Th></tr></THead>
            <tbody>
              {rows.map((p) => (
                <Tr key={p.id} interactive onClick={() => onOpen(p.id)} aria-label={`Open plugin ${p.display_name}`}>
                  <Td><span className="font-medium text-ink">{p.display_name}</span> <span className="text-xs text-ink-3">v{p.version} · {p.publisher}</span></Td>
                  <Td><span className="code text-xs break-all">{p.endpoint_url}</span></Td>
                  <Td muted>{p.scopes.join(", ") || "None"}</Td>
                  <Td><StatusBadge status={p.status} />{p.consecutive_failures > 0 && <span className="block text-xs text-warn">{p.consecutive_failures} failed in a row</span>}</Td>
                </Tr>
              ))}
            </tbody>
          </Table>
        </DataState>
      </Card>
      <PluginSheet pluginId={openId} onClose={() => onOpen(null)} />
      {installing && <InstallDialog onClose={onInstallClose} onInstalled={(id) => { onInstallClose(); onOpen(id); }} />}
    </>
  );
}

type PluginAction = "suspend" | "rotate" | "delete" | null;

function PluginSheet({ pluginId, onClose }: { pluginId: string | null; onClose: () => void }) {
  const queryClient = useQueryClient();
  const [action, setAction] = useState<PluginAction>(null);
  const [secret, setSecret] = useState<{ signing_secret: string; notice: string } | null>(null);
  const [offset, setOffset] = useState(0);
  const [reason, setReason] = useState("");
  const [delivery, setDelivery] = useState<string | null>(null);
  const detail = useQuery({ queryKey: platformKeys.plugin(pluginId), queryFn: () => api.get<Plugin>(`/platform/plugins/${pluginId}`), enabled: Boolean(pluginId) });
  const deliveries = useQuery({
    queryKey: platformKeys.deliveries(pluginId, offset),
    queryFn: () => api.get<Paged<Delivery>>(`/platform/plugins/${pluginId}/deliveries`, { limit: 25, offset }),
    enabled: Boolean(pluginId),
    placeholderData: keepPreviousData,
  });
  const p = detail.data;
  const sync = () => void queryClient.invalidateQueries({ queryKey: platformKeys.all });
  const run = useMutation({
    mutationFn: async (what: "suspend" | "resume" | "rotate" | "delete" | "test") => {
      if (what === "delete") return api.delete(`/platform/plugins/${pluginId}`);
      if (what === "test") return api.post(`/platform/plugins/${pluginId}/test-delivery`);
      if (what === "rotate") return api.post<{ signing_secret: string; notice: string }>(`/platform/plugins/${pluginId}/rotate-secret`);
      return api.post(`/platform/plugins/${pluginId}/${what}`, what === "suspend" && reason.trim() ? { reason: reason.trim() } : undefined);
    },
    onSuccess: (res, what) => {
      sync();
      setAction(null);
      if (what === "rotate") setSecret(res as { signing_secret: string; notice: string });
      else if (what === "delete") { toast.success("Plugin removed and its API key revoked"); onClose(); }
      else toast.success(what === "test" ? "Test delivery queued" : what === "suspend" ? "Suspended — deliveries and its API key are paused" : "Resumed");
    },
    onError: (e, what) => { if (what === "test" || what === "resume") toast.error(errorMessage(e)); },
  });
  return (
    <>
      <Sheet open={Boolean(pluginId)} onOpenChange={(o) => { if (!o) onClose(); }} width="xl" title={p?.display_name ?? "Plugin"} description={p ? `${p.name} v${p.version} · ${p.publisher}` : undefined}
        footer={p && (
          <>
            <Button variant="ghost" icon={<Trash2 className="h-4 w-4" />} onClick={() => setAction("delete")}>Remove</Button>
            <Button icon={<KeyRound className="h-4 w-4" />} onClick={() => setAction("rotate")}>Rotate secret</Button>
            {p.status === "active"
              ? <Button icon={<Pause className="h-4 w-4" />} onClick={() => setAction("suspend")}>Suspend</Button>
              : <Button icon={<Play className="h-4 w-4" />} loading={run.isPending && run.variables === "resume"} onClick={() => run.mutate("resume")}>Resume</Button>}
            <Button variant="primary" icon={<Send className="h-4 w-4" />} disabled={p.status !== "active"} loading={run.isPending && run.variables === "test"} onClick={() => run.mutate("test")}>Send test</Button>
          </>
        )}>
        <DataState loading={detail.isPending} error={detail.error} onRetry={() => detail.refetch()} empty={!p} emptyState={null}>
          {p && (
            <div className="space-y-5">
              <StatusBadge status={p.status} />
              {p.suspended_reason && <Callout tone="warn" title={`Suspended ${p.suspended_at ? relativeTime(p.suspended_at) : ""}`}>{p.suspended_reason}</Callout>}
              <dl className="grid grid-cols-2 gap-4">
                <Fact label="Endpoint" className="col-span-2"><span className="code text-xs break-all">{p.endpoint_url}</span></Fact>
                <Fact label="Scopes">{p.scopes.join(", ") || "None"}</Fact>
                <Fact label="Events">{p.events.join(", ") || "None"}</Fact>
                <Fact label="API key">{p.api_key_prefix ? <span className="code text-xs">{p.api_key_prefix}…</span> : "—"}</Fact>
                <Fact label="Installed">{fmtDateTime(p.installed_at)}</Fact>
                {p.description && <Fact label="About" className="col-span-2">{p.description}</Fact>}
              </dl>
              <LockHint>Resuming, rotating and removing ask for your authenticator code</LockHint>
              <section>
                <h3 className="eyebrow mb-1.5">Deliveries</h3>
                <div className="rounded-[10px] border border-line">
                  <DataState loading={deliveries.isPending} error={deliveries.error} onRetry={() => deliveries.refetch()} empty={(deliveries.data?.items ?? []).length === 0}
                    emptyState={<p className="p-4 text-sm text-ink-3">Nothing delivered yet. Send a test to check the endpoint.</p>}>
                    <Table>
                      <THead><tr><Th>When</Th><Th>Event</Th><Th num>Attempts</Th><Th>Result</Th></tr></THead>
                      <tbody>
                        {(deliveries.data?.items ?? []).map((d) => (
                          <Tr key={d.id} interactive onClick={() => setDelivery(d.id)} aria-label={`Open delivery ${d.event_type}`}>
                            <Td className="whitespace-nowrap">{fmtDateTime(d.created_at)}</Td>
                            <Td><span className="code text-xs">{d.event_type}</span>{d.replay_of && <Badge className="ml-1.5">Replay</Badge>}</Td>
                            <Td num muted>{d.attempts}/{d.max_attempts}</Td>
                            <Td><StatusBadge status={d.status === "delivered" ? "ok" : d.status} />{d.last_error && <span className="block text-xs text-ink-3">{d.last_error}</span>}</Td>
                          </Tr>
                        ))}
                      </tbody>
                    </Table>
                    <Pagination total={deliveries.data?.total ?? 0} limit={25} offset={offset} onChange={setOffset} />
                  </DataState>
                </div>
              </section>
            </div>
          )}
        </DataState>
      </Sheet>
      {p && action === "suspend" && (
        <ConfirmDialog open onOpenChange={(o) => { if (!o) setAction(null); }} title={`Suspend ${p.display_name}?`} description="Deliveries stop and its API key stops working until you resume it."
          confirmLabel="Suspend" busy={run.isPending} error={run.error ? errorMessage(run.error) : null} onConfirm={() => run.mutate("suspend")}>
          <Field label="Reason" optional>{(f) => <Input {...f} value={reason} maxLength={300} onChange={(e) => setReason(e.target.value)} />}</Field>
        </ConfirmDialog>
      )}
      {p && action === "rotate" && (
        <ConfirmDialog open tone="primary" onOpenChange={(o) => { if (!o) setAction(null); }} title="Rotate the signing secret?" description="The old secret stops working at once. Update the plugin with the new one, which is shown only once."
          confirmLabel="Rotate" busy={run.isPending} error={run.error ? errorMessage(run.error) : null} onConfirm={() => run.mutate("rotate")}><p className="text-sm text-ink-2">{p.display_name}</p></ConfirmDialog>
      )}
      {p && action === "delete" && (
        <ConfirmDialog open onOpenChange={(o) => { if (!o) setAction(null); }} title={`Remove ${p.display_name}?`} description="Its API key is revoked and pending deliveries are cancelled. This cannot be undone."
          confirmLabel="Remove plugin" busy={run.isPending} error={run.error ? errorMessage(run.error) : null} onConfirm={() => run.mutate("delete")}><p className="text-sm text-ink-2">{p.name}</p></ConfirmDialog>
      )}
      {secret && <SecretsDialog secrets={secret} onClose={() => setSecret(null)} />}
      <DeliverySheet deliveryId={delivery} onClose={() => setDelivery(null)} onOpen={setDelivery} />
    </>
  );
}

function DeliverySheet({ deliveryId, onClose, onOpen }: { deliveryId: string | null; onClose: () => void; onOpen: (id: string) => void }) {
  const queryClient = useQueryClient();
  const detail = useQuery({ queryKey: platformKeys.delivery(deliveryId), queryFn: () => api.get<Delivery>(`/platform/deliveries/${deliveryId}`), enabled: Boolean(deliveryId) });
  const d = detail.data;
  const replay = useMutation({
    mutationFn: () => api.post<Delivery>(`/platform/deliveries/${deliveryId}/replay`),
    onSuccess: (r) => { void queryClient.invalidateQueries({ queryKey: platformKeys.all }); toast.success("Replay queued — signed afresh"); onOpen(r.id); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  return (
    <Sheet open={Boolean(deliveryId)} onOpenChange={(o) => { if (!o) onClose(); }} title={d ? d.event_type : "Delivery"} description={d ? fmtDateTime(d.created_at) : undefined}
      footer={d && <Button icon={<Repeat className="h-4 w-4" />} loading={replay.isPending} onClick={() => replay.mutate()}>Replay</Button>}>
      <DataState loading={detail.isPending} error={detail.error} onRetry={() => detail.refetch()} empty={!d} emptyState={null}>
        {d && (
          <div className="space-y-4">
            <StatusBadge status={d.status === "delivered" ? "ok" : d.status} />
            {d.next_attempt_at && d.status === "pending" && <p className="text-[13px] text-ink-3">Next attempt {fmtDateTime(d.next_attempt_at)}</p>}
            <section>
              <h3 className="eyebrow mb-1.5">Attempts</h3>
              <ol className="space-y-1.5 text-[13px]">
                {(d.attempt_log ?? []).map((a) => (
                  <li key={a.attempt_no} className="rounded-[10px] border border-line px-3 py-2">
                    <span className="text-ink">#{a.attempt_no} · {a.outcome.replace(/_/g, " ")}</span>{a.status_code !== null && <span className="text-ink-3"> · HTTP {a.status_code}</span>}
                    <span className="block text-xs text-ink-3">{fmtDateTime(a.at)}{a.duration_ms !== null ? ` · ${a.duration_ms} ms` : ""}{a.resolved_ip ? ` · ${a.resolved_ip}` : ""}</span>
                    {a.error && <span className="block text-xs text-neg">{a.error}</span>}
                  </li>
                ))}
              </ol>
            </section>
            <section><h3 className="eyebrow mb-1.5">What was sent</h3><PlainFacts data={d.payload as Record<string, unknown>} /></section>
          </div>
        )}
      </DataState>
    </Sheet>
  );
}

const splitList = (text: string) => text.split(/[\s,]+/).map((s) => s.trim()).filter(Boolean);

function InstallDialog({ onClose, onInstalled }: { onClose: () => void; onInstalled: (id: string) => void }) {
  const queryClient = useQueryClient();
  const [form, setForm] = useState({ name: "", display_name: "", version: "1.0.0", publisher: "", endpoint_url: "https://", scopes: "", events: "", description: "", homepage: "" });
  const [consent, setConsent] = useState<ConsentSummary | null>(null);
  const [secrets, setSecrets] = useState<(Plugin & { api_key: string; signing_secret: string; notice: string }) | null>(null);
  const manifest = (): Manifest => ({
    name: form.name.trim(), display_name: form.display_name.trim(), version: form.version.trim(), publisher: form.publisher.trim(),
    endpoint_url: form.endpoint_url.trim(), scopes: splitList(form.scopes), events: splitList(form.events),
    description: form.description.trim() || null, homepage: form.homepage.trim() || null,
  });
  const check = useMutation({ mutationFn: () => api.post<ConsentSummary>("/platform/plugins/check", { manifest: manifest() }), onSuccess: setConsent });
  const install = useMutation({
    mutationFn: () => api.post<Plugin & { api_key: string; signing_secret: string; notice: string }>("/platform/plugins", { manifest: manifest(), confirm_scopes: consent?.requested_scopes.map((s) => s.scope) ?? [] }),
    onSuccess: (r) => { void queryClient.invalidateQueries({ queryKey: platformKeys.all }); setSecrets(r); },
  });
  const set = (k: keyof typeof form) => (e: { target: { value: string } }) => { setForm((f) => ({ ...f, [k]: e.target.value })); setConsent(null); check.reset(); install.reset(); };
  const known = ["manifest.name", "manifest.display_name", "manifest.version", "manifest.publisher", "manifest.endpoint_url", "manifest.homepage"];
  const errors = formErrors(check.error ?? install.error, known);
  const valid = /^[a-z][a-z0-9-]{1,48}[a-z0-9]$/.test(form.name.trim()) && form.display_name.trim() && form.publisher.trim() && /^https:\/\/.{4,}/.test(form.endpoint_url.trim());
  if (secrets) return <SecretsDialog secrets={secrets} onClose={() => onInstalled(secrets.id)} />;
  return (
    <Dialog open size="lg" onOpenChange={(o) => { if (!o && !check.isPending && !install.isPending) onClose(); }} title="Install a plugin"
      description="Review what the plugin asks for. Endpoints on private networks are refused, and plugins can never be given write or admin access."
      footer={<>{consent && <LockHint className="mr-auto" />}<Button variant="ghost" onClick={onClose}>Cancel</Button>
        {consent
          ? <Button variant="primary" loading={install.isPending} onClick={() => install.mutate()}>Install and grant</Button>
          : <Button variant="primary" disabled={!valid} loading={check.isPending} onClick={() => check.mutate()}>Review access</Button>}</>}>
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Name" hint="Lower-case id, e.g. acme-sync" error={errors.fields["manifest.name"]}>{(p) => <Input {...p} className="code" value={form.name} onChange={set("name")} />}</Field>
        <Field label="Display name" error={errors.fields["manifest.display_name"]}>{(p) => <Input {...p} value={form.display_name} maxLength={80} onChange={set("display_name")} />}</Field>
        <Field label="Publisher" error={errors.fields["manifest.publisher"]}>{(p) => <Input {...p} value={form.publisher} maxLength={120} onChange={set("publisher")} />}</Field>
        <Field label="Version" error={errors.fields["manifest.version"]}>{(p) => <Input {...p} className="code" value={form.version} onChange={set("version")} />}</Field>
        <Field label="Webhook endpoint" className="sm:col-span-2" error={errors.fields["manifest.endpoint_url"]}>{(p) => <Input {...p} className="code" value={form.endpoint_url} onChange={set("endpoint_url")} />}</Field>
        <Field label="Scopes" optional hint="Space or comma separated, e.g. ledger.read">{(p) => <Input {...p} className="code" value={form.scopes} onChange={set("scopes")} />}</Field>
        <Field label="Events" optional hint="e.g. ledger.entry_posted">{(p) => <Input {...p} className="code" value={form.events} onChange={set("events")} />}</Field>
        <Field label="Homepage" optional error={errors.fields["manifest.homepage"]}>{(p) => <Input {...p} value={form.homepage} onChange={set("homepage")} placeholder="https://" />}</Field>
        <Field label="Description" optional>{(p) => <Textarea {...p} rows={1} value={form.description} maxLength={1000} onChange={set("description")} />}</Field>
        {consent && (
          <Callout tone="warn" title={`${consent.display_name} will be able to`} className="sm:col-span-2">
            <ul className="list-disc pl-4">
              {consent.requested_scopes.length === 0 && <li>Nothing beyond receiving the events below</li>}
              {consent.requested_scopes.map((s) => <li key={s.scope}>{s.description} <span className="code text-xs">({s.scope})</span></li>)}
              {consent.events.map((e) => <li key={e.type}>Receive <span className="code text-xs">{e.type}</span> at {consent.endpoint_url}</li>)}
            </ul>
          </Callout>
        )}
        <FormError message={errors.general} className="sm:col-span-2" />
      </div>
    </Dialog>
  );
}
