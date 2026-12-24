"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Pencil, Plus, Route, Trash2, UserRound, UsersRound } from "lucide-react";
import Link from "next/link";
import { useMemo, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Badge, Callout, Card, EmptyState } from "@/components/ui/card";
import { ConfirmDialog } from "@/components/ui/confirm";
import { Switch } from "@/components/ui/switch";
import { DataState, Table, Td, Th, THead, Tr } from "@/components/ui/table";
import { api, errorMessage } from "@/lib/api";
import { cn } from "@/lib/cn";
import { SYSTEM_ROLE_NAMES } from "@/lib/permission-catalogue";
import { useSession } from "@/lib/session";
import { useDirectory } from "./directory";
import { PolicyForm, policyToInput } from "./policy-form";
import { amountBandLabel, approverLabel, describePolicy, type NameLookup } from "./policy-text";
import { approvalKeys, subjectPlural, type PoliciesResponse, type Policy, type StepSpec } from "./types";

function stepShort(step: Partial<StepSpec>, names: NameLookup): string {
  const who = (step.approvers ?? []).map((a) => approverLabel(a, names)).join(", ") || "Nobody";
  const mode = step.mode === "all" ? "All of" : step.mode === "quorum" ? `Any ${Math.max(2, step.quorum ?? 2)} of` : (step.approvers ?? []).length > 1 ? "Any one of" : "";
  return `${mode} ${who}`.trim();
}

function ModeBanner({ solo, canInvite }: { solo: boolean; canInvite: boolean }) {
  if (solo) {
    return (
      <Callout tone="info" icon={<UserRound className="h-4 w-4 text-info" />} title="Solo mode">
        Only one person here can approve, so requests are approved the moment they are submitted and marked “self-approved” in the audit trail.
        Policies start routing requests as soon as a second approver joins.{" "}
        {canInvite && <Link href="/org" className="font-medium text-accent hover:underline">Add an approver</Link>}
      </Callout>
    );
  }
  return (
    <Callout tone="pos" icon={<UsersRound className="h-4 w-4 text-pos" />} title="Team mode — dual control is on">
      Every request goes to the first active policy that matches it. Anything no policy covers still needs one other person who is allowed to approve —
      never the person who submitted it.
    </Callout>
  );
}

/** Approval policies: who must sign what. Read for anyone with org access; edit with `org.policies.manage`. */
export function Policies() {
  const { can } = useSession();
  const queryClient = useQueryClient();
  const canManage = can("org.policies.manage");
  const directory = useDirectory();
  const [form, setForm] = useState<{ policy: Policy | null; nonce: number } | null>(null);
  const [removing, setRemoving] = useState<Policy | null>(null);
  const [removeBusy, setRemoveBusy] = useState(false);
  const [removeError, setRemoveError] = useState<string | null>(null);
  const [toggling, setToggling] = useState<string | null>(null);

  const policies = useQuery({
    queryKey: approvalKeys.policies,
    queryFn: () => api.get<PoliciesResponse>("/approval-policies"),
  });
  const rows = policies.data?.items ?? [];

  const names = useMemo<NameLookup>(() => {
    const roles = new Map(directory.roles.map((r) => [r.key, { name: r.name, isSystem: r.is_system }]));
    const members = new Map((directory.members ?? []).map((m) => [m.user_id, m.name]));
    return {
      roleName: (key) => roles.get(key) ?? (SYSTEM_ROLE_NAMES[key] ? { name: SYSTEM_ROLE_NAMES[key], isSystem: true } : null),
      memberName: (id) => members.get(id) ?? null,
    };
  }, [directory.roles, directory.members]);

  const toggle = async (policy: Policy, active: boolean) => {
    setToggling(policy.id);
    try {
      await api.put<Policy>(`/approval-policies/${policy.id}`, { ...policyToInput(policy), active });
      await queryClient.invalidateQueries({ queryKey: approvalKeys.policies });
      toast.success(active ? `“${policy.name}” is on` : `“${policy.name}” is off`, {
        description: active ? "It applies to requests submitted from now on." : "New requests skip it. Requests already in flight keep their route.",
      });
    } catch (error) {
      toast.error(`Could not switch “${policy.name}” ${active ? "on" : "off"}`, { description: errorMessage(error) });
    } finally {
      setToggling(null);
    }
  };

  const remove = async () => {
    if (!removing) return;
    setRemoveBusy(true);
    setRemoveError(null);
    try {
      await api.delete(`/approval-policies/${removing.id}`);
      const fresh = await queryClient.fetchQuery({ queryKey: approvalKeys.policies, queryFn: () => api.get<PoliciesResponse>("/approval-policies"), staleTime: 0 });
      const kept = fresh.items.some((p) => p.id === removing.id);
      if (kept) toast.success(`“${removing.name}” was switched off`, { description: "Past requests used it, so it is kept for their history and will never match again." });
      else toast.success(`“${removing.name}” was deleted`);
      setRemoving(null);
    } catch (error) {
      setRemoveError(errorMessage(error));
    } finally {
      setRemoveBusy(false);
    }
  };

  return (
    <div className="space-y-4">
      {policies.data && <ModeBanner solo={policies.data.solo_mode} canInvite={can("org.members.manage")} />}

      <Card>
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-line px-5 py-3">
          <p className="min-w-0 max-w-2xl text-[13px] leading-relaxed text-ink-3">
            Policies are checked lowest priority number first; the first active one that matches a request decides who approves it.
          </p>
          {canManage && (
            <Button variant="primary" icon={<Plus className="h-4 w-4" />} onClick={() => setForm({ policy: null, nonce: Date.now() })}>New policy</Button>
          )}
        </div>
        <DataState
          loading={policies.isPending}
          error={policies.error}
          onRetry={() => void policies.refetch()}
          empty={rows.length === 0}
          emptyState={
            <EmptyState
              icon={<Route className="h-5 w-5" />}
              title="No approval policies yet"
              description={
                policies.data?.solo_mode
                  ? "You do not need one while you work alone. When your team grows, a policy says who signs what — for example, journals of ₹1,00,000 or more need a finance manager and then the owner."
                  : "Without a policy, every request needs any one other approver. Add a policy to route bigger or more sensitive items through specific people, in steps."
              }
              action={canManage ? <Button variant="primary" icon={<Plus className="h-4 w-4" />} onClick={() => setForm({ policy: null, nonce: Date.now() })}>New policy</Button> : undefined}
            />
          }
        >
          <Table>
            <THead>
              <tr>
                <Th>Policy</Th>
                <Th className="hidden lg:table-cell">Applies to</Th>
                <Th className="hidden lg:table-cell">Steps</Th>
                <Th num className="hidden sm:table-cell">Priority</Th>
                <Th>Active</Th>
                {canManage && <Th><span className="sr-only">Actions</span></Th>}
              </tr>
            </THead>
            <tbody>
              {rows.map((policy) => (
                <Tr key={policy.id} className={cn(!policy.active && "bg-surface-2/40")}>
                  <Td className="max-w-md">
                    <p className={cn("break-words font-medium", policy.active ? "text-ink" : "text-ink-3")}>{policy.name}</p>
                    <p className="mt-0.5 text-[13px] leading-relaxed text-ink-2">{describePolicy(policy, names)}</p>
                    {!policy.require_sod && <Badge tone="warn" className="mt-1.5">Submitter may self-approve</Badge>}
                  </Td>
                  <Td className="hidden align-top lg:table-cell">
                    <Badge>{subjectPlural(policy.subject_type)}</Badge>
                    <p className="num mt-1 whitespace-nowrap text-[13px] text-ink-2">{amountBandLabel(policy.conditions)}</p>
                  </Td>
                  <Td className="hidden align-top lg:table-cell">
                    <ol className="space-y-0.5 text-[13px] text-ink-2">
                      {policy.steps.map((step, index) => (
                        <li key={index} className="flex gap-1.5"><span className="num text-ink-3">{index + 1}.</span><span className="min-w-0 break-words">{stepShort(step, names)}</span></li>
                      ))}
                    </ol>
                  </Td>
                  <Td num muted className="hidden sm:table-cell">{policy.priority}</Td>
                  <Td>
                    {canManage ? (
                      <Switch checked={policy.active} busy={toggling === policy.id} onCheckedChange={(next) => void toggle(policy, next)}
                        aria-label={`${policy.name}: ${policy.active ? "active" : "switched off"}`} />
                    ) : (
                      <Badge tone={policy.active ? "pos" : "neutral"} dot>{policy.active ? "Active" : "Off"}</Badge>
                    )}
                  </Td>
                  {canManage && (
                    <Td className="whitespace-nowrap text-right">
                      <Button size="icon" variant="ghost" aria-label={`Edit ${policy.name}`} onClick={() => setForm({ policy, nonce: Date.now() })}><Pencil className="h-4 w-4" /></Button>
                      <Button size="icon" variant="ghost" className="hover:text-neg" aria-label={`Remove ${policy.name}`} onClick={() => { setRemoveError(null); setRemoving(policy); }}><Trash2 className="h-4 w-4" /></Button>
                    </Td>
                  )}
                </Tr>
              ))}
            </tbody>
          </Table>
        </DataState>
      </Card>

      {form && canManage && (
        <PolicyForm
          key={`${form.policy?.id ?? "new"}:${form.nonce}`}
          policy={form.policy}
          subjectTypes={policies.data?.subject_types ?? []}
          directory={directory}
          names={names}
          onClose={() => setForm(null)}
        />
      )}

      <ConfirmDialog
        open={removing !== null}
        onOpenChange={(open) => { if (!open) setRemoving(null); }}
        title="Remove this policy?"
        description="New requests will no longer be routed by it. If past requests used it, it is switched off rather than deleted so their history stays intact. Requests already in flight keep their route."
        confirmLabel="Remove policy"
        busy={removeBusy}
        error={removeError}
        onConfirm={() => void remove()}
      >
        {removing && (
          <div className="rounded-[10px] border border-line bg-surface-2/50 px-3.5 py-3">
            <p className="break-words text-sm font-medium text-ink">{removing.name}</p>
            <p className="mt-0.5 text-[13px] leading-relaxed text-ink-2">{describePolicy(removing, names)}</p>
          </div>
        )}
      </ConfirmDialog>
    </div>
  );
}
