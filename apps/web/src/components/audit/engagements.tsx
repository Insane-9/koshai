"use client";

import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { BriefcaseBusiness, Paperclip, Plus, UserMinus, UserPlus } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { Fact, FormError, LockHint } from "@/components/org/shared";
import { formErrors, type Member } from "@/components/org/types";
import { Button } from "@/components/ui/button";
import { Badge, Callout, Card, EmptyState } from "@/components/ui/card";
import { ConfirmDialog } from "@/components/ui/confirm";
import { Field, Input, Select, Textarea } from "@/components/ui/input";
import { Dialog, Sheet } from "@/components/ui/overlay";
import { DataState, Money, Pagination, Table, Td, Th, THead, Tr } from "@/components/ui/table";
import { api, errorMessage, type Page as Paged } from "@/lib/api";
import { fmtDate, shortHash, todayIST } from "@/lib/format";
import { useSession } from "@/lib/session";
import { auditKeys, type Engagement, type Voucher } from "./types";

const engagementTone = (e: Engagement) => (e.access_open ? "pos" : e.status === "active" ? "warn" : "neutral");
const engagementLabel = (e: Engagement) => (e.access_open ? `Open · ${e.days_remaining ?? 0} days left` : e.status === "active" ? "Not open yet" : "Ended");

function useAuditors(enabled: boolean) {
  return useQuery({
    queryKey: ["org", "members", { status: "active", purpose: "auditors" }],
    queryFn: () => api.get<Paged<Member>>("/org/members", { status: "active", limit: 500 }),
    enabled,
    select: (d) => d.items.filter((m) => m.role_key === "auditor"),
  });
}

export function EngagementsTab({ openId, onOpen, onCreate }: { openId: string | null; onOpen: (id: string | null) => void; onCreate: (() => void) | null }) {
  const list = useQuery({ queryKey: auditKeys.engagements, queryFn: () => api.get<Paged<Engagement>>("/audit/engagements") });
  const rows = list.data?.items ?? [];
  return (
    <>
      <Card>
        <DataState loading={list.isPending} error={list.error} onRetry={() => list.refetch()} empty={rows.length === 0}
          emptyState={<EmptyState icon={<BriefcaseBusiness className="h-6 w-6" />} title="No audit engagements"
            description="Give an external audit firm read-only, time-boxed access to one period: the audit pack, vouchers and their attachments. Access ends by itself."
            action={onCreate ? <Button variant="primary" icon={<Plus className="h-4 w-4" />} onClick={onCreate}>New engagement</Button> : undefined} />}>
          <Table>
            <THead><tr><Th>Firm</Th><Th>Period audited</Th><Th>Access window</Th><Th>Status</Th></tr></THead>
            <tbody>
              {rows.map((e) => (
                <Tr key={e.id} interactive onClick={() => onOpen(e.id)} aria-label={`Open engagement with ${e.firm_name}`}>
                  <Td><span className="font-medium text-ink">{e.firm_name}</span><span className="block text-xs text-ink-3">{e.lead_auditor_name}</span></Td>
                  <Td>{fmtDate(e.period_from)} – {fmtDate(e.period_to)}</Td>
                  <Td>{fmtDate(e.starts_on)} – {fmtDate(e.ends_on)}</Td>
                  <Td><Badge tone={engagementTone(e)} dot>{engagementLabel(e)}</Badge></Td>
                </Tr>
              ))}
            </tbody>
          </Table>
        </DataState>
      </Card>
      <EngagementSheet engagementId={openId} onClose={() => onOpen(null)} />
    </>
  );
}

function EngagementSheet({ engagementId, onClose }: { engagementId: string | null; onClose: () => void }) {
  const { can, session } = useSession();
  const queryClient = useQueryClient();
  const owner = session?.role === "owner";
  const manage = can("audit.manage") && session?.role !== "auditor";
  const [closing, setClosing] = useState(false);
  const [reason, setReason] = useState("");
  const [adding, setAdding] = useState("");
  const [removing, setRemoving] = useState<{ user_id: string; full_name: string } | null>(null);
  const [offset, setOffset] = useState(0);
  const [downloading, setDownloading] = useState<string | null>(null);
  const detail = useQuery({ queryKey: auditKeys.engagement(engagementId), queryFn: () => api.get<Engagement>(`/audit/engagements/${engagementId}`), enabled: Boolean(engagementId) });
  const e = detail.data;
  const vouchers = useQuery({
    queryKey: auditKeys.vouchers(engagementId, offset),
    queryFn: () => api.get<Paged<Voucher>>(`/audit/engagements/${engagementId}/vouchers`, { limit: 25, offset }),
    enabled: Boolean(e?.access_open),
    placeholderData: keepPreviousData,
  });
  const auditors = useAuditors(Boolean(e && owner && e.status === "active"));
  const sync = () => void queryClient.invalidateQueries({ queryKey: auditKeys.all });
  const close = useMutation({
    mutationFn: () => api.post(`/audit/engagements/${engagementId}/close`, { reason: reason.trim() || null }),
    onSuccess: () => { sync(); toast.success("Engagement ended — auditor access revoked"); setClosing(false); },
  });
  const add = useMutation({
    mutationFn: (userId: string) => api.post(`/audit/engagements/${engagementId}/members`, { user_id: userId }),
    onSuccess: () => { sync(); setAdding(""); toast.success("Auditor added"); },
    onError: (err) => toast.error(errorMessage(err)),
  });
  const remove = useMutation({
    mutationFn: (userId: string) => api.delete(`/audit/engagements/${engagementId}/members/${userId}`),
    onSuccess: () => { sync(); setRemoving(null); toast.success("Auditor removed"); },
  });
  const attach = async (entryId: string, objectId: string, name: string) => {
    setDownloading(objectId);
    try { await api.download(`/audit/engagements/${engagementId}/vouchers/${entryId}/attachments/${objectId}`, undefined, name); }
    catch (err) { toast.error(errorMessage(err)); } finally { setDownloading(null); }
  };
  const members = (e?.members ?? []).filter((m) => !m.removed_at);
  const candidates = (auditors.data ?? []).filter((a) => !members.some((m) => m.user_id === a.user_id));
  return (
    <>
      <Sheet open={Boolean(engagementId)} onOpenChange={(o) => { if (!o) onClose(); }} width="xl" title={e?.firm_name ?? "Engagement"}
        description={e ? `Audits ${fmtDate(e.period_from)} – ${fmtDate(e.period_to)}` : undefined}
        footer={e && manage && e.status === "active" && <Button variant="danger" onClick={() => setClosing(true)}>End access now</Button>}>
        <DataState loading={detail.isPending} error={detail.error} onRetry={() => detail.refetch()} empty={!e} emptyState={null}>
          {e && (
            <div className="space-y-6">
              <Badge tone={engagementTone(e)} dot>{engagementLabel(e)}</Badge>
              <dl className="grid grid-cols-2 gap-4">
                <Fact label="Lead auditor">{e.lead_auditor_name}{e.lead_auditor_email && <span className="block text-xs text-ink-3">{e.lead_auditor_email}</span>}</Fact>
                <Fact label="Access window">{fmtDate(e.starts_on)} – {fmtDate(e.ends_on)}</Fact>
                {e.scope_note && <Fact label="Scope" className="col-span-2">{e.scope_note}</Fact>}
                {e.ended_reason && <Fact label="Ended because" className="col-span-2">{e.ended_reason}</Fact>}
              </dl>
              <section>
                <h3 className="eyebrow mb-1.5">Auditors with access</h3>
                {members.length === 0 ? <p className="text-sm text-ink-3">Nobody yet. Invite the firm’s staff with the External auditor role, then add them here.</p> : (
                  <ul className="divide-y divide-line/70 rounded-[10px] border border-line">
                    {members.map((m) => (
                      <li key={m.user_id} className="flex items-center justify-between gap-3 px-3 py-2 text-sm">
                        <span><span className="text-ink">{m.full_name}</span><span className="block text-xs text-ink-3">{m.email}{m.expires_at ? ` · access until ${fmtDate(m.expires_at)}` : ""}</span></span>
                        {manage && e.status === "active" && <Button size="sm" variant="ghost" icon={<UserMinus className="h-3.5 w-3.5" />} onClick={() => setRemoving(m)}>Remove</Button>}
                      </li>
                    ))}
                  </ul>
                )}
                {owner && e.status === "active" && (
                  <div className="mt-2 flex flex-wrap items-center gap-2">
                    <Select aria-label="Auditor to add" className="w-64" value={adding} onChange={(ev) => setAdding(ev.target.value)} disabled={auditors.isPending || candidates.length === 0}>
                      <option value="">{candidates.length ? "Choose an auditor" : "No other auditors in this workspace"}</option>
                      {candidates.map((a) => <option key={a.user_id} value={a.user_id}>{a.name} · {a.email}</option>)}
                    </Select>
                    <Button size="sm" icon={<UserPlus className="h-3.5 w-3.5" />} disabled={!adding} loading={add.isPending} onClick={() => add.mutate(adding)}>Add</Button>
                    <LockHint />
                  </div>
                )}
              </section>
              {e.access_open ? (
                <section>
                  <h3 className="eyebrow mb-1.5">Vouchers in scope</h3>
                  <div className="rounded-[10px] border border-line">
                    <DataState loading={vouchers.isPending} error={vouchers.error} onRetry={() => vouchers.refetch()} empty={(vouchers.data?.items ?? []).length === 0}
                      emptyState={<p className="p-4 text-sm text-ink-3">No posted entries in the audited period.</p>}>
                      <Table>
                        <THead><tr><Th num>#</Th><Th>Date</Th><Th>Narration</Th><Th num>Amount</Th><Th>Seal</Th><Th>Files</Th></tr></THead>
                        <tbody>
                          {(vouchers.data?.items ?? []).map((v) => (
                            <Tr key={v.id}>
                              <Td num muted>{v.seq}</Td><Td>{fmtDate(v.entry_date)}</Td><Td className="text-ink">{v.narration}</Td><Td num><Money value={v.total_minor} /></Td>
                              <Td><span className="code text-xs text-ink-3">{shortHash(v.entry_hash)}</span></Td>
                              <Td>{v.attachments.length === 0 ? <span className="text-xs text-ink-3">—</span> : v.attachments.map((a, i) => (
                                <Button key={a.id} size="sm" variant="ghost" icon={<Paperclip className="h-3.5 w-3.5" />} loading={downloading === a.id}
                                  aria-label={`Download attachment ${i + 1} of entry ${v.seq}`} onClick={() => void attach(v.id, a.id, a.filename ?? `entry-${v.seq}-${i + 1}`)}>{i + 1}</Button>
                              ))}</Td>
                            </Tr>
                          ))}
                        </tbody>
                      </Table>
                      <Pagination total={vouchers.data?.total ?? 0} limit={25} offset={offset} onChange={setOffset} />
                    </DataState>
                  </div>
                </section>
              ) : <Callout tone="neutral">The audit pack and vouchers are only available while access is open.</Callout>}
            </div>
          )}
        </DataState>
      </Sheet>
      {closing && e && (
        <ConfirmDialog open onOpenChange={(o) => { if (!o) setClosing(false); }} title={`End ${e.firm_name}’s access?`}
          description="Every auditor on this engagement loses access immediately, unless another live engagement still covers them."
          confirmLabel="End access" busy={close.isPending} error={close.error ? errorMessage(close.error) : null} onConfirm={() => close.mutate()}>
          <Field label="Reason" optional>{(p) => <Textarea {...p} rows={2} maxLength={500} value={reason} onChange={(ev) => setReason(ev.target.value)} />}</Field>
        </ConfirmDialog>
      )}
      {removing && (
        <ConfirmDialog open onOpenChange={(o) => { if (!o) setRemoving(null); }} title={`Remove ${removing.full_name}?`}
          description="They lose access to this engagement now." confirmLabel="Remove" busy={remove.isPending}
          error={remove.error ? errorMessage(remove.error) : null} onConfirm={() => remove.mutate(removing.user_id)}>
          <p className="text-sm text-ink-2">{removing.full_name}</p>
        </ConfirmDialog>
      )}
    </>
  );
}

export function NewEngagementDialog({ onClose, onCreated }: { onClose: () => void; onCreated: (id: string) => void }) {
  const queryClient = useQueryClient();
  const [firm, setFirm] = useState("");
  const [lead, setLead] = useState("");
  const [email, setEmail] = useState("");
  const [periodFrom, setPeriodFrom] = useState("");
  const [periodTo, setPeriodTo] = useState("");
  const [starts, setStarts] = useState(() => todayIST());
  const [ends, setEnds] = useState(() => todayIST(30));
  const [scope, setScope] = useState("");
  const [picked, setPicked] = useState<string[]>([]);
  const auditors = useAuditors(true);
  const create = useMutation({
    mutationFn: () => api.post<Engagement>("/audit/engagements", {
      firm_name: firm.trim(), lead_auditor_name: lead.trim(), lead_auditor_email: email.trim() || null, period_from: periodFrom, period_to: periodTo,
      starts_on: starts, ends_on: ends, scope_note: scope.trim() || null, auditor_user_ids: picked.length ? picked : null,
    }),
    onSuccess: (e) => { void queryClient.invalidateQueries({ queryKey: auditKeys.all }); toast.success("Engagement opened"); onCreated(e.id); },
  });
  const known = ["firm_name", "lead_auditor_name", "lead_auditor_email", "period_from", "period_to", "starts_on", "ends_on", "scope_note"];
  const errors = formErrors(create.error, known);
  const valid = firm.trim() && lead.trim() && periodFrom && periodTo && periodTo >= periodFrom && starts && ends && ends >= starts;
  return (
    <Dialog open size="lg" onOpenChange={(o) => { if (!o && !create.isPending) onClose(); }} title="New audit engagement"
      description="Read-only, time-boxed access for an external audit firm. Only an owner can open one."
      footer={<><LockHint className="mr-auto" /><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" disabled={!valid} loading={create.isPending} onClick={() => create.mutate()}>Open engagement</Button></>}>
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Audit firm" error={errors.fields.firm_name}>{(p) => <Input {...p} value={firm} maxLength={200} onChange={(e) => setFirm(e.target.value)} autoFocus />}</Field>
        <Field label="Lead auditor" error={errors.fields.lead_auditor_name}>{(p) => <Input {...p} value={lead} maxLength={200} onChange={(e) => setLead(e.target.value)} />}</Field>
        <Field label="Lead auditor email" optional error={errors.fields.lead_auditor_email} className="sm:col-span-2">{(p) => <Input {...p} type="email" value={email} onChange={(e) => setEmail(e.target.value)} />}</Field>
        <Field label="Audited period from" error={errors.fields.period_from}>{(p) => <Input {...p} type="date" value={periodFrom} onChange={(e) => setPeriodFrom(e.target.value)} />}</Field>
        <Field label="Audited period to" error={errors.fields.period_to ?? (periodFrom && periodTo && periodTo < periodFrom ? "Ends before it starts." : null)}>{(p) => <Input {...p} type="date" value={periodTo} min={periodFrom} onChange={(e) => setPeriodTo(e.target.value)} />}</Field>
        <Field label="Access opens" error={errors.fields.starts_on}>{(p) => <Input {...p} type="date" value={starts} onChange={(e) => setStarts(e.target.value)} />}</Field>
        <Field label="Access ends" error={errors.fields.ends_on ?? (ends < starts ? "Ends before it opens." : null)}>{(p) => <Input {...p} type="date" value={ends} min={starts} onChange={(e) => setEnds(e.target.value)} />}</Field>
        <Field label="Scope" optional error={errors.fields.scope_note} className="sm:col-span-2">{(p) => <Textarea {...p} rows={2} value={scope} maxLength={2000} onChange={(e) => setScope(e.target.value)} placeholder="Statutory audit FY 2025–26" />}</Field>
        <fieldset className="space-y-1.5 sm:col-span-2">
          <legend className="text-[13px] font-medium text-ink-2">Auditors to give access</legend>
          {(auditors.data ?? []).length === 0 ? <p className="text-xs text-ink-3">No members have the External auditor role yet. You can add them later.</p> : (auditors.data ?? []).map((a) => (
            <label key={a.user_id} className="flex items-center gap-2 text-sm"><input type="checkbox" className="h-4 w-4 accent-[var(--accent)]" checked={picked.includes(a.user_id)}
              onChange={(ev) => setPicked((ps) => (ev.target.checked ? [...ps, a.user_id] : ps.filter((x) => x !== a.user_id)))} />{a.name}<span className="text-xs text-ink-3">{a.email}</span></label>
          ))}
        </fieldset>
        <FormError message={errors.general} className="sm:col-span-2" />
      </div>
    </Dialog>
  );
}
