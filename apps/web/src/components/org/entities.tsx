"use client";

import { useMutation } from "@tanstack/react-query";
import { Archive, ArrowRightLeft, Building2, Eye, EyeOff, Pencil, Plus, RotateCcw, Star } from "lucide-react";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Badge, Callout, Card, EmptyState, StatusBadge } from "@/components/ui/card";
import { ConfirmDialog } from "@/components/ui/confirm";
import { Checkbox, Field, Input, Select } from "@/components/ui/input";
import { Dialog, Sheet } from "@/components/ui/overlay";
import { DataState, Table, Td, Th, THead, Tr } from "@/components/ui/table";
import { Switch } from "@/components/ui/switch";
import { api, errorMessage } from "@/lib/api";
import { fmtDate } from "@/lib/format";
import { ENTITY_TYPES, STATES } from "@/lib/india";
import { useSession } from "@/lib/session";
import { Fact, FormError, LockHint, lockIcon, useEntities, useOrgSync } from "./shared";
import { canonicalState, entityTypeLabel, formErrors, plural, stateLabel, tidyIdentifier, type ConversionResult, type Entity } from "./types";

const PAN_PATTERN = /^[A-Z]{5}[0-9]{4}[A-Z]$/;
const GSTIN_PATTERN = /^[0-9]{2}[A-Z0-9]{10}[0-9A-Z]Z[0-9A-Z]$/;

export function EntitiesTab() {
  const { can } = useSession();
  const manage = can("org.manage");
  const [archived, setArchived] = useState(false);
  const [openId, setOpenId] = useState<string | null>(null);
  const [newOpen, setNewOpen] = useState(false);
  const entities = useEntities(archived);
  const list = entities.data?.items ?? [];
  const open = list.find((e) => e.id === openId) ?? null;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <label className="flex items-center gap-2 text-[13px] text-ink-2">
          <Switch checked={archived} onCheckedChange={setArchived} aria-label="Show archived entities" /> Show archived
        </label>
        {manage && <Button variant="primary" size="sm" icon={<Plus className="h-3.5 w-3.5" />} onClick={() => setNewOpen(true)}>Add entity</Button>}
      </div>
      <Card>
        <DataState loading={entities.isPending} error={entities.error} onRetry={() => void entities.refetch()} empty={list.length === 0}
          emptyState={<EmptyState icon={<Building2 className="h-6 w-6" />} title="No legal entities" description="Each entity keeps its own books, GST registration and statutory filings." />}>
          <Table>
            <THead>
              <tr><Th>Entity</Th><Th>Form</Th><Th>State</Th><Th>GSTIN</Th><Th>PAN</Th><Th>Status</Th></tr>
            </THead>
            <tbody>
              {list.map((e) => (
                <Tr key={e.id} interactive tabIndex={0} onClick={() => setOpenId(e.id)} onKeyDown={(ev) => { if (ev.key === "Enter") setOpenId(e.id); }}>
                  <Td>
                    <div className="flex items-center gap-1.5 font-medium text-ink">{e.name}{e.is_default && <Badge tone="accent">Default</Badge>}</div>
                    {e.legal_name && e.legal_name !== e.name && <div className="text-xs text-ink-3">{e.legal_name}</div>}
                  </Td>
                  <Td className="text-[13px] text-ink-2">{entityTypeLabel(e.entity_type)}</Td>
                  <Td className="text-[13px] text-ink-2">{stateLabel(e.state_code)}</Td>
                  <Td className="font-mono text-[12px]">{e.gstin ?? "—"}</Td>
                  <Td className="font-mono text-[12px]">{e.pan_masked ?? "—"}</Td>
                  <Td>
                    <StatusBadge status={e.status} />
                    {e.successor_entity_id && <div className="mt-0.5 text-xs text-ink-3">Converted</div>}
                  </Td>
                </Tr>
              ))}
            </tbody>
          </Table>
        </DataState>
      </Card>
      {open && <EntitySheet entity={open} all={list} manage={manage} onClose={() => setOpenId(null)} onOpen={setOpenId} />}
      {newOpen && <EntityForm entity={null} entities={list} onClose={() => setNewOpen(false)} />}
    </div>
  );
}

type Action = "edit" | "convert" | "archive" | "default" | null;

function EntitySheet({ entity, all, manage, onClose, onOpen }: { entity: Entity; all: Entity[]; manage: boolean; onClose: () => void; onOpen: (id: string) => void }) {
  const sync = useOrgSync();
  const [action, setAction] = useState<Action>(null);
  const [pan, setPan] = useState<string | null>(null);
  const reveal = useMutation({
    mutationFn: () => api.post<{ pan: string }>(`/org/entities/${entity.id}/pan/reveal`),
    onSuccess: (r) => setPan(r.pan),
    onError: (e) => toast.error(errorMessage(e)),
  });
  const restore = useMutation({
    mutationFn: () => api.post<Entity>(`/org/entities/${entity.id}/restore`),
    onSuccess: () => { sync(); toast.success(`${entity.name} restored`); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const makeDefault = useMutation({
    mutationFn: () => api.post<Entity>(`/org/entities/${entity.id}/make-default`),
    onSuccess: () => { sync({ session: true }); toast.success(`${entity.name} is now the default entity`); setAction(null); },
  });
  const archive = useMutation({
    mutationFn: () => api.post<Entity>(`/org/entities/${entity.id}/archive`),
    onSuccess: () => { sync(); toast.success(`${entity.name} archived`); setAction(null); onClose(); },
  });
  const parent = all.find((e) => e.id === entity.parent_entity_id);
  const successor = all.find((e) => e.id === entity.successor_entity_id);
  const predecessor = all.find((e) => e.id === entity.converted_from_entity_id);
  const live = entity.status === "active";

  return (
    <Sheet open onOpenChange={(o) => { if (!o) onClose(); }} title={entity.name} description={entityTypeLabel(entity.entity_type)}
      footer={<Button onClick={onClose}>Close</Button>}>
      <div className="space-y-5">
        <div className="flex flex-wrap gap-1.5">
          <StatusBadge status={entity.status} />
          {entity.is_default && <Badge tone="accent">Default</Badge>}
          {entity.has_postings && <Badge>Has postings</Badge>}
        </div>
        {successor && (
          <Callout tone="info" title="Converted">
            Its books closed when it became <button type="button" className="font-medium underline" onClick={() => onOpen(successor.id)}>{successor.name}</button>. History here is kept as it was.
          </Callout>
        )}
        <dl className="grid grid-cols-2 gap-x-6 gap-y-4 rounded-[12px] border border-line p-4">
          <Fact label="Legal name">{entity.legal_name ?? "—"}</Fact>
          <Fact label="State">{stateLabel(entity.state_code)}</Fact>
          <Fact label="GSTIN"><span className="font-mono text-[13px]">{entity.gstin ?? "—"}</span></Fact>
          <Fact label="PAN">
            {entity.has_pan ? (
              <span className="inline-flex items-center gap-2">
                <span className="font-mono text-[13px]">{pan ?? entity.pan_masked}</span>
                {manage && (pan ? (
                  <button type="button" className="text-ink-3 hover:text-ink" onClick={() => setPan(null)} aria-label="Hide PAN"><EyeOff className="h-3.5 w-3.5" /></button>
                ) : (
                  <button type="button" className="inline-flex items-center gap-1 text-xs text-accent hover:underline" onClick={() => reveal.mutate()} disabled={reveal.isPending}>
                    <Eye className="h-3.5 w-3.5" /> Reveal
                  </button>
                ))}
              </span>
            ) : "Not on file"}
          </Fact>
          <Fact label="CIN"><span className="font-mono text-[13px]">{entity.cin ?? "—"}</span></Fact>
          <Fact label="Incorporated">{entity.incorporated_on ? fmtDate(entity.incorporated_on) : "—"}</Fact>
          <Fact label="Books start">{entity.books_start_date ? fmtDate(entity.books_start_date) : "—"}</Fact>
          <Fact label="Parent entity">{parent ? <button type="button" className="underline" onClick={() => onOpen(parent.id)}>{parent.name}</button> : "—"}</Fact>
          {predecessor && <Fact label="Converted from" className="col-span-2"><button type="button" className="underline" onClick={() => onOpen(predecessor.id)}>{predecessor.name}</button></Fact>}
        </dl>
        {manage && reveal.isIdle && entity.has_pan && <LockHint>Revealing the PAN asks for your authenticator code and is recorded</LockHint>}

        {manage && (
          <div className="space-y-2">
            <div className="eyebrow">Actions</div>
            <div className="grid gap-2 sm:grid-cols-2">
              {live && <Button className="justify-start" icon={<Pencil className="h-4 w-4" />} onClick={() => setAction("edit")}>Edit details</Button>}
              {live && !entity.is_default && <Button className="justify-start" icon={<Star className="h-4 w-4" />} onClick={() => { makeDefault.reset(); setAction("default"); }}>Make default</Button>}
              {live && !entity.successor_entity_id && <Button className="justify-start" icon={<ArrowRightLeft className="h-4 w-4" />} onClick={() => setAction("convert")}>Convert legal form</Button>}
              {live && !entity.is_default && <Button className="justify-start" variant="danger" icon={<Archive className="h-4 w-4" />} onClick={() => { archive.reset(); setAction("archive"); }}>Archive</Button>}
              {!live && <Button className="justify-start" icon={<RotateCcw className="h-4 w-4" />} loading={restore.isPending} onClick={() => restore.mutate()}>Restore</Button>}
            </div>
          </div>
        )}

        {action === "edit" && <EntityForm entity={entity} entities={all} onClose={() => setAction(null)} />}
        {action === "convert" && <ConvertDialog entity={entity} onClose={() => setAction(null)} onDone={(id) => { setAction(null); onOpen(id); }} />}
        <ConfirmDialog open={action === "default"} onOpenChange={(o) => { if (!o) setAction(null); }} tone="primary"
          title={`Make ${entity.name} the default?`} description="New entries, bills and invoices start in the default entity unless someone picks another."
          confirmLabel="Make default" busy={makeDefault.isPending} error={makeDefault.error ? errorMessage(makeDefault.error) : null} onConfirm={() => makeDefault.mutate()}>
          <LockHint />
        </ConfirmDialog>
        <ConfirmDialog open={action === "archive"} onOpenChange={(o) => { if (!o) setAction(null); }}
          title={`Archive ${entity.name}?`} description="Its books stay readable but nothing new can be posted to it. Entities with pending approvals, live departments or live subsidiaries cannot be archived."
          confirmLabel="Archive" busy={archive.isPending} error={archive.error ? errorMessage(archive.error) : null} onConfirm={() => archive.mutate()}>
          <LockHint />
        </ConfirmDialog>
      </div>
    </Sheet>
  );
}

function IdentifierFields({ values, set, errors, panOnFile }: {
  values: { gstin: string; pan: string; cin: string }; set: (key: "gstin" | "pan" | "cin", value: string) => void;
  errors: Record<string, string>; panOnFile?: string | null;
}) {
  const gstinBad = values.gstin && !GSTIN_PATTERN.test(values.gstin);
  const panBad = values.pan && !PAN_PATTERN.test(values.pan);
  return (
    <div className="grid gap-4 sm:grid-cols-3">
      <Field label="GSTIN" optional error={errors.gstin ?? (gstinBad ? "15 characters, e.g. 29AABCU9603R1ZM" : null)}>
        {(p) => <Input {...p} value={values.gstin} onChange={(e) => set("gstin", tidyIdentifier(e.target.value))} maxLength={15} className="font-mono" />}
      </Field>
      <Field label="PAN" optional error={errors.pan ?? (panBad ? "10 characters, e.g. AABCU9603R" : null)} hint={panOnFile ? `On file: ${panOnFile}. Type a new one to replace it.` : "Stored encrypted."}>
        {(p) => <Input {...p} value={values.pan} onChange={(e) => set("pan", tidyIdentifier(e.target.value))} maxLength={10} className="font-mono" autoComplete="off" />}
      </Field>
      <Field label="CIN / LLPIN" optional error={errors.cin}>
        {(p) => <Input {...p} value={values.cin} onChange={(e) => set("cin", tidyIdentifier(e.target.value))} maxLength={40} className="font-mono" />}
      </Field>
    </div>
  );
}

function EntityForm({ entity, entities, onClose }: { entity: Entity | null; entities: Entity[]; onClose: () => void }) {
  const sync = useOrgSync();
  const [v, setV] = useState({
    name: entity?.name ?? "", legal_name: entity?.legal_name ?? "", entity_type: entity?.entity_type ?? "pvt_ltd",
    state_code: canonicalState(entity?.state_code) || "", gstin: entity?.gstin ?? "", pan: "", cin: entity?.cin ?? "",
    incorporated_on: entity?.incorporated_on ?? "", books_start_date: entity?.books_start_date ?? "", parent_entity_id: entity?.parent_entity_id ?? "",
  });
  const set = (key: keyof typeof v, value: string) => setV((prev) => ({ ...prev, [key]: value }));

  const body: Record<string, string | null> = {};
  const original: Record<string, string | null> = entity ? {
    name: entity.name, legal_name: entity.legal_name, entity_type: entity.entity_type, state_code: canonicalState(entity.state_code) || null,
    gstin: entity.gstin, cin: entity.cin, incorporated_on: entity.incorporated_on, books_start_date: entity.books_start_date, parent_entity_id: entity.parent_entity_id,
  } : {};
  for (const key of Object.keys(v) as (keyof typeof v)[]) {
    const value = v[key].trim() || null;
    if (key === "pan") { if (value) body.pan = value; continue; }
    if (!entity ? value !== null : value !== (original[key] ?? null)) body[key] = value;
  }
  const save = useMutation({
    mutationFn: () => (entity ? api.patch<Entity>(`/org/entities/${entity.id}`, body) : api.post<Entity>("/org/entities", body)),
    onSuccess: (saved) => { sync({ session: true }); toast.success(entity ? "Entity updated" : `${saved.name} added`); onClose(); },
  });
  const known = ["name", "legal_name", "entity_type", "state_code", "gstin", "pan", "cin", "incorporated_on", "books_start_date", "parent_entity_id"];
  const errors = formErrors(save.error, known);
  const valid = v.name.trim().length > 0 && (!entity || Object.keys(body).length > 0)
    && (!v.gstin || GSTIN_PATTERN.test(v.gstin)) && (!v.pan || PAN_PATTERN.test(v.pan));
  const submit = (event: FormEvent) => { event.preventDefault(); if (valid) save.mutate(); };
  const parents = entities.filter((e) => e.status === "active" && e.id !== entity?.id);

  return (
    <Dialog open onOpenChange={(o) => { if (!o && !save.isPending) onClose(); }} size="lg" title={entity ? `Edit ${entity.name}` : "New legal entity"}
      description={entity?.has_postings ? "This entity has postings. Changing its form or state does not rewrite past entries." : "Each entity keeps its own books."}
      footer={<><Button variant="ghost" onClick={onClose} disabled={save.isPending}>Cancel</Button>
        <Button variant="primary" type="submit" form="org-entity-form" icon={entity && body.pan ? lockIcon : undefined} disabled={!valid} loading={save.isPending}>{entity ? "Save changes" : "Create entity"}</Button></>}>
      <form id="org-entity-form" onSubmit={submit} className="space-y-4">
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Name" error={errors.fields.name}>{(p) => <Input {...p} value={v.name} onChange={(e) => set("name", e.target.value)} autoFocus maxLength={200} />}</Field>
          <Field label="Legal name" optional error={errors.fields.legal_name} hint="As registered, if different.">{(p) => <Input {...p} value={v.legal_name} onChange={(e) => set("legal_name", e.target.value)} maxLength={200} />}</Field>
          <Field label="Legal form" error={errors.fields.entity_type}>
            {(p) => <Select {...p} value={v.entity_type} onChange={(e) => set("entity_type", e.target.value)}>{ENTITY_TYPES.map((t) => <option key={t.value} value={t.value}>{t.label}</option>)}</Select>}
          </Field>
          <Field label="State" optional error={errors.fields.state_code}>
            {(p) => <Select {...p} value={v.state_code} onChange={(e) => set("state_code", e.target.value)}><option value="">Not set</option>{STATES.map((s) => <option key={s.code} value={s.code}>{s.name}</option>)}</Select>}
          </Field>
        </div>
        <IdentifierFields values={v} set={set} errors={errors.fields} panOnFile={entity?.pan_masked} />
        <div className="grid gap-4 sm:grid-cols-3">
          <Field label="Incorporated on" optional error={errors.fields.incorporated_on}>{(p) => <Input {...p} type="date" value={v.incorporated_on} onChange={(e) => set("incorporated_on", e.target.value)} />}</Field>
          <Field label="Books start" optional error={errors.fields.books_start_date}>{(p) => <Input {...p} type="date" value={v.books_start_date} onChange={(e) => set("books_start_date", e.target.value)} />}</Field>
          <Field label="Parent entity" optional error={errors.fields.parent_entity_id}>
            {(p) => <Select {...p} value={v.parent_entity_id} onChange={(e) => set("parent_entity_id", e.target.value)}><option value="">None</option>{parents.map((e) => <option key={e.id} value={e.id}>{e.name}</option>)}</Select>}
          </Field>
        </div>
        <FormError message={errors.general} />
        {entity && body.pan && <LockHint>Changing a PAN asks for your authenticator code</LockHint>}
      </form>
    </Dialog>
  );
}

function ConvertDialog({ entity, onClose, onDone }: { entity: Entity; onClose: () => void; onDone: (successorId: string) => void }) {
  const sync = useOrgSync();
  const [v, setV] = useState({
    name: entity.name, legal_name: "", entity_type: entity.entity_type === "llp" ? "pvt_ltd" : entity.entity_type === "pvt_ltd" ? "public_ltd" : "pvt_ltd",
    books_start_date: "", incorporated_on: "", state_code: canonicalState(entity.state_code) || "", gstin: "", pan: "", cin: "",
  });
  const [makeDefault, setMakeDefault] = useState(entity.is_default);
  const [moveStructure, setMoveStructure] = useState(true);
  const [result, setResult] = useState<ConversionResult | null>(null);
  const set = (key: keyof typeof v, value: string) => setV((prev) => ({ ...prev, [key]: value }));

  const go = useMutation({
    mutationFn: () => {
      const body: Record<string, unknown> = { make_default: makeDefault, move_org_structure: moveStructure };
      for (const [k, value] of Object.entries(v)) body[k] = value.trim() || null;
      return api.post<ConversionResult>(`/org/entities/${entity.id}/convert`, body);
    },
    onSuccess: (r) => { sync({ session: true }); setResult(r); },
  });
  const errors = formErrors(go.error, ["name", "legal_name", "entity_type", "books_start_date", "incorporated_on", "state_code", "gstin", "pan", "cin"]);
  const valid = v.name.trim() && v.books_start_date && v.entity_type !== entity.entity_type
    && (!v.gstin || GSTIN_PATTERN.test(v.gstin)) && (!v.pan || PAN_PATTERN.test(v.pan));

  if (result) {
    return (
      <Dialog open onOpenChange={(o) => { if (!o) onDone(result.successor.id); }} title="Conversion recorded"
        footer={<Button variant="primary" onClick={() => onDone(result.successor.id)}>Open {result.successor.name}</Button>}>
        <div className="space-y-3 text-[13.5px] leading-relaxed text-ink-2">
          <p><span className="font-medium text-ink">{result.predecessor.name}</span> keeps its books up to the day before {fmtDate(result.successor.books_start_date ?? "")}. <span className="font-medium text-ink">{result.successor.name}</span> starts from there.</p>
          <ul className="list-disc space-y-1 pl-5">
            <li>{plural(result.org_nodes_moved, "department or cost centre", "departments and cost centres")} moved across.</li>
            <li>{plural(result.members_rescoped, "member")} limited to the old entity now also see the new one.</li>
          </ul>
          {result.policies_to_review.length > 0 && (
            <Callout tone="warn" title="Approval policies to review">
              These policies name the old entity: {result.policies_to_review.map((p) => p.name).join(", ")}.
            </Callout>
          )}
          <Callout tone="info">Opening balances are not carried across automatically. Post them in the new entity once your CA has signed off the closing balance sheet.</Callout>
        </div>
      </Dialog>
    );
  }

  return (
    <Dialog open onOpenChange={(o) => { if (!o && !go.isPending) onClose(); }} size="lg" title={`Convert ${entity.name}`}
      description="For a change of legal form, such as an LLP becoming a private limited company. A new entity is created; the old one keeps its history untouched."
      footer={<><Button variant="ghost" onClick={onClose} disabled={go.isPending}>Cancel</Button>
        <Button variant="primary" icon={lockIcon} disabled={!valid} loading={go.isPending} onClick={() => go.mutate()}>Convert</Button></>}>
      <div className="space-y-4">
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="New name" error={errors.fields.name}>{(p) => <Input {...p} value={v.name} onChange={(e) => set("name", e.target.value)} />}</Field>
          <Field label="New legal form" error={errors.fields.entity_type ?? (v.entity_type === entity.entity_type ? "Pick a different form." : null)}>
            {(p) => <Select {...p} value={v.entity_type} onChange={(e) => set("entity_type", e.target.value)}>{ENTITY_TYPES.map((t) => <option key={t.value} value={t.value}>{t.label}</option>)}</Select>}
          </Field>
          <Field label="Books of the new entity start" error={errors.fields.books_start_date} hint="Usually the date on the certificate of conversion.">
            {(p) => <Input {...p} type="date" value={v.books_start_date} min={entity.books_start_date ?? undefined} onChange={(e) => set("books_start_date", e.target.value)} />}
          </Field>
          <Field label="Incorporated on" optional error={errors.fields.incorporated_on}>{(p) => <Input {...p} type="date" value={v.incorporated_on} onChange={(e) => set("incorporated_on", e.target.value)} />}</Field>
        </div>
        <IdentifierFields values={v} set={set} errors={errors.fields} />
        <div className="space-y-2">
          <label className="flex items-center gap-2.5 text-sm text-ink"><Checkbox checked={makeDefault} onChange={(e) => setMakeDefault(e.target.checked)} /> Make the new entity the default</label>
          <label className="flex items-center gap-2.5 text-sm text-ink"><Checkbox checked={moveStructure} onChange={(e) => setMoveStructure(e.target.checked)} /> Move departments and cost centres to the new entity</label>
        </div>
        <FormError message={errors.general} />
        <LockHint />
      </div>
    </Dialog>
  );
}
