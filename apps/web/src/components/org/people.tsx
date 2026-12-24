"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import { KeyRound, LogOut, MailPlus, RotateCw, Search, ShieldOff, UserCheck, UserMinus, Users, X } from "lucide-react";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Avatar, Badge, Callout, Card, CardHeader, EmptyState, StatusBadge } from "@/components/ui/card";
import { ConfirmDialog } from "@/components/ui/confirm";
import { Checkbox, Field, Input, MoneyInput, Select, Textarea } from "@/components/ui/input";
import { Dialog, Segmented, Sheet } from "@/components/ui/overlay";
import { DataState, Pagination, Table, Td, Th, THead, Tr } from "@/components/ui/table";
import { api, errorMessage, type Page as Paged } from "@/lib/api";
import { fmtDate } from "@/lib/format";
import { useNow } from "@/lib/use-now";
import { useSession } from "@/lib/session";
import {
  EntityScopePicker, Fact, FormError, LockHint, lockIcon, limitText, scopeText, useEntities, useOrgSync, useRoles,
} from "./shared";
import {
  AUDITOR_MAX_DAYS, AUDITOR_ROLE, daysUntil, endOfDayIST, formErrors, invitationNeedsStepUp, istDay, OWNER_ROLE, orgKeys,
  unassignableReason, type Invitation, type Member, type Role,
} from "./types";

const PAGE = 50;
type StatusFilter = "active" | "suspended" | "removed" | "all";

/* ----------------------------------- tab ----------------------------------- */

export function PeopleTab({ onInvite }: { onInvite: () => void }) {
  const { can } = useSession();
  const manage = can("org.members.manage");
  const [status, setStatus] = useState<StatusFilter>("active");
  const [query, setQuery] = useState("");
  const [offset, setOffset] = useState(0);
  const [openId, setOpenId] = useState<string | null>(null);
  const entities = useEntities();

  const filter = { status, q: query.trim(), offset };
  const members = useQuery({
    queryKey: orgKeys.members(filter),
    queryFn: () => api.get<Paged<Member>>("/org/members", { status, q: query.trim() || undefined, limit: PAGE, offset }),
    placeholderData: (previous) => previous,
  });
  const list = members.data?.items ?? [];

  return (
    <div className="space-y-5">
      <Card>
        <div className="flex flex-wrap items-center gap-3 border-b border-line px-5 py-3">
          <div className="relative min-w-0 flex-1 sm:max-w-xs">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 h-4 w-4 -translate-y-1/2 text-ink-3" aria-hidden="true" />
            <Input aria-label="Search people" placeholder="Search by name or email" value={query} className="pl-8"
              onChange={(e) => { setQuery(e.target.value); setOffset(0); }} />
          </div>
          <Segmented size="sm" value={status} onChange={(v) => { setStatus(v); setOffset(0); }} options={[
            { value: "active", label: "Active" },
            { value: "suspended", label: "Suspended" },
            { value: "removed", label: "Removed" },
            { value: "all", label: "All" },
          ]} />
          <span className="ml-auto text-[13px] text-ink-3">{members.data?.total !== undefined ? `${members.data.total} ${members.data.total === 1 ? "person" : "people"}` : ""}</span>
        </div>
        <DataState
          loading={members.isPending}
          error={members.error}
          onRetry={() => void members.refetch()}
          empty={list.length === 0}
          emptyState={
            <EmptyState icon={<Users className="h-6 w-6" />}
              title={query.trim() ? "Nobody matches that search" : status === "active" ? "No active members" : `No ${status === "all" ? "" : status} members`}
              description={manage && status === "active" && !query.trim() ? "Invite a teammate or an external auditor." : undefined}
              action={manage && status === "active" && !query.trim() ? <Button variant="primary" icon={<MailPlus className="h-4 w-4" />} onClick={onInvite}>Invite member</Button> : undefined} />
          }
        >
          <Table>
            <THead>
              <tr>
                <Th>Person</Th>
                <Th>Role</Th>
                <Th>Entities</Th>
                <Th num>Approval limit</Th>
                <Th>Authenticator</Th>
                <Th>Status</Th>
              </tr>
            </THead>
            <tbody>
              {list.map((m) => (
                <Tr key={m.membership_id} interactive tabIndex={0} onClick={() => setOpenId(m.user_id)}
                  onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); setOpenId(m.user_id); } }}>
                  <Td>
                    <div className="flex min-w-0 items-center gap-2.5">
                      <Avatar name={m.name} size={28} />
                      <div className="min-w-0">
                        <div className="flex items-center gap-1.5 font-medium text-ink">
                          <span className="truncate">{m.name}</span>
                          {m.is_me && <Badge tone="accent">You</Badge>}
                        </div>
                        <div className="truncate text-xs text-ink-3">{m.email}</div>
                      </div>
                    </div>
                  </Td>
                  <Td>
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Badge tone={m.can_approve ? "pos" : "neutral"}>{m.role_name}</Badge>
                      {m.is_escalation_proxy && <Badge tone="info">Proxy</Badge>}
                    </div>
                    {m.expires_at && <div className={m.expired ? "mt-0.5 text-xs text-neg" : "mt-0.5 text-xs text-ink-3"}>{m.expired ? "Access ended" : "Until"} {fmtDate(m.expires_at)}</div>}
                  </Td>
                  <Td className="text-[13px] text-ink-2">{scopeText(m.entity_scope, entities.data?.items)}</Td>
                  <Td num>{limitText(m.approval_limit_minor)}</Td>
                  <Td>{m.mfa_enrolled ? <Badge tone="pos">Enrolled</Badge> : <Badge tone="warn">Not set up</Badge>}</Td>
                  <Td><StatusBadge status={m.status} /></Td>
                </Tr>
              ))}
            </tbody>
          </Table>
          {members.data && <div className="border-t border-line px-5 py-2"><Pagination total={members.data.total ?? 0} limit={PAGE} offset={offset} onChange={setOffset} /></div>}
        </DataState>
      </Card>

      {manage && <PendingInvitations onInvite={onInvite} />}

      {openId && <MemberSheet userId={openId} onClose={() => setOpenId(null)} />}
    </div>
  );
}

/* ------------------------------- invitations ------------------------------- */

function PendingInvitations({ onInvite }: { onInvite: () => void }) {
  const sync = useOrgSync();
  const now = useNow();
  const [withdrawing, setWithdrawing] = useState<Invitation | null>(null);
  const invites = useQuery({
    queryKey: orgKeys.invitations("pending"),
    queryFn: () => api.get<Paged<Invitation>>("/org/invitations", { status: "pending" }),
  });
  const resend = useMutation({
    mutationFn: (id: string) => api.post<Invitation>(`/org/invitations/${id}/resend`),
    onSuccess: (inv) => { sync(); toast.success(`A new link was sent to ${inv.email}`, { description: "The earlier link no longer works." }); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const withdraw = useMutation({
    mutationFn: (id: string) => api.delete(`/org/invitations/${id}`),
    onSuccess: () => { sync(); toast.success("Invitation withdrawn"); setWithdrawing(null); },
  });
  const list = invites.data?.items ?? [];

  return (
    <Card>
      <CardHeader title="Pending invitations" description="Links are valid for seven days. Resending issues a new link and cancels the old one."
        action={<Button size="sm" icon={<MailPlus className="h-3.5 w-3.5" />} onClick={onInvite}>Invite</Button>} />
      <DataState loading={invites.isPending} error={invites.error} onRetry={() => void invites.refetch()} empty={list.length === 0}
        emptyState={<p className="px-5 pb-5 text-[13px] text-ink-3">No invitations are waiting.</p>}>
        <Table>
          <THead>
            <tr><Th>Email</Th><Th>Role</Th><Th>Invited by</Th><Th>Link expires</Th><Th className="text-right">Actions</Th></tr>
          </THead>
          <tbody>
            {list.map((inv) => {
              const days = daysUntil(inv.expires_at, now);
              return (
                <Tr key={inv.id}>
                  <Td className="font-medium text-ink">{inv.email}</Td>
                  <Td>
                    {inv.role_name}
                    {inv.membership_expires_at && <div className="text-xs text-ink-3">Access until {fmtDate(inv.membership_expires_at)}</div>}
                  </Td>
                  <Td className="text-[13px] text-ink-2">{inv.invited_by_name ?? "—"}</Td>
                  <Td className={days <= 1 ? "text-warn" : "text-ink-2"}>{fmtDate(inv.expires_at)}{days >= 0 && <span className="ml-1 text-xs text-ink-3">({days <= 0 ? "today" : `${days}d`})</span>}</Td>
                  <Td className="text-right">
                    <div className="flex justify-end gap-1.5">
                      <Button size="sm" variant="ghost" icon={<RotateCw className="h-3.5 w-3.5" />}
                        loading={resend.isPending && resend.variables === inv.id} onClick={() => resend.mutate(inv.id)}>Resend</Button>
                      <Button size="sm" variant="ghost" icon={<X className="h-3.5 w-3.5" />} onClick={() => { withdraw.reset(); setWithdrawing(inv); }}>Withdraw</Button>
                    </div>
                  </Td>
                </Tr>
              );
            })}
          </tbody>
        </Table>
      </DataState>
      <ConfirmDialog open={withdrawing !== null} onOpenChange={(open) => { if (!open) setWithdrawing(null); }}
        title="Withdraw this invitation?" description="The link stops working straight away. You can invite them again later."
        confirmLabel="Withdraw" busy={withdraw.isPending} error={withdraw.error ? errorMessage(withdraw.error) : null}
        onConfirm={() => withdrawing && withdraw.mutate(withdrawing.id)}>
        <p className="text-sm text-ink">{withdrawing?.email}</p>
      </ConfirmDialog>
    </Card>
  );
}

export function InviteDialog({ onClose }: { onClose: () => void }) {
  const sync = useOrgSync();
  const { session } = useSession();
  const roles = useRoles();
  const entities = useEntities();
  const assignable = (roles.data?.items ?? []).filter((r) => r.assignable);
  const [email, setEmail] = useState("");
  const [roleKey, setRoleKey] = useState<string>("");
  const [scope, setScope] = useState<string[] | null>(null);
  const [limited, setLimited] = useState(false);
  const [limit, setLimit] = useState<number | null>(null);
  const [expires, setExpires] = useState("");
  const now = useNow();

  const effectiveKey = roleKey || assignable.find((r) => r.key === "accountant")?.key || assignable[0]?.key || "";
  const role = assignable.find((r) => r.key === effectiveKey) ?? null;
  const isAuditor = role?.key === AUDITOR_ROLE;
  const isOwner = role?.key === OWNER_ROLE;
  const needsCode = invitationNeedsStepUp(role);

  const send = useMutation({
    mutationFn: () => api.post<Invitation>("/org/invitations", {
      email: email.trim(),
      role_key: effectiveKey,
      entity_scope: isOwner ? null : scope,
      approval_limit_minor: limited && role?.grants_approval ? limit : null,
      expires_at: expires && !isOwner ? endOfDayIST(expires) : null,
    }),
    onSuccess: (inv) => { sync(); toast.success(`Invitation sent to ${inv.email}`); onClose(); },
  });
  const errors = formErrors(send.error, ["email", "role_key", "entity_scope", "approval_limit_minor", "expires_at"]);
  const scopeInvalid = scope !== null && scope.length === 0;
  const valid = /\S+@\S+\.\S+/.test(email.trim()) && role !== null && !scopeInvalid && (!isAuditor || Boolean(expires)) && (!limited || limit !== null);
  const submit = (event: FormEvent) => { event.preventDefault(); if (valid) send.mutate(); };
  const maxDay = isAuditor ? istDay(new Date(now + AUDITOR_MAX_DAYS * 86_400_000).toISOString()) : undefined;

  return (
    <Dialog open onOpenChange={(open) => { if (!open && !send.isPending) onClose(); }} title="Invite someone"
      description={`They get an email with a link to join ${session?.workspace?.name ?? "this workspace"}. They must set up an authenticator before they can see anything.`}
      footer={<><Button variant="ghost" onClick={onClose} disabled={send.isPending}>Cancel</Button>
        <Button variant="primary" type="submit" form="org-invite-form" icon={needsCode ? lockIcon : <MailPlus className="h-4 w-4" />} disabled={!valid} loading={send.isPending}>Send invitation</Button></>}>
      <form id="org-invite-form" onSubmit={submit} className="space-y-4">
        <Field label="Email" error={errors.fields.email}>
          {(p) => <Input {...p} type="email" value={email} onChange={(e) => setEmail(e.target.value)} placeholder="colleague@company.in" autoFocus autoComplete="off" />}
        </Field>
        <Field label="Role" error={errors.fields.role_key}
          hint={role?.description ?? (role?.grants_approval ? "Can approve entries — inviting them turns on dual control." : undefined)}>
          {(p) => (
            <Select {...p} value={effectiveKey} onChange={(e) => setRoleKey(e.target.value)} disabled={roles.isPending}>
              {assignable.map((r) => <option key={r.key} value={r.key}>{r.name}{r.grants_approval ? " · can approve" : ""}</option>)}
            </Select>
          )}
        </Field>
        {(roles.data?.items.length ?? 0) > assignable.length && (
          <p className="text-xs text-ink-3">Roles holding permissions you do not have yourself are not offered.</p>
        )}
        {!isOwner && (
          <>
            <EntityScopePicker entities={entities.data?.items ?? []} value={scope} onChange={setScope} error={errors.fields.entity_scope} />
            {role?.grants_approval && (
              <div className="space-y-2">
                <label className="flex items-center gap-2.5 text-sm text-ink">
                  <Checkbox checked={limited} onChange={(e) => setLimited(e.target.checked)} /> Cap what they can approve
                </label>
                {limited && (
                  <Field label="Approval limit" error={errors.fields.approval_limit_minor} hint="Anything above this goes to someone with a higher limit.">
                    {(p) => <MoneyInput {...p} value={limit} onValueChange={setLimit} />}
                  </Field>
                )}
              </div>
            )}
            <Field label="Access ends" optional={!isAuditor} error={errors.fields.expires_at}
              hint={isAuditor ? `Required for auditors, at most ${AUDITOR_MAX_DAYS} days from today.` : "Leave empty for ongoing access."}>
              {(p) => <Input {...p} type="date" value={expires} min={istDay(new Date(now).toISOString())} max={maxDay} onChange={(e) => setExpires(e.target.value)} />}
            </Field>
          </>
        )}
        {isOwner && <Callout tone="warn" title="Owners have full control">They can change anything, including removing you. An owner’s access cannot be time-boxed or limited to some entities.</Callout>}
        <FormError message={errors.general} />
        {needsCode && <LockHint>This role is sensitive, so sending asks for your authenticator code</LockHint>}
      </form>
    </Dialog>
  );
}

/* ------------------------------- member drawer ------------------------------ */

type Action = "role" | "access" | "suspend" | "remove" | "reset" | "leave" | null;

function MemberSheet({ userId, onClose }: { userId: string; onClose: () => void }) {
  const { can, session } = useSession();
  const manage = can("org.members.manage");
  const entities = useEntities();
  const [action, setAction] = useState<Action>(null);
  const member = useQuery({ queryKey: orgKeys.member(userId), queryFn: () => api.get<Member>(`/org/members/${userId}`) });
  const m = member.data;
  const callerIsOwner = session?.role === OWNER_ROLE;
  const mayManage = manage && m && !m.is_me && (m.role_key !== OWNER_ROLE || callerIsOwner);

  return (
    <Sheet open onOpenChange={(open) => { if (!open) onClose(); }} title={m?.name ?? "Member"} description={m?.email}
      footer={m && (
        <div className="flex w-full flex-wrap items-center justify-between gap-2">
          {m.is_me ? (
            <Button variant="ghost" icon={<LogOut className="h-4 w-4" />} onClick={() => setAction("leave")}>Leave workspace</Button>
          ) : <span />}
          <Button onClick={onClose}>Close</Button>
        </div>
      )}>
      <DataState loading={member.isPending} error={member.error} onRetry={() => void member.refetch()} empty={false} emptyState={null}>
        {m && (
          <div className="space-y-5">
            <div className="flex items-center gap-3">
              <Avatar name={m.name} size={44} />
              <div className="min-w-0">
                <div className="flex flex-wrap items-center gap-1.5">
                  <StatusBadge status={m.status} />
                  <Badge tone={m.can_approve ? "pos" : "neutral"}>{m.role_name}</Badge>
                  {m.is_escalation_proxy && <Badge tone="info">Escalation proxy</Badge>}
                  {m.expired && <Badge tone="neg">Access ended</Badge>}
                </div>
                <p className="mt-1 text-xs text-ink-3">Joined {fmtDate(m.joined_at)}{m.invited_by_name ? ` · invited by ${m.invited_by_name}` : ""}</p>
              </div>
            </div>

            <dl className="grid grid-cols-2 gap-x-6 gap-y-4 rounded-[12px] border border-line p-4">
              <Fact label="Approval limit">{m.can_approve ? limitText(m.approval_limit_minor) : "Cannot approve"}</Fact>
              <Fact label="Entities">{scopeText(m.entity_scope, entities.data?.items)}</Fact>
              <Fact label="Access ends">{m.expires_at ? fmtDate(m.expires_at) : "No end date"}</Fact>
              <Fact label="Authenticator">{m.mfa_enrolled ? "Set up" : "Not set up yet"}</Fact>
              <Fact label="Positions" className="col-span-2">
                {m.positions.length === 0 ? "None" : m.positions.map((p) => p.title).join(", ")}
              </Fact>
            </dl>

            {mayManage && m.status !== "removed" && (
              <div className="space-y-2">
                <div className="eyebrow">Manage access</div>
                <div className="grid gap-2 sm:grid-cols-2">
                  {m.status === "active" && <Button className="justify-start" icon={lockIcon} onClick={() => setAction("role")}>Change role</Button>}
                  {m.status === "active" && m.role_key !== OWNER_ROLE && <Button className="justify-start" onClick={() => setAction("access")}>Limit, entities, end date</Button>}
                  {m.status === "active" && <Button className="justify-start" icon={<ShieldOff className="h-4 w-4" />} onClick={() => setAction("suspend")}>Suspend</Button>}
                  {m.status === "suspended" && <Reactivate member={m} />}
                  <Button className="justify-start" icon={<KeyRound className="h-4 w-4" />} onClick={() => setAction("reset")}>Reset authenticator</Button>
                  <Button className="justify-start" variant="danger" icon={<UserMinus className="h-4 w-4" />} onClick={() => setAction("remove")}>Remove from workspace</Button>
                </div>
              </div>
            )}
            {manage && m.role_key === OWNER_ROLE && !callerIsOwner && !m.is_me && (
              <p className="text-[13px] text-ink-3">Only an owner can change another owner’s access.</p>
            )}

            {action === "role" && <RoleDialog member={m} onClose={() => setAction(null)} />}
            {action === "access" && <AccessDialog member={m} onClose={() => setAction(null)} />}
            {action === "suspend" && <SuspendDialog member={m} onClose={() => setAction(null)} />}
            {action === "remove" && <RemoveDialog member={m} onClose={() => { setAction(null); onClose(); }} onCancel={() => setAction(null)} />}
            {action === "reset" && <ResetDialog member={m} onClose={() => setAction(null)} />}
            {action === "leave" && <LeaveDialog onCancel={() => setAction(null)} />}
          </div>
        )}
      </DataState>
    </Sheet>
  );
}

function Reactivate({ member }: { member: Member }) {
  const sync = useOrgSync();
  const go = useMutation({
    mutationFn: () => api.post<Member>(`/org/members/${member.user_id}/reactivate`),
    onSuccess: () => { sync({ session: true }); toast.success(`${member.name} can sign in again`); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  return <Button className="justify-start" icon={<UserCheck className="h-4 w-4" />} loading={go.isPending} onClick={() => go.mutate()}>Reactivate</Button>;
}

function RoleDialog({ member, onClose }: { member: Member; onClose: () => void }) {
  const sync = useOrgSync();
  const { session } = useSession();
  const roles = useRoles();
  const all = roles.data?.items ?? [];
  const [roleKey, setRoleKey] = useState(member.role_key);
  const [expires, setExpires] = useState(istDay(member.expires_at));
  const role: Role | undefined = all.find((r) => r.key === roleKey);
  const isAuditor = roleKey === AUDITOR_ROLE;
  const blocked = role ? unassignableReason(role, session?.role) : null;

  const save = useMutation({
    mutationFn: () => api.put<Member>(`/org/members/${member.user_id}/role`, { role_key: roleKey, expires_at: isAuditor && expires ? endOfDayIST(expires) : null }),
    onSuccess: (next) => { sync({ session: true }); toast.success(`${member.name} is now ${next.role_name}`); onClose(); },
  });
  const errors = formErrors(save.error, ["role_key", "expires_at"]);
  const valid = roleKey !== member.role_key && !blocked && (!isAuditor || Boolean(expires));

  return (
    <Dialog open onOpenChange={(open) => { if (!open && !save.isPending) onClose(); }} size="sm" title={`Change ${member.name}’s role`}
      footer={<><Button variant="ghost" onClick={onClose} disabled={save.isPending}>Cancel</Button>
        <Button variant="primary" icon={lockIcon} disabled={!valid} loading={save.isPending} onClick={() => save.mutate()}>Change role</Button></>}>
      <div className="space-y-4">
        <Field label="Role" error={errors.fields.role_key ?? blocked} hint={role?.description ?? undefined}>
          {(p) => (
            <Select {...p} value={roleKey} onChange={(e) => setRoleKey(e.target.value)} disabled={roles.isPending}>
              {all.map((r) => <option key={r.key} value={r.key} disabled={!r.assignable && r.key !== member.role_key}>{r.name}{r.grants_approval ? " · can approve" : ""}</option>)}
            </Select>
          )}
        </Field>
        {isAuditor && (
          <Field label="Access ends" error={errors.fields.expires_at} hint={`Auditors are time-boxed: at most ${AUDITOR_MAX_DAYS} days.`}>
            {(p) => <Input {...p} type="date" value={expires} onChange={(e) => setExpires(e.target.value)} />}
          </Field>
        )}
        {role && role.grants_approval !== member.can_approve && (
          <Callout tone="info">{role.grants_approval ? "They will be able to approve entries. With a second approver the workspace runs in team mode." : "They will no longer approve. Anything waiting on them is re-routed."}</Callout>
        )}
        <FormError message={errors.general} />
        <LockHint />
      </div>
    </Dialog>
  );
}

function AccessDialog({ member, onClose }: { member: Member; onClose: () => void }) {
  const sync = useOrgSync();
  const entities = useEntities();
  const [limited, setLimited] = useState(member.approval_limit_minor !== null);
  const [limit, setLimit] = useState<number | null>(member.approval_limit_minor);
  const [scope, setScope] = useState<string[] | null>(member.entity_scope);
  const [expires, setExpires] = useState(istDay(member.expires_at));
  const isAuditor = member.role_key === AUDITOR_ROLE;

  const body: Record<string, unknown> = {};
  const nextLimit = limited ? limit : null;
  if (member.can_approve && nextLimit !== member.approval_limit_minor) body.approval_limit_minor = nextLimit;
  if (JSON.stringify(scope) !== JSON.stringify(member.entity_scope)) body.entity_scope = scope;
  if (expires !== istDay(member.expires_at)) body.expires_at = expires ? endOfDayIST(expires) : null;

  const save = useMutation({
    mutationFn: () => api.patch<Member>(`/org/members/${member.user_id}`, body),
    onSuccess: () => { sync(); toast.success("Access updated"); onClose(); },
  });
  const errors = formErrors(save.error, ["approval_limit_minor", "entity_scope", "expires_at"]);
  const valid = Object.keys(body).length > 0 && !(scope !== null && scope.length === 0) && (!limited || limit !== null) && (!isAuditor || Boolean(expires));

  return (
    <Dialog open onOpenChange={(open) => { if (!open && !save.isPending) onClose(); }} title={`${member.name}’s access`}
      description="You cannot give anyone a higher limit or wider entity access than you have yourself."
      footer={<><Button variant="ghost" onClick={onClose} disabled={save.isPending}>Cancel</Button>
        <Button variant="primary" disabled={!valid} loading={save.isPending} onClick={() => save.mutate()}>Save</Button></>}>
      <div className="space-y-4">
        {member.can_approve && (
          <div className="space-y-2">
            <label className="flex items-center gap-2.5 text-sm text-ink">
              <Checkbox checked={limited} onChange={(e) => setLimited(e.target.checked)} /> Cap what they can approve
            </label>
            {limited && (
              <Field label="Approval limit" error={errors.fields.approval_limit_minor}>
                {(p) => <MoneyInput {...p} value={limit} onValueChange={setLimit} />}
              </Field>
            )}
          </div>
        )}
        <EntityScopePicker entities={entities.data?.items ?? []} value={scope} onChange={setScope} error={errors.fields.entity_scope} />
        <Field label="Access ends" optional={!isAuditor} error={errors.fields.expires_at} hint={isAuditor ? `At most ${AUDITOR_MAX_DAYS} days from today.` : "Empty means no end date."}>
          {(p) => <Input {...p} type="date" value={expires} onChange={(e) => setExpires(e.target.value)} />}
        </Field>
        <FormError message={errors.general} />
      </div>
    </Dialog>
  );
}

function SuspendDialog({ member, onClose }: { member: Member; onClose: () => void }) {
  const sync = useOrgSync();
  const [reason, setReason] = useState("");
  const go = useMutation({
    mutationFn: () => api.post<Member>(`/org/members/${member.user_id}/suspend`, { reason: reason.trim() || null }),
    onSuccess: () => { sync({ session: true }); toast.success(`${member.name} is suspended`, { description: "They were signed out. Their history stays." }); onClose(); },
  });
  return (
    <ConfirmDialog open onOpenChange={(open) => { if (!open) onClose(); }} title={`Suspend ${member.name}?`}
      description="They are signed out straight away and cannot sign in to this workspace until reactivated. Approvals waiting on them are re-routed."
      confirmLabel="Suspend" busy={go.isPending} error={go.error ? errorMessage(go.error) : null} onConfirm={() => go.mutate()}>
      <Field label="Reason" optional>
        {(p) => <Textarea {...p} value={reason} onChange={(e) => setReason(e.target.value)} maxLength={500} rows={2} placeholder="Shown in the audit trail" />}
      </Field>
    </ConfirmDialog>
  );
}

function RemoveDialog({ member, onClose, onCancel }: { member: Member; onClose: () => void; onCancel: () => void }) {
  const sync = useOrgSync();
  const go = useMutation({
    mutationFn: () => api.delete(`/org/members/${member.user_id}`),
    onSuccess: () => { sync({ session: true }); toast.success(`${member.name} was removed`); onClose(); },
  });
  return (
    <ConfirmDialog open onOpenChange={(open) => { if (!open) onCancel(); }} title={`Remove ${member.name}?`}
      description="Their past work stays attributed to them. Their positions become vacant and anything waiting on them is re-routed. You can invite them again later."
      confirmLabel="Remove" busy={go.isPending} error={go.error ? errorMessage(go.error) : null} onConfirm={() => go.mutate()}>
      <p className="text-sm text-ink">{member.email}</p>
    </ConfirmDialog>
  );
}

function ResetDialog({ member, onClose }: { member: Member; onClose: () => void }) {
  const sync = useOrgSync();
  const go = useMutation({
    mutationFn: () => api.post(`/org/members/${member.user_id}/reset-mfa`),
    onSuccess: () => { sync(); toast.success("Authenticator reset", { description: `${member.name} sets up a new one at their next sign-in.` }); onClose(); },
  });
  return (
    <ConfirmDialog open onOpenChange={(open) => { if (!open) onClose(); }} tone="danger" title={`Reset ${member.name}’s authenticator?`}
      description="For someone who lost both their phone and their recovery codes. They are signed out everywhere and must set up a new authenticator at their next sign-in. Their password does not change. Confirm who is asking before you do this."
      confirmLabel="Reset authenticator" busy={go.isPending} error={go.error ? errorMessage(go.error) : null} onConfirm={() => go.mutate()}>
      <LockHint />
    </ConfirmDialog>
  );
}

function LeaveDialog({ onCancel }: { onCancel: () => void }) {
  const { session } = useSession();
  const go = useMutation({
    mutationFn: () => api.post("/org/leave"),
    onSuccess: () => { window.location.replace("/onboarding"); },
  });
  return (
    <ConfirmDialog open onOpenChange={(open) => { if (!open) onCancel(); }} title={`Leave ${session?.workspace?.name ?? "this workspace"}?`}
      description="You lose access straight away. Someone will need to invite you again to come back. The only owner cannot leave."
      confirmLabel="Leave workspace" busy={go.isPending} error={go.error ? errorMessage(go.error) : null} onConfirm={() => go.mutate()}>
      <p className="text-sm text-ink">{session?.user.email}</p>
    </ConfirmDialog>
  );
}
