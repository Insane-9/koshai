"use client";

import { useMutation } from "@tanstack/react-query";
import { Check, Lock, Pencil, Plus, Shield, Trash2 } from "lucide-react";
import { useMemo, useState, type FormEvent } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Badge, Card, CardHeader, EmptyState } from "@/components/ui/card";
import { ConfirmDialog } from "@/components/ui/confirm";
import { Checkbox, Field, Input, Textarea } from "@/components/ui/input";
import { Dialog, Sheet } from "@/components/ui/overlay";
import { DataState, Table, Td, Th, THead, Tr } from "@/components/ui/table";
import { api, errorMessage } from "@/lib/api";
import { useSession } from "@/lib/session";
import { FormError, LockHint, lockIcon, useOrgSync, usePermissionCatalogue, useRoles } from "./shared";
import { formErrors, plural, roleHolds, type CatalogueModule, type PermissionCatalogue, type Role } from "./types";

export function RolesTab() {
  const { can } = useSession();
  const manage = can("org.roles.manage");
  const roles = useRoles();
  const catalogue = usePermissionCatalogue();
  const [viewing, setViewing] = useState<Role | null>(null);
  const [editing, setEditing] = useState<Role | "new" | null>(null);
  const [deleting, setDeleting] = useState<Role | null>(null);
  const all = roles.data?.items ?? [];
  const system = all.filter((r) => r.is_system);
  const custom = all.filter((r) => !r.is_system);

  const table = (list: Role[]) => (
    <Table>
      <THead>
        <tr><Th>Role</Th><Th>Can approve</Th><Th num>Permissions</Th><Th num>Members</Th>{manage && <Th className="text-right">Actions</Th>}</tr>
      </THead>
      <tbody>
        {list.map((r) => (
          <Tr key={r.id} interactive tabIndex={0} onClick={() => setViewing(r)}
            onKeyDown={(e) => { if (e.key === "Enter") setViewing(r); }}>
            <Td>
              <div className="font-medium text-ink">{r.name}</div>
              {r.description && <div className="max-w-md truncate text-xs text-ink-3">{r.description}</div>}
            </Td>
            <Td>{r.grants_approval ? <Badge tone="pos">Approver</Badge> : <span className="text-[13px] text-ink-3">No</span>}</Td>
            <Td num>{r.permissions.includes("*") ? "All" : r.permissions.length}</Td>
            <Td num>{r.member_count}</Td>
            {manage && (
              <Td className="text-right" onClick={(e) => e.stopPropagation()}>
                {r.editable ? (
                  <div className="flex justify-end gap-1">
                    <Button size="sm" variant="ghost" icon={<Pencil className="h-3.5 w-3.5" />} onClick={() => setEditing(r)}>Edit</Button>
                    <Button size="sm" variant="ghost" icon={<Trash2 className="h-3.5 w-3.5" />} onClick={() => setDeleting(r)} aria-label={`Delete ${r.name}`} />
                  </div>
                ) : r.is_system ? <span className="inline-flex items-center gap-1 text-xs text-ink-3"><Lock className="h-3 w-3" /> Built in</span> : <span className="text-xs text-ink-3">Holds more than you</span>}
              </Td>
            )}
          </Tr>
        ))}
      </tbody>
    </Table>
  );

  return (
    <div className="space-y-5">
      <Card>
        <CardHeader title="Custom roles" description="Built from the same permissions as the system roles. You can only include permissions you hold yourself."
          action={manage ? <Button size="sm" variant="primary" icon={<Plus className="h-3.5 w-3.5" />} onClick={() => setEditing("new")} disabled={catalogue.isPending}>New role</Button> : undefined} />
        <DataState loading={roles.isPending} error={roles.error} onRetry={() => void roles.refetch()} empty={custom.length === 0}
          emptyState={<EmptyState icon={<Shield className="h-6 w-6" />} title="No custom roles yet"
            description="Use one when a system role gives too much or too little — for example a payroll clerk who must not see the general ledger." />}>
          {table(custom)}
        </DataState>
      </Card>
      <Card>
        <CardHeader title="System roles" description="Fixed. Copy one into a custom role if you need something in between." />
        <DataState loading={roles.isPending} error={roles.error} empty={system.length === 0} emptyState={null}>{table(system)}</DataState>
      </Card>

      {viewing && <RoleSheet role={viewing} catalogue={catalogue.data} onClose={() => setViewing(null)}
        onEdit={viewing.editable && manage ? () => { setEditing(viewing); setViewing(null); } : undefined}
        onCopy={manage ? () => { setEditing({ ...viewing, id: "", key: "", name: `${viewing.name} (copy)`, is_system: false }); setViewing(null); } : undefined} />}
      {editing && catalogue.data && <RoleEditor role={editing === "new" ? null : editing} catalogue={catalogue.data} onClose={() => setEditing(null)} />}
      {deleting && <DeleteRole role={deleting} onClose={() => setDeleting(null)} />}
    </div>
  );
}

function RoleSheet({ role, catalogue, onClose, onEdit, onCopy }: { role: Role; catalogue: PermissionCatalogue | undefined; onClose: () => void; onEdit?: () => void; onCopy?: () => void }) {
  const modules = (catalogue?.modules ?? [])
    .map((m) => ({ ...m, permissions: m.permissions.filter((p) => roleHolds(role, p.key)) }))
    .filter((m) => m.permissions.length > 0);
  return (
    <Sheet open onOpenChange={(open) => { if (!open) onClose(); }} title={role.name} description={role.description ?? (role.is_system ? "System role" : "Custom role")}
      footer={<>{onCopy && <Button variant="ghost" onClick={onCopy}>Copy into a new role</Button>}{onEdit && <Button icon={<Pencil className="h-4 w-4" />} onClick={onEdit}>Edit</Button>}<Button onClick={onClose}>Close</Button></>}>
      <div className="space-y-4">
        <div className="flex flex-wrap gap-1.5">
          {role.is_system ? <Badge>System</Badge> : <Badge tone="accent">Custom</Badge>}
          {role.grants_approval && <Badge tone="pos">Can approve</Badge>}
          <Badge>{plural(role.member_count, "member")}</Badge>
        </div>
        {role.permissions.includes("*") && <p className="text-sm text-ink-2">Holds every permission, including ones added in future.</p>}
        {modules.map((m) => (
          <section key={m.module}>
            <div className="eyebrow mb-1.5">{m.label}</div>
            <ul className="space-y-1">
              {m.permissions.map((p) => (
                <li key={p.key} className="flex items-start gap-2 text-[13.5px] text-ink">
                  <Check className="mt-0.5 h-3.5 w-3.5 shrink-0 text-pos" aria-hidden="true" />
                  <span>{p.description}<span className="ml-1.5 font-mono text-[11px] text-ink-3">{p.key}</span></span>
                </li>
              ))}
            </ul>
          </section>
        ))}
      </div>
    </Sheet>
  );
}

function RoleEditor({ role, catalogue, onClose }: { role: Role | null; catalogue: PermissionCatalogue; onClose: () => void }) {
  const sync = useOrgSync();
  const creating = !role || !role.id;
  const initial = useMemo(() => {
    if (!role) return new Set<string>();
    const out = new Set<string>();
    for (const m of catalogue.modules) for (const p of m.permissions) if (p.held && roleHolds(role, p.key)) out.add(p.key);
    return out;
  }, [role, catalogue]);
  const [name, setName] = useState(role?.name ?? "");
  const [description, setDescription] = useState(role?.description ?? "");
  const [picked, setPicked] = useState<Set<string>>(initial);
  const [filter, setFilter] = useState("");

  const toggle = (key: string, on: boolean) => setPicked((prev) => { const next = new Set(prev); if (on) next.add(key); else next.delete(key); return next; });
  const toggleModule = (m: CatalogueModule, on: boolean) => setPicked((prev) => {
    const next = new Set(prev);
    for (const p of m.permissions) if (p.held) { if (on) next.add(p.key); else next.delete(p.key); }
    return next;
  });

  const save = useMutation({
    mutationFn: () => {
      const body = { name: name.trim(), description: description.trim() || null, permissions: [...picked].sort() };
      return creating ? api.post<Role>("/org/roles", body) : api.patch<Role>(`/org/roles/${role!.id}`, body);
    },
    onSuccess: (saved) => { sync({ session: true }); toast.success(creating ? `Role “${saved.name}” created` : "Role updated"); onClose(); },
  });
  const errors = formErrors(save.error, ["name", "description", "permissions"]);
  const valid = name.trim().length >= 2 && picked.size > 0;
  const submit = (event: FormEvent) => { event.preventDefault(); if (valid) save.mutate(); };
  const needle = filter.trim().toLowerCase();
  const modules = catalogue.modules
    .map((m) => ({ ...m, permissions: needle ? m.permissions.filter((p) => p.key.includes(needle) || p.description.toLowerCase().includes(needle) || m.label.toLowerCase().includes(needle)) : m.permissions }))
    .filter((m) => m.permissions.length > 0);

  return (
    <Dialog open onOpenChange={(open) => { if (!open && !save.isPending) onClose(); }} size="lg" title={creating ? "New role" : `Edit ${role!.name}`}
      description={creating ? undefined : role!.member_count > 0 ? `Changes apply at once to ${plural(role!.member_count, "member")}.` : undefined}
      footer={<><span className="mr-auto text-[13px] text-ink-3">{plural(picked.size, "permission")} selected</span>
        <Button variant="ghost" onClick={onClose} disabled={save.isPending}>Cancel</Button>
        <Button variant="primary" type="submit" form="org-role-form" icon={lockIcon} disabled={!valid} loading={save.isPending}>{creating ? "Create role" : "Save role"}</Button></>}>
      <form id="org-role-form" onSubmit={submit} className="space-y-4">
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Name" error={errors.fields.name}>{(p) => <Input {...p} value={name} onChange={(e) => setName(e.target.value)} maxLength={60} autoFocus />}</Field>
          <Field label="Description" optional error={errors.fields.description}>{(p) => <Textarea {...p} value={description} onChange={(e) => setDescription(e.target.value)} maxLength={500} rows={1} />}</Field>
        </div>
        <div>
          <div className="mb-2 flex items-center justify-between gap-3">
            <span className="text-[13px] font-medium text-ink-2">Permissions</span>
            <Input aria-label="Filter permissions" placeholder="Filter" value={filter} onChange={(e) => setFilter(e.target.value)} className="h-8 max-w-48" />
          </div>
          {errors.fields.permissions && <p role="alert" className="mb-2 text-xs text-neg">{errors.fields.permissions}</p>}
          <div className="max-h-[46vh] space-y-3 overflow-y-auto rounded-[12px] border border-line p-3">
            {modules.map((m) => {
              const held = m.permissions.filter((p) => p.held);
              const on = held.filter((p) => picked.has(p.key)).length;
              return (
                <fieldset key={m.module} className="space-y-1.5">
                  <legend className="flex w-full items-center gap-2.5 text-[13px] font-semibold text-ink">
                    <Checkbox aria-label={`All of ${m.label}`} checked={held.length > 0 && on === held.length} disabled={held.length === 0}
                      onChange={(e) => toggleModule(m, e.target.checked)} />
                    {m.label}<span className="font-normal text-ink-3">{on}/{m.permissions.length}</span>
                  </legend>
                  {m.permissions.map((p) => (
                    <label key={p.key} className={`ml-6 flex items-start gap-2.5 text-[13px] ${p.held ? "text-ink" : "text-ink-3"}`}>
                      <Checkbox className="mt-0.5" checked={picked.has(p.key)} disabled={!p.held} onChange={(e) => toggle(p.key, e.target.checked)} />
                      <span>{p.description}<span className="ml-1.5 font-mono text-[11px] text-ink-3">{p.key}</span>{!p.held && <span className="ml-1.5 text-[11px]">· you don’t hold this</span>}</span>
                    </label>
                  ))}
                </fieldset>
              );
            })}
            {modules.length === 0 && <p className="text-[13px] text-ink-3">No permission matches “{filter}”.</p>}
          </div>
        </div>
        <FormError message={errors.general} />
        <LockHint />
      </form>
    </Dialog>
  );
}

function DeleteRole({ role, onClose }: { role: Role; onClose: () => void }) {
  const sync = useOrgSync();
  const go = useMutation({
    mutationFn: () => api.delete(`/org/roles/${role.id}`),
    onSuccess: () => { sync(); toast.success(`Role “${role.name}” deleted`); onClose(); },
  });
  return (
    <ConfirmDialog open onOpenChange={(open) => { if (!open) onClose(); }} title={`Delete “${role.name}”?`}
      description={role.member_count > 0 ? `${plural(role.member_count, "member")} still hold this role. Move them to another role first.` : "Nobody holds it, so nothing else changes."}
      confirmLabel="Delete role" busy={go.isPending} error={go.error ? errorMessage(go.error) : null} onConfirm={() => go.mutate()}>
      <LockHint />
    </ConfirmDialog>
  );
}
