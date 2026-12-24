"use client";

import { useMutation } from "@tanstack/react-query";
import {
  Archive, ChevronDown, ChevronRight, Lock, MoreHorizontal, Move, Network, Pencil, Plus, RotateCcw, Unlock, UserMinus, UserPlus, Users,
} from "lucide-react";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Avatar, Badge, Callout, Card, CardHeader, EmptyState, StatusBadge } from "@/components/ui/card";
import { Checkbox, Field, Input, MoneyInput, Select } from "@/components/ui/input";
import { Dialog, Menu, MenuContent, MenuItem, MenuSeparator, MenuTrigger, Segmented } from "@/components/ui/overlay";
import { Switch } from "@/components/ui/switch";
import { DataState } from "@/components/ui/table";
import { api, errorMessage } from "@/lib/api";
import { cn } from "@/lib/cn";
import { useSession } from "@/lib/session";
import { FormError, limitText, MemberSelect, useDirectoryMembers, useOrgChart, useOrgSync, useOrgTree } from "./shared";
import {
  descendantIds, flattenNodes, flattenSeats, formErrors, kindLabel, mayNest, NODE_CODE_PATTERN, NODE_KINDS, plural, seatDescendantIds,
  suggestCode, type NodeKind, type OrgTree, type Seat, type TreeEntity, type TreeNode,
} from "./types";

type View = "units" | "reporting";

export function StructureTab({ view, onViewChange }: { view: View; onViewChange: (view: View) => void }) {
  return (
    <div className="space-y-4">
      <Segmented value={view} onChange={onViewChange} options={[
        { value: "units", label: "Departments & cost centres" },
        { value: "reporting", label: "Positions & reporting" },
      ]} />
      {view === "units" ? <UnitsView /> : <ReportingView />}
    </div>
  );
}

/* ---------------------------------- units ---------------------------------- */

type NodeDialog =
  | { kind: "create"; entity: TreeEntity; parent: TreeNode | null }
  | { kind: "edit"; node: TreeNode }
  | { kind: "move"; node: TreeNode; entity: TreeEntity };

function UnitsView() {
  const { can } = useSession();
  const manage = can("org.manage");
  const [archived, setArchived] = useState(false);
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());
  const [dialog, setDialog] = useState<NodeDialog | null>(null);
  const tree = useOrgTree(archived);
  const sync = useOrgSync();
  const act = useMutation({
    mutationFn: ({ node, action }: { node: TreeNode; action: "lock" | "unlock" | "archive" | "restore" }) => api.post(`/org/nodes/${node.id}/${action}`),
    onSuccess: (_, { node, action }) => {
      sync();
      toast.success(`${node.name} ${{ lock: "locked", unlock: "unlocked", archive: "archived", restore: "restored" }[action]}`,
        { description: action === "lock" ? "New postings to it are refused; history stays visible." : undefined });
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const toggle = (id: string) => setCollapsed((prev) => { const next = new Set(prev); if (next.has(id)) next.delete(id); else next.add(id); return next; });
  const data: OrgTree | undefined = tree.data;

  return (
    <>
      <div className="flex items-center justify-between gap-3">
        <p className="text-[13px] text-ink-3">{data ? `${plural(data.total_nodes, "unit")} across ${plural(data.entities.length, "entity", "entities")}` : ""}</p>
        <label className="flex items-center gap-2 text-[13px] text-ink-2">
          <Switch checked={archived} onCheckedChange={setArchived} aria-label="Show archived units" /> Show archived
        </label>
      </div>
      <DataState loading={tree.isPending} error={tree.error} onRetry={() => void tree.refetch()} empty={(data?.entities.length ?? 0) === 0}
        emptyState={<Card><EmptyState icon={<Network className="h-6 w-6" />} title="No entities yet" description="Add a legal entity first; departments and cost centres sit inside one." /></Card>}>
        <div className="space-y-4">
          {data?.entities.map((entity) => {
            const rows = flattenNodes(entity.nodes).filter(({ node }) => !hiddenByCollapse(node, entity.nodes, collapsed));
            return (
              <Card key={entity.id}>
                <CardHeader title={<span className="flex items-center gap-2">{entity.name}{entity.is_default && <Badge tone="accent">Default</Badge>}</span>}
                  description={`${plural(entity.rollup.descendants, "unit")} · ${plural(entity.rollup.positions, "position")}${entity.rollup.vacant_positions ? ` (${entity.rollup.vacant_positions} vacant)` : ""}`}
                  action={manage && entity.status === "active" ? <Button size="sm" icon={<Plus className="h-3.5 w-3.5" />} onClick={() => setDialog({ kind: "create", entity, parent: null })}>Add unit</Button> : undefined} />
                {rows.length === 0 ? (
                  <p className="px-5 pb-5 text-[13px] text-ink-3">No departments or cost centres yet. Spend can still be booked to the entity as a whole.</p>
                ) : (
                  <ul aria-label={`${entity.name} structure`} className="pb-2">
                    {rows.map(({ node, depth }) => (
                      <li key={node.id}
                        className="group flex items-center gap-2 border-t border-line/60 py-2 pr-3" style={{ paddingLeft: 16 + depth * 22 }}>
                        <button type="button" className={cn("flex h-5 w-5 items-center justify-center rounded text-ink-3 hover:bg-surface-2", !node.children.length && "invisible")}
                          onClick={() => toggle(node.id)} aria-label={collapsed.has(node.id) ? `Expand ${node.name}` : `Collapse ${node.name}`}>
                          {collapsed.has(node.id) ? <ChevronRight className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
                        </button>
                        <div className={cn("min-w-0 flex-1", node.status === "archived" && "opacity-60")}>
                          <div className="flex flex-wrap items-center gap-1.5 text-sm">
                            <span className="font-medium text-ink">{node.name}</span>
                            <span className="font-mono text-[11px] text-ink-3">{node.code}</span>
                            <Badge>{kindLabel(node.kind)}</Badge>
                            {node.status !== "active" && <StatusBadge status={node.status} />}
                          </div>
                          <div className="text-xs text-ink-3">
                            {node.owner ? `Owner: ${node.owner.name}` : "No owner"}
                            {node.rollup.positions > 0 && ` · ${plural(node.rollup.positions, "position")}`}
                            {node.rollup.vacant_positions > 0 && <span className="text-warn"> · {node.rollup.vacant_positions} vacant</span>}
                          </div>
                        </div>
                        {manage && (
                          <Menu>
                            <MenuTrigger asChild>
                              <Button size="icon" variant="ghost" aria-label={`Actions for ${node.name}`}><MoreHorizontal className="h-4 w-4" /></Button>
                            </MenuTrigger>
                            <MenuContent>
                              {node.status === "active" && <MenuItem onSelect={() => setDialog({ kind: "create", entity, parent: node })}><Plus className="h-4 w-4" /> Add unit beneath</MenuItem>}
                              {node.status !== "archived" && <MenuItem onSelect={() => setDialog({ kind: "edit", node })}><Pencil className="h-4 w-4" /> Edit</MenuItem>}
                              {node.status !== "archived" && <MenuItem onSelect={() => setDialog({ kind: "move", node, entity })}><Move className="h-4 w-4" /> Move</MenuItem>}
                              <MenuSeparator />
                              {node.status === "active" && <MenuItem onSelect={() => act.mutate({ node, action: "lock" })}><Lock className="h-4 w-4" /> Lock for postings</MenuItem>}
                              {node.status === "locked" && <MenuItem onSelect={() => act.mutate({ node, action: "unlock" })}><Unlock className="h-4 w-4" /> Unlock</MenuItem>}
                              {node.status !== "archived" && <MenuItem tone="danger" onSelect={() => act.mutate({ node, action: "archive" })}><Archive className="h-4 w-4" /> Archive</MenuItem>}
                              {node.status === "archived" && <MenuItem onSelect={() => act.mutate({ node, action: "restore" })}><RotateCcw className="h-4 w-4" /> Restore</MenuItem>}
                            </MenuContent>
                          </Menu>
                        )}
                      </li>
                    ))}
                  </ul>
                )}
              </Card>
            );
          })}
          {data && data.unattached_positions.positions > 0 && (
            <p className="text-[13px] text-ink-3">{plural(data.unattached_positions.positions, "position")} not attached to any unit{data.unattached_positions.vacant_positions ? ` (${data.unattached_positions.vacant_positions} vacant)` : ""}.</p>
          )}
        </div>
      </DataState>
      {dialog?.kind === "create" && <NodeForm entity={dialog.entity} parent={dialog.parent} node={null} onClose={() => setDialog(null)} />}
      {dialog?.kind === "edit" && <NodeForm entity={null} parent={null} node={dialog.node} onClose={() => setDialog(null)} />}
      {dialog?.kind === "move" && <MoveDialog node={dialog.node} entity={dialog.entity} onClose={() => setDialog(null)} />}
    </>
  );
}

function hiddenByCollapse(node: TreeNode, roots: TreeNode[], collapsed: Set<string>): boolean {
  if (collapsed.size === 0 || node.parent_id === null) return false;
  const path: TreeNode[] = [];
  const find = (nodes: TreeNode[]): boolean => {
    for (const n of nodes) {
      if (n.id === node.id) return true;
      path.push(n);
      if (find(n.children)) return true;
      path.pop();
    }
    return false;
  };
  find(roots);
  return path.some((ancestor) => collapsed.has(ancestor.id));
}

function NodeForm({ entity, parent, node, onClose }: { entity: TreeEntity | null; parent: TreeNode | null; node: TreeNode | null; onClose: () => void }) {
  const sync = useOrgSync();
  const directory = useDirectoryMembers();
  const allowedKinds = NODE_KINDS.filter((k) => mayNest(k.value, parent?.kind));
  const [name, setName] = useState(node?.name ?? "");
  const [code, setCode] = useState(node?.code ?? "");
  const [codeTouched, setCodeTouched] = useState(Boolean(node));
  const [kind, setKind] = useState<NodeKind>(node?.kind ?? allowedKinds[Math.min(1, allowedKinds.length - 1)]?.value ?? "department");
  const [owner, setOwner] = useState<string | null>(node?.owner?.user_id ?? null);
  const effectiveCode = codeTouched ? code : suggestCode(name);

  const save = useMutation({
    mutationFn: () => {
      if (node) {
        const body: Record<string, unknown> = {};
        if (name.trim() !== node.name) body.name = name.trim();
        if (effectiveCode !== node.code) body.code = effectiveCode;
        if (kind !== node.kind) body.kind = kind;
        if (owner !== (node.owner?.user_id ?? null)) body.owner_user_id = owner;
        return api.patch(`/org/nodes/${node.id}`, body);
      }
      return api.post("/org/nodes", { entity_id: entity!.id, parent_id: parent?.id ?? null, kind, code: effectiveCode, name: name.trim(), owner_user_id: owner });
    },
    onSuccess: () => { sync(); toast.success(node ? "Unit updated" : `${name.trim()} added`); onClose(); },
  });
  const errors = formErrors(save.error, ["name", "code", "kind", "owner_user_id"]);
  const valid = name.trim().length > 0 && NODE_CODE_PATTERN.test(effectiveCode);
  const submit = (event: FormEvent) => { event.preventDefault(); if (valid) save.mutate(); };

  return (
    <Dialog open onOpenChange={(o) => { if (!o && !save.isPending) onClose(); }} title={node ? `Edit ${node.name}` : parent ? `New unit under ${parent.name}` : `New unit in ${entity?.name}`}
      footer={<><Button variant="ghost" onClick={onClose} disabled={save.isPending}>Cancel</Button><Button variant="primary" type="submit" form="org-node-form" disabled={!valid} loading={save.isPending}>{node ? "Save" : "Add unit"}</Button></>}>
      <form id="org-node-form" onSubmit={submit} className="space-y-4">
        <Field label="Name" error={errors.fields.name}>{(p) => <Input {...p} value={name} onChange={(e) => setName(e.target.value)} autoFocus maxLength={120} placeholder="Platform Engineering" />}</Field>
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Code" error={errors.fields.code ?? (effectiveCode && !NODE_CODE_PATTERN.test(effectiveCode) ? "Letters, digits, - _ . only; up to 32." : null)} hint="Shown on reports and exports.">
            {(p) => <Input {...p} value={effectiveCode} onChange={(e) => { setCodeTouched(true); setCode(e.target.value.toUpperCase()); }} className="font-mono" maxLength={32} />}
          </Field>
          <Field label="Kind" error={errors.fields.kind} hint={NODE_KINDS.find((k) => k.value === kind)?.hint}>
            {(p) => <Select {...p} value={kind} onChange={(e) => setKind(e.target.value as NodeKind)}>{(node ? NODE_KINDS : allowedKinds).map((k) => <option key={k.value} value={k.value}>{k.label}</option>)}</Select>}
          </Field>
        </div>
        <Field label="Owner" optional error={errors.fields.owner_user_id} hint="Gets budget alerts and is the default approver for spend here.">
          {(p) => <MemberSelect {...p} members={directory.data?.items ?? []} value={owner} onChange={setOwner} noneLabel="No owner" fallback={node?.owner} />}
        </Field>
        <FormError message={errors.general} />
      </form>
    </Dialog>
  );
}

function MoveDialog({ node, entity, onClose }: { node: TreeNode; entity: TreeEntity; onClose: () => void }) {
  const sync = useOrgSync();
  const blocked = descendantIds(node).add(node.id);
  const options = flattenNodes(entity.nodes).filter(({ node: n }) => !blocked.has(n.id) && n.status !== "archived" && mayNest(node.kind, n.kind));
  const [parent, setParent] = useState<string>(node.parent_id ?? "");
  const go = useMutation({
    mutationFn: () => api.post(`/org/nodes/${node.id}/move`, { parent_id: parent || null }),
    onSuccess: () => { sync(); toast.success(`${node.name} moved`); onClose(); },
  });
  const errors = formErrors(go.error, ["parent_id"]);
  return (
    <Dialog open onOpenChange={(o) => { if (!o && !go.isPending) onClose(); }} size="sm" title={`Move ${node.name}`}
      description="Everything beneath it moves too. Units stay within their legal entity."
      footer={<><Button variant="ghost" onClick={onClose} disabled={go.isPending}>Cancel</Button><Button variant="primary" disabled={parent === (node.parent_id ?? "")} loading={go.isPending} onClick={() => go.mutate()}>Move</Button></>}>
      <div className="space-y-4">
        <Field label="Place it under" error={errors.fields.parent_id} hint={`Only units of the same or a broader kind than a ${kindLabel(node.kind).toLowerCase()} are offered.`}>
          {(p) => (
            <Select {...p} value={parent} onChange={(e) => setParent(e.target.value)}>
              <option value="">Top level of {entity.name}</option>
              {options.map(({ node: n, depth }) => <option key={n.id} value={n.id}>{"\u00a0\u00a0".repeat(depth)}{n.name} ({kindLabel(n.kind)})</option>)}
            </Select>
          )}
        </Field>
        <FormError message={errors.general} />
      </div>
    </Dialog>
  );
}

/* -------------------------------- reporting -------------------------------- */

type SeatDialog = { kind: "create"; reportsTo: Seat | null } | { kind: "edit"; seat: Seat } | { kind: "assign"; seat: Seat };

function ReportingView() {
  const { can } = useSession();
  const manage = can("org.manage");
  const chart = useOrgChart();
  const tree = useOrgTree(false);
  const sync = useOrgSync();
  const [dialog, setDialog] = useState<SeatDialog | null>(null);
  const seatAction = useMutation({
    mutationFn: ({ seat, action }: { seat: Seat; action: "vacate" | "archive" }) =>
      action === "vacate" ? api.delete(`/org/positions/${seat.id}/holder`) : api.delete(`/org/positions/${seat.id}`),
    onSuccess: (_, { seat, action }) => {
      sync();
      toast.success(action === "vacate" ? `${seat.title} is now vacant` : `${seat.title} archived`,
        { description: action === "vacate" ? "Approvals routed to it go to the escalation proxy until it is filled." : undefined });
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const data = chart.data;
  const rows = data ? flattenSeats(data.roots) : [];

  return (
    <>
      {data && (
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          {[["Positions", data.summary.positions], ["Filled", data.summary.filled], ["Vacant", data.summary.vacant], ["Inactive holders", data.summary.inactive_holders]].map(([label, value]) => (
            <Card key={label as string} className="p-4"><div className="eyebrow">{label}</div><div className="num mt-1 text-xl text-ink">{value}</div></Card>
          ))}
        </div>
      )}
      {data && data.summary.inactive_holders > 0 && (
        <Callout tone="warn" title="Some seats are held by people who cannot act">Suspended, removed or expired holders cannot approve. Reassign those seats so approvals do not stall.</Callout>
      )}
      <Card>
        <CardHeader title="Reporting lines" description="Approvals can be routed to a position, so they follow the seat when people change."
          action={manage ? <Button size="sm" variant="primary" icon={<Plus className="h-3.5 w-3.5" />} onClick={() => setDialog({ kind: "create", reportsTo: null })}>New position</Button> : undefined} />
        <DataState loading={chart.isPending} error={chart.error} onRetry={() => void chart.refetch()} empty={rows.length === 0}
          emptyState={<EmptyState icon={<Users className="h-6 w-6" />} title="No positions yet" description="Create seats such as CFO or Finance Manager, then route approvals to them." />}>
          <ul aria-label="Reporting lines" className="pb-2">
            {rows.map(({ seat, depth }) => (
              <li key={seat.id} className="flex items-center gap-3 border-t border-line/60 py-2.5 pr-3" style={{ paddingLeft: 20 + depth * 24 }}>
                {seat.holder ? <Avatar name={seat.holder.name} size={30} /> : <span className="flex h-[30px] w-[30px] items-center justify-center rounded-full border border-dashed border-line-strong text-ink-3"><UserPlus className="h-3.5 w-3.5" /></span>}
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-1.5 text-sm">
                    <span className="font-medium text-ink">{seat.title}</span>
                    {seat.vacant && <Badge tone="warn">Vacant</Badge>}
                    {seat.holder && !seat.holder.active && <Badge tone="neg">Holder inactive</Badge>}
                    {seat.node && <Badge>{seat.node.name}</Badge>}
                  </div>
                  <div className="truncate text-xs text-ink-3">
                    {seat.holder ? seat.holder.name : "Nobody in this seat"}
                    {seat.approval_limit_minor !== null && ` · approves up to ${limitText(seat.approval_limit_minor)}`}
                    {seat.total_reports > 0 && ` · ${plural(seat.total_reports, "report")}`}
                  </div>
                </div>
                {manage && (
                  <Menu>
                    <MenuTrigger asChild><Button size="icon" variant="ghost" aria-label={`Actions for ${seat.title}`}><MoreHorizontal className="h-4 w-4" /></Button></MenuTrigger>
                    <MenuContent>
                      <MenuItem onSelect={() => setDialog({ kind: "assign", seat })}><UserPlus className="h-4 w-4" /> {seat.holder ? "Change holder" : "Assign someone"}</MenuItem>
                      {seat.holder && <MenuItem onSelect={() => seatAction.mutate({ seat, action: "vacate" })}><UserMinus className="h-4 w-4" /> Make vacant</MenuItem>}
                      <MenuItem onSelect={() => setDialog({ kind: "create", reportsTo: seat })}><Plus className="h-4 w-4" /> Add a report</MenuItem>
                      <MenuItem onSelect={() => setDialog({ kind: "edit", seat })}><Pencil className="h-4 w-4" /> Edit</MenuItem>
                      <MenuSeparator />
                      <MenuItem tone="danger" onSelect={() => seatAction.mutate({ seat, action: "archive" })}><Archive className="h-4 w-4" /> Archive</MenuItem>
                    </MenuContent>
                  </Menu>
                )}
              </li>
            ))}
          </ul>
        </DataState>
      </Card>
      {data && data.members_without_position.length > 0 && (
        <p className="text-[13px] text-ink-3">Not in any position: {data.members_without_position.map((m) => m.name).join(", ")}.</p>
      )}
      {(dialog?.kind === "create" || dialog?.kind === "edit") && (
        <SeatForm seat={dialog.kind === "edit" ? dialog.seat : null} reportsTo={dialog.kind === "create" ? dialog.reportsTo : null}
          allSeats={rows.map((r) => r.seat)} units={tree.data?.entities.flatMap((e) => flattenNodes(e.nodes).map(({ node }) => ({ node, entity: e.name }))) ?? []}
          onClose={() => setDialog(null)} />
      )}
      {dialog?.kind === "assign" && <AssignDialog seat={dialog.seat} onClose={() => setDialog(null)} />}
    </>
  );
}

function SeatForm({ seat, reportsTo, allSeats, units, onClose }: {
  seat: Seat | null; reportsTo: Seat | null; allSeats: Seat[]; units: { node: TreeNode; entity: string }[]; onClose: () => void;
}) {
  const sync = useOrgSync();
  const directory = useDirectoryMembers();
  const [title, setTitle] = useState(seat?.title ?? "");
  const [nodeId, setNodeId] = useState(seat?.node?.id ?? reportsTo?.node?.id ?? "");
  const [parentId, setParentId] = useState(seat?.reports_to_id ?? reportsTo?.id ?? "");
  const [holder, setHolder] = useState<string | null>(null);
  const [limited, setLimited] = useState(seat ? seat.approval_limit_minor !== null : false);
  const [limit, setLimit] = useState<number | null>(seat?.approval_limit_minor ?? null);
  const blocked = seat ? seatDescendantIds(seat).add(seat.id) : new Set<string>();

  const save = useMutation({
    mutationFn: () => {
      const nextLimit = limited ? limit : null;
      if (seat) {
        const body: Record<string, unknown> = {};
        if (title.trim() !== seat.title) body.title = title.trim();
        if ((nodeId || null) !== (seat.node?.id ?? null)) body.node_id = nodeId || null;
        if ((parentId || null) !== seat.reports_to_id) body.reports_to_id = parentId || null;
        if (nextLimit !== seat.approval_limit_minor) body.approval_limit_minor = nextLimit;
        return api.patch(`/org/positions/${seat.id}`, body);
      }
      return api.post("/org/positions", { title: title.trim(), node_id: nodeId || null, reports_to_id: parentId || null, holder_user_id: holder, approval_limit_minor: nextLimit });
    },
    onSuccess: () => { sync(); toast.success(seat ? "Position updated" : `${title.trim()} created`); onClose(); },
  });
  const errors = formErrors(save.error, ["title", "node_id", "reports_to_id", "holder_user_id", "approval_limit_minor"]);
  const valid = title.trim().length > 0 && (!limited || limit !== null);
  const submit = (event: FormEvent) => { event.preventDefault(); if (valid) save.mutate(); };

  return (
    <Dialog open onOpenChange={(o) => { if (!o && !save.isPending) onClose(); }} title={seat ? `Edit ${seat.title}` : "New position"}
      footer={<><Button variant="ghost" onClick={onClose} disabled={save.isPending}>Cancel</Button><Button variant="primary" type="submit" form="org-seat-form" disabled={!valid} loading={save.isPending}>{seat ? "Save" : "Create"}</Button></>}>
      <form id="org-seat-form" onSubmit={submit} className="space-y-4">
        <Field label="Title" error={errors.fields.title}>{(p) => <Input {...p} value={title} onChange={(e) => setTitle(e.target.value)} autoFocus maxLength={120} placeholder="Finance Manager" />}</Field>
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Reports to" optional error={errors.fields.reports_to_id}>
            {(p) => <Select {...p} value={parentId} onChange={(e) => setParentId(e.target.value)}><option value="">Nobody (top of the chart)</option>{allSeats.filter((s) => !blocked.has(s.id)).map((s) => <option key={s.id} value={s.id}>{s.title}{s.holder ? ` — ${s.holder.name}` : ""}</option>)}</Select>}
          </Field>
          <Field label="Unit" optional error={errors.fields.node_id}>
            {(p) => <Select {...p} value={nodeId} onChange={(e) => setNodeId(e.target.value)}><option value="">Not attached</option>{units.filter(({ node }) => node.status !== "archived").map(({ node, entity }) => <option key={node.id} value={node.id}>{node.name} · {entity}</option>)}</Select>}
          </Field>
        </div>
        {!seat && (
          <Field label="Holder" optional error={errors.fields.holder_user_id}>
            {(p) => <MemberSelect {...p} members={directory.data?.items ?? []} value={holder} onChange={setHolder} noneLabel="Leave vacant" />}
          </Field>
        )}
        <div className="space-y-2">
          <label className="flex items-center gap-2.5 text-sm text-ink"><Checkbox checked={limited} onChange={(e) => setLimited(e.target.checked)} /> This seat approves only up to a limit</label>
          {limited && <Field label="Seat approval limit" error={errors.fields.approval_limit_minor} hint="The holder’s own member limit still applies; the lower of the two wins.">{(p) => <MoneyInput {...p} value={limit} onValueChange={setLimit} />}</Field>}
        </div>
        <FormError message={errors.general} />
      </form>
    </Dialog>
  );
}

function AssignDialog({ seat, onClose }: { seat: Seat; onClose: () => void }) {
  const sync = useOrgSync();
  const directory = useDirectoryMembers();
  const [userId, setUserId] = useState<string | null>(seat.holder?.user_id ?? null);
  const go = useMutation({
    mutationFn: () => api.put(`/org/positions/${seat.id}/holder`, { user_id: userId }),
    onSuccess: () => { sync(); toast.success(`${seat.title} assigned`); onClose(); },
  });
  const errors = formErrors(go.error, ["user_id"]);
  return (
    <Dialog open onOpenChange={(o) => { if (!o && !go.isPending) onClose(); }} size="sm" title={`Who sits in ${seat.title}?`}
      description="Approvals routed to this position go to whoever holds it."
      footer={<><Button variant="ghost" onClick={onClose} disabled={go.isPending}>Cancel</Button><Button variant="primary" disabled={!userId || userId === seat.holder?.user_id} loading={go.isPending} onClick={() => go.mutate()}>Assign</Button></>}>
      <div className="space-y-4">
        <Field label="Person" error={errors.fields.user_id}>
          {(p) => <MemberSelect {...p} members={directory.data?.items ?? []} value={userId} onChange={setUserId} noneLabel="Pick someone" fallback={seat.holder} />}
        </Field>
        <FormError message={errors.general} />
      </div>
    </Dialog>
  );
}
