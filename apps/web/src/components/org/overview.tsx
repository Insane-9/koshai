"use client";

import { useMutation } from "@tanstack/react-query";
import { ArrowRight, Building2, Check, Network, Pencil, ShieldAlert, User, UserPlus, Users } from "lucide-react";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Avatar, Badge, Callout, Card, CardBody, CardHeader, Skeleton } from "@/components/ui/card";
import { Field, Input, MoneyInput, Select } from "@/components/ui/input";
import { Dialog } from "@/components/ui/overlay";
import { DescriptionList, StatCard } from "@/components/ui/page";
import { Dashboard } from "@/components/dashboard/dashboard";
import type { DashboardWidget } from "@/components/dashboard/grid";
import { DataState } from "@/components/ui/table";
import { Tooltip } from "@/components/ui/tooltip";
import { api } from "@/lib/api";
import { fmtDate, fyLabel, inr } from "@/lib/format";
import { useSession } from "@/lib/session";
import { FormError, LockHint, lockIcon, MemberSelect, useDirectoryMembers, useOrgSync, useWorkspace } from "./shared";
import { formErrors, INDUSTRIES, industryLabel, monthName, plural, type Member, type Workspace } from "./types";

const MODE_COPY = {
  solo: {
    title: "Solo workspace",
    sentence: "You approve your own entries, and each one is marked as self-approved.",
  },
  team: {
    title: "Team workspace",
    sentence: "Nothing posts without a second person.",
  },
} as const;

/** What actually happens when a second approver joins — each line is a rule the API enforces. */
const GRADUATION = [
  { title: "Your own entries stop self-approving", body: "From the moment they accept, anything you submit waits for them, and anything they submit waits for you." },
  { title: "Nothing already posted is touched", body: "Entries in the books stay posted and keep their self-approved mark. Only new submissions follow the new rule." },
  { title: "Only roles that can approve count", body: "An accountant or employee can join without changing anything. An approver, finance manager, admin or second owner switches the workspace to team mode." },
  { title: "It switches back by itself", body: "If you are ever the only approver again, the workspace returns to solo and the audit trail records when and why." },
];

export function Overview({ onOpenTab, onInvite }: { onOpenTab: (tab: string) => void; onInvite: () => void }) {
  const { can } = useSession();
  const workspace = useWorkspace();
  const directory = useDirectoryMembers();
  const [dialog, setDialog] = useState<"profile" | "proxy" | "threshold" | null>(null);
  const manage = can("org.manage");
  const ws = workspace.data;
  const members = directory.data?.items ?? [];
  const approvers = members.filter((m) => m.can_approve && !m.expired);

  return (
    <DataState
      loading={workspace.isPending}
      error={workspace.error}
      onRetry={() => void workspace.refetch()}
      empty={false}
      emptyState={null}
      skeleton={<OverviewSkeleton />}
    >
      {ws && (
        <div className="space-y-5">
          {ws.status !== "active" && (
            <Callout tone="neg" icon={<ShieldAlert className="h-4 w-4 text-neg" />} title="This workspace is frozen">
              {ws.frozen_reason ?? "Changes are paused pending a security review."} You can still suspend or remove members and withdraw invitations.
            </Callout>
          )}

          <Dashboard id="organisation" name="Organisation" widgets={[
            { id: "mode", title: "How approvals work here", aliases: ["approval mode", "mode", "approvers"], size: "full", minSize: "wide", render: ({ title }) => (
              <Card className="overflow-hidden">
            <div className="flex flex-wrap items-start gap-x-6 gap-y-4 p-5">
              <div className="flex min-w-0 flex-1 items-start gap-4">
                <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-full border border-accent-line bg-accent-soft text-accent">
                  {ws.mode === "team" ? <Users className="h-5 w-5" aria-hidden="true" /> : <User className="h-5 w-5" aria-hidden="true" />}
                </div>
                <div className="min-w-0">
                  <div className="eyebrow">{title}</div>
                  <h2 className="display mt-1 text-[26px] leading-tight text-ink">{MODE_COPY[ws.mode].title}</h2>
                  <p className="mt-1.5 max-w-xl text-sm leading-relaxed text-ink-2">{MODE_COPY[ws.mode].sentence}</p>
                  <p className="mt-2 text-[13px] text-ink-3">
                    {ws.controlling_members === 0
                      ? "Nobody can approve right now."
                      : `${plural(ws.controlling_members, "person", "people")} can approve.`}{" "}
                    The mode is worked out from who can approve — it is never a setting someone can flip.
                  </p>
                </div>
              </div>
              {approvers.length > 0 && (
                <div className="shrink-0">
                  <div className="eyebrow mb-2">Approvers</div>
                  <ul className="flex flex-wrap items-center gap-1.5" aria-label="People who can approve">
                    {approvers.slice(0, 6).map((m) => (
                      <li key={m.user_id}>
                        <Tooltip content={`${m.name} · ${m.role_name}`}>
                          <span className="inline-flex rounded-full" tabIndex={0} aria-label={`${m.name}, ${m.role_name}`}><Avatar name={m.name} size={30} /></span>
                        </Tooltip>
                      </li>
                    ))}
                    {approvers.length > 6 && <li className="num pl-1 text-[13px] text-ink-3">+{approvers.length - 6}</li>}
                  </ul>
                </div>
              )}
            </div>
          </Card>
            ) },
            { id: "members", title: "Members", aliases: ["people", "team size"], size: "quarter", render: ({ title }) => (
              <StatCard label={title} value={ws.counts.members} href="/org?tab=people" icon={<Users className="h-4 w-4" />}
              hint={ws.counts.suspended_members > 0 ? `${ws.counts.suspended_members} suspended` : "Active right now"} />
            ) },
            { id: "entities", title: "Legal entities", aliases: ["companies"], size: "quarter", render: ({ title }) => (
              <StatCard label={title} value={ws.counts.entities} href="/org?tab=entities" icon={<Building2 className="h-4 w-4" />}
              hint="Each keeps its own books" />
            ) },
            { id: "units", title: "Org units", aliases: ["departments", "cost centres"], size: "quarter", render: ({ title }) => (
              <StatCard label={title} value={ws.counts.nodes} href="/org?tab=structure" icon={<Network className="h-4 w-4" />}
              hint="Departments, cost centres, teams" />
            ) },
            { id: "positions", title: "Positions", aliases: ["seats", "vacancies"], size: "quarter", render: ({ title }) => (
              <StatCard label={title} value={ws.counts.positions} href="/org?tab=structure&view=reporting" icon={<User className="h-4 w-4" />}
              hint={ws.counts.vacant_positions > 0 ? `${ws.counts.vacant_positions} vacant` : ws.counts.positions > 0 ? "All filled" : "None defined yet"} />
            ) },
            { id: "workspace", title: "Workspace", aliases: ["workspace details", "profile"], size: "half", render: ({ title }) => (
              <Card>
              <CardHeader title={title} description="How this workspace is named and reported."
                action={manage ? <Button size="sm" icon={<Pencil className="h-3.5 w-3.5" />} onClick={() => setDialog("profile")}>Edit</Button> : undefined} />
              <CardBody>
                <DescriptionList items={[
                  { label: "Name", value: ws.name },
                  { label: "Industry", value: industryLabel(ws.industry) },
                  { label: "Financial year", value: `Starts in ${monthName(ws.fy_start_month)} · ${fyLabel()}` },
                  { label: "Currency", value: ws.base_currency },
                  { label: "Created", value: fmtDate(ws.created_at) },
                ]} />
              </CardBody></Card>
            ) },
            { id: "safeguards", title: "Approval safeguards", aliases: ["safeguards", "escalation"], size: "half", render: ({ title }) => (
              <Card>
              <CardHeader title={title} description="Two settings that decide who catches a stuck approval and how hard large ones are checked." />
              <CardBody className="space-y-4">
                <div className="flex items-start justify-between gap-4">
                  <div className="min-w-0">
                    <div className="text-[13px] font-medium text-ink-2">Escalation proxy</div>
                    <div className="mt-1 flex items-center gap-2 text-sm text-ink">
                      {ws.escalation_proxy ? (
                        <><Avatar name={ws.escalation_proxy.name} size={22} /><span className="truncate">{ws.escalation_proxy.name}</span></>
                      ) : (
                        <span>Not set — goes to the owners</span>
                      )}
                    </div>
                    <p className="mt-1 text-xs leading-relaxed text-ink-3">
                      Receives an approval when the seat it was routed to is empty, when the approver is suspended or removed, or when a request times out.
                    </p>
                  </div>
                  {manage && <Button size="sm" onClick={() => setDialog("proxy")}>Change</Button>}
                </div>
                <div className="h-px bg-line" />
                <div className="flex items-start justify-between gap-4">
                  <div className="min-w-0">
                    <div className="text-[13px] font-medium text-ink-2">Confirm with authenticator above</div>
                    <div className="mt-1 flex flex-wrap items-center gap-2 text-sm text-ink">
                      <span className="num">{inr(ws.step_up.threshold_minor, { paise: "auto" })}</span>
                      {ws.step_up.is_default && <Badge>Default</Badge>}
                    </div>
                    <p className="mt-1 text-xs leading-relaxed text-ink-3">
                      Approving this amount or more needs a fresh code from the approver’s authenticator app, even though they are already signed in.
                    </p>
                  </div>
                  {manage && <Button size="sm" onClick={() => setDialog("threshold")}>Change</Button>}
                </div>
                {manage && <LockHint>Changing either asks for your authenticator code</LockHint>}
              </CardBody></Card>
            ) },
            { id: "dual-control", title: "Dual control", aliases: ["maker checker", "adding an approver"], size: "full", minSize: "half", render: () => ws.mode === "solo" ? (
            <Card>
              <CardHeader title="What changes when you add an approver"
                description="Inviting someone who can approve turns on dual control. Here is exactly what that means." />
              <CardBody>
                <ol className="grid gap-x-8 gap-y-4 sm:grid-cols-2">
                  {GRADUATION.map((item, index) => (
                    <li key={item.title} className="flex gap-3">
                      <span className="num flex h-6 w-6 shrink-0 items-center justify-center rounded-full border border-line bg-surface-2 text-xs font-semibold text-ink-2" aria-hidden="true">{index + 1}</span>
                      <div className="min-w-0">
                        <div className="text-sm font-medium text-ink">{item.title}</div>
                        <p className="mt-0.5 text-[13px] leading-relaxed text-ink-3">{item.body}</p>
                      </div>
                    </li>
                  ))}
                </ol>
                <div className="mt-5 flex flex-wrap items-center gap-3 border-t border-line pt-4">
                  {can("org.members.manage") ? (
                    <Button variant="primary" icon={<UserPlus className="h-4 w-4" />} onClick={onInvite}>Invite your first teammate</Button>
                  ) : (
                    <p className="text-[13px] text-ink-3">Your role cannot invite people. Ask a workspace owner or admin.</p>
                  )}
                  <span className="text-[13px] text-ink-3">You stay in solo mode until they accept.</span>
                </div>
              </CardBody>
            </Card>
          ) : (
            <Card>
              <CardHeader title="Dual control is on"
                description="Every submission needs a different person to approve it. These are the people who can."
                action={<Button size="sm" variant="ghost" onClick={() => onOpenTab("people")}>All people <ArrowRight className="h-3.5 w-3.5" /></Button>} />
              <CardBody>
                <ApproverList loading={directory.isPending} failed={Boolean(directory.error)} approvers={approvers} proxyId={ws.escalation_proxy?.user_id ?? null} />
              </CardBody>
            </Card>
          ) },
          ] satisfies DashboardWidget[]} />

          {dialog === "profile" && <ProfileDialog workspace={ws} onClose={() => setDialog(null)} />}
          {dialog === "proxy" && <ProxyDialog workspace={ws} members={members} loading={directory.isPending} onClose={() => setDialog(null)} />}
          {dialog === "threshold" && <ThresholdDialog workspace={ws} onClose={() => setDialog(null)} />}
        </div>
      )}
    </DataState>
  );
}

function OverviewSkeleton() {
  return (
    <div className="space-y-5" aria-busy="true" aria-label="Loading workspace">
      <Card className="p-5"><Skeleton className="h-6 w-48" /><Skeleton className="mt-3 h-4 w-80 max-w-full" /></Card>
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        {Array.from({ length: 4 }).map((_, i) => <Card key={i} className="p-4"><Skeleton className="h-3 w-20" /><Skeleton className="mt-3 h-7 w-12" /></Card>)}
      </div>
      <div className="grid gap-5 lg:grid-cols-2">
        {Array.from({ length: 2 }).map((_, i) => <Card key={i} className="space-y-3 p-5"><Skeleton className="h-4 w-32" /><Skeleton className="h-3.5 w-full" /><Skeleton className="h-3.5 w-3/4" /></Card>)}
      </div>
    </div>
  );
}

function ApproverList({ loading, failed, approvers, proxyId }: { loading: boolean; failed: boolean; approvers: Member[]; proxyId: string | null }) {
  if (loading) return <div className="space-y-2"><Skeleton className="h-8 w-64 max-w-full" /><Skeleton className="h-8 w-56 max-w-full" /></div>;
  if (failed) return <p className="text-[13px] text-ink-3">The list of approvers could not be loaded. Open People to see everyone.</p>;
  if (approvers.length === 0) return <p className="text-[13px] text-ink-3">No active member can approve right now.</p>;
  return (
    <ul className="grid gap-x-6 gap-y-2.5 sm:grid-cols-2">
      {approvers.map((m) => (
        <li key={m.user_id} className="flex min-w-0 items-center gap-2.5">
          <Avatar name={m.name} size={28} />
          <div className="min-w-0">
            <div className="flex items-center gap-1.5 text-sm text-ink">
              <span className="truncate">{m.name}</span>
              {m.is_me && <Badge>You</Badge>}
              {m.user_id === proxyId && <Badge tone="info">Escalation proxy</Badge>}
            </div>
            <div className="truncate text-xs text-ink-3">
              {m.role_name}{m.approval_limit_minor !== null ? ` · up to ${inr(m.approval_limit_minor, { paise: "auto" })}` : ""}
            </div>
          </div>
        </li>
      ))}
    </ul>
  );
}

/* ---------------------------------- dialogs --------------------------------- */

function ProfileDialog({ workspace, onClose }: { workspace: Workspace; onClose: () => void }) {
  const sync = useOrgSync();
  const [name, setName] = useState(workspace.name);
  const [industry, setIndustry] = useState(workspace.industry ?? "");
  const changes: Record<string, string> = {};
  if (name.trim() !== workspace.name) changes.name = name.trim();
  if (industry && industry !== workspace.industry) changes.industry = industry;
  const valid = name.trim().length > 0 && name.trim().length <= 200 && Object.keys(changes).length > 0;

  const save = useMutation({
    mutationFn: () => api.patch<Workspace>("/org", changes),
    onSuccess: () => { sync({ session: true }); toast.success("Workspace updated"); onClose(); },
  });
  const errors = formErrors(save.error, ["name", "industry"]);
  const submit = (event: FormEvent) => { event.preventDefault(); if (valid) save.mutate(); };

  return (
    <Dialog open onOpenChange={(open) => { if (!open && !save.isPending) onClose(); }} size="sm" title="Edit workspace"
      description="The name appears in the sidebar, on invitations and in exports."
      footer={<><Button variant="ghost" onClick={onClose} disabled={save.isPending}>Cancel</Button><Button variant="primary" type="submit" form="org-profile-form" disabled={!valid} loading={save.isPending}>Save changes</Button></>}>
      <form id="org-profile-form" onSubmit={submit} className="space-y-4">
        <Field label="Workspace name" error={errors.fields.name}>
          {(props) => <Input {...props} value={name} onChange={(e) => setName(e.target.value)} maxLength={200} autoFocus required />}
        </Field>
        <Field label="Industry" hint="Used to suggest a chart of accounts and report layouts." error={errors.fields.industry}>
          {(props) => (
            <Select {...props} value={industry} onChange={(e) => setIndustry(e.target.value)}>
              {!workspace.industry && <option value="">Not set</option>}
              {INDUSTRIES.map((i) => <option key={i.value} value={i.value}>{i.label}</option>)}
            </Select>
          )}
        </Field>
        <FormError message={errors.general} />
      </form>
    </Dialog>
  );
}

function ProxyDialog({ workspace, members, loading, onClose }: { workspace: Workspace; members: Member[]; loading: boolean; onClose: () => void }) {
  const sync = useOrgSync();
  const current = workspace.escalation_proxy?.user_id ?? null;
  const [userId, setUserId] = useState<string | null>(current);
  const eligible = members.filter((m) => m.can_approve && !m.expired);

  const save = useMutation({
    mutationFn: () => api.patch<Workspace>("/org", { escalation_proxy_user_id: userId }),
    onSuccess: (next) => {
      sync();
      toast.success(next.escalation_proxy ? `${next.escalation_proxy.name} is now the escalation proxy` : "Escalation proxy cleared", {
        description: next.escalation_proxy ? undefined : "Stuck approvals go to the owners.",
      });
      onClose();
    },
  });
  const errors = formErrors(save.error, ["escalation_proxy_user_id"]);
  const submit = (event: FormEvent) => { event.preventDefault(); if (userId !== current) save.mutate(); };

  return (
    <Dialog open onOpenChange={(open) => { if (!open && !save.isPending) onClose(); }} title="Escalation proxy"
      description="One person who catches approvals that would otherwise have nobody to act on them."
      footer={<><Button variant="ghost" onClick={onClose} disabled={save.isPending}>Cancel</Button><Button variant="primary" type="submit" form="org-proxy-form" icon={lockIcon} disabled={userId === current || loading} loading={save.isPending}>Save proxy</Button></>}>
      <form id="org-proxy-form" onSubmit={submit} className="space-y-4">
        <Field label="Send stuck approvals to" error={errors.fields.escalation_proxy_user_id}
          hint="Only active members whose role can approve are listed.">
          {(props) => (
            <MemberSelect {...props} members={eligible} value={userId} onChange={setUserId} disabled={loading}
              noneLabel="No proxy — send to the owners" fallback={workspace.escalation_proxy} />
          )}
        </Field>
        <ul className="space-y-2 text-[13px] leading-relaxed text-ink-2">
          {[
            "A request is routed to a position that is vacant.",
            "The approver is suspended, removed, or loses the role that let them approve.",
            "A request passes its time limit without a decision.",
          ].map((line) => (
            <li key={line} className="flex gap-2"><Check className="mt-0.5 h-3.5 w-3.5 shrink-0 text-pos" aria-hidden="true" />{line}</li>
          ))}
        </ul>
        <p className="text-xs leading-relaxed text-ink-3">
          The proxy still cannot approve something they submitted themselves. If the proxy later loses the ability to approve, this setting is cleared and the owners take over.
        </p>
        <FormError message={errors.general} />
        <LockHint />
      </form>
    </Dialog>
  );
}

function ThresholdDialog({ workspace, onClose }: { workspace: Workspace; onClose: () => void }) {
  const sync = useOrgSync();
  const { step_up: stepUp } = workspace;
  const [amount, setAmount] = useState<number | null>(stepUp.threshold_minor);

  const save = useMutation({
    mutationFn: (value: number | null) => api.patch<Workspace>("/org", { settings: { step_up_threshold_minor: value } }),
    onSuccess: (next) => {
      sync();
      toast.success("Threshold updated", { description: `Approvals of ${inr(next.step_up.threshold_minor, { paise: "auto" })} or more ask for an authenticator code.` });
      onClose();
    },
  });
  const errors = formErrors(save.error, ["settings.step_up_threshold_minor", "step_up_threshold_minor"]);
  const fieldError = errors.fields["settings.step_up_threshold_minor"] ?? errors.fields.step_up_threshold_minor;
  const unchanged = amount === stepUp.threshold_minor;
  const submit = (event: FormEvent) => { event.preventDefault(); if (amount !== null && !unchanged) save.mutate(amount); };

  return (
    <Dialog open onOpenChange={(open) => { if (!open && !save.isPending) onClose(); }} title="Confirm with authenticator above"
      description="Approvals at or above this amount need a fresh authenticator code from the approver."
      footer={<><Button variant="ghost" onClick={onClose} disabled={save.isPending}>Cancel</Button><Button variant="primary" type="submit" form="org-threshold-form" icon={lockIcon} disabled={amount === null || unchanged} loading={save.isPending}>Save threshold</Button></>}>
      <form id="org-threshold-form" onSubmit={submit} className="space-y-4">
        <Field label="Amount" error={fieldError}
          hint={`Up to ${inr(stepUp.max_threshold_minor, { paise: "auto" })}. Above that, an approval always needs a fresh code, whatever is set here.`}>
          {(props) => <MoneyInput {...props} value={amount} onValueChange={setAmount} autoFocus />}
        </Field>
        <p className="text-[13px] leading-relaxed text-ink-2">
          A lower amount means more approvals ask for a code. ₹0 asks for one on every approval.
        </p>
        {!stepUp.is_default && (
          <Button variant="link" size="sm" disabled={save.isPending} onClick={() => save.mutate(null)}>
            Restore the default ({inr(stepUp.default_threshold_minor, { paise: "auto" })})
          </Button>
        )}
        <FormError message={errors.general} />
        <LockHint />
      </form>
    </Dialog>
  );
}
