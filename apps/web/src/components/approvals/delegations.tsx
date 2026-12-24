"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowRight, Forward, Plus, TriangleAlert } from "lucide-react";
import { useMemo, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Avatar, Badge, Callout, Card, EmptyState } from "@/components/ui/card";
import { ConfirmDialog } from "@/components/ui/confirm";
import { Checkbox, Field, Input, MoneyInput, Select, Textarea } from "@/components/ui/input";
import { Dialog } from "@/components/ui/overlay";
import { DataState, Money, Table, Td, Th, THead, Tr } from "@/components/ui/table";
import { api, errorMessage } from "@/lib/api";
import { fmtDate, todayIST } from "@/lib/format";
import { useSession } from "@/lib/session";
import { useNow } from "@/lib/use-now";
import { useDirectory } from "./directory";
import { approvalKeys, MAX_DELEGATION_DAYS, subjectPlural, type Delegation, type PoliciesResponse } from "./types";

type DelegationState = "active" | "scheduled" | "ended" | "revoked";

function stateOf(delegation: Delegation, now: number): DelegationState {
  if (delegation.revoked_at) return "revoked";
  if (new Date(delegation.ends_at).getTime() <= now) return "ended";
  if (new Date(delegation.starts_at).getTime() > now) return "scheduled";
  return "active";
}

const STATE_BADGE: Record<DelegationState, { tone: "pos" | "info" | "neutral"; label: string }> = {
  active: { tone: "pos", label: "Active" },
  scheduled: { tone: "info", label: "Scheduled" },
  ended: { tone: "neutral", label: "Ended" },
  revoked: { tone: "neutral", label: "Revoked" },
};

/** YYYY-MM-DD `days` after an IST calendar date. */
function addDays(iso: string, days: number): string {
  const date = new Date(`${iso}T00:00:00+05:30`);
  date.setUTCDate(date.getUTCDate() + days);
  return new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata", year: "numeric", month: "2-digit", day: "2-digit" }).format(date);
}

interface Candidate { id: string; name: string; detail: string; canApprove: boolean | null }

function DelegationForm({ onClose, known }: { onClose: () => void; known: Delegation[] }) {
  const { session, can } = useSession();
  const queryClient = useQueryClient();
  const directory = useDirectory();
  const me = session?.user.id ?? "";
  const today = todayIST();
  const [to, setTo] = useState("");
  const [start, setStart] = useState(today);
  const [end, setEnd] = useState(() => addDays(today, 13));
  const [cap, setCap] = useState<number | null>(null);
  const [limitTypes, setLimitTypes] = useState(false);
  const [types, setTypes] = useState<string[]>([]);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Subject types come with the policy list; if that is not readable the delegation simply covers everything.
  const policies = useQuery({
    queryKey: approvalKeys.policies,
    queryFn: () => api.get<PoliciesResponse>("/approval-policies"),
    enabled: can("org.read"),
    staleTime: 60_000,
    retry: false,
  });
  const subjectTypes = policies.data?.subject_types ?? [];

  const candidates = useMemo<Candidate[]>(() => {
    if (directory.members) {
      return directory.members
        .filter((m) => m.user_id !== me && m.status === "active" && m.role_key !== "auditor")
        .map((m) => ({ id: m.user_id, name: m.name, detail: m.role_name, canApprove: m.can_approve ?? null }));
    }
    // Member list unavailable: offer the colleagues already seen in this workspace's delegations.
    const seen = new Map<string, Candidate>();
    for (const d of known) {
      for (const [id, name] of [[d.from_user_id, d.from_name], [d.to_user_id, d.to_name]] as const) {
        if (id !== me && !seen.has(id)) seen.set(id, { id, name, detail: "Previously in a delegation", canApprove: null });
      }
    }
    return [...seen.values()].sort((a, b) => a.name.localeCompare(b.name));
  }, [directory.members, known, me]);
  const fallback = directory.members === null && !directory.membersLoading;
  const chosen = candidates.find((c) => c.id === to) ?? null;

  const startsToday = start <= today;
  const maxEnd = addDays(startsToday ? today : start, MAX_DELEGATION_DAYS - 1);
  const dateProblem =
    !start || !end ? "Choose both dates."
      : start < today ? "The start date cannot be in the past."
        : end < start ? "The end date is before the start date."
          : end > maxEnd ? `A delegation can run for at most ${MAX_DELEGATION_DAYS} days.` : null;
  const valid = Boolean(to) && dateProblem === null && (!limitTypes || types.length > 0);

  const submit = async () => {
    setBusy(true);
    setError(null);
    try {
      await api.post<Delegation>("/delegations", {
        to_user_id: to,
        // Starting today means "from now"; a later date starts at midnight IST. The end date is inclusive.
        starts_at: startsToday ? null : `${start}T00:00:00+05:30`,
        ends_at: `${end}T23:59:59+05:30`,
        max_amount_minor: cap,
        subject_types: limitTypes ? types : null,
        reason: reason.trim() || null,
      });
      await queryClient.invalidateQueries({ queryKey: approvalKeys.delegations });
      void queryClient.invalidateQueries({ queryKey: approvalKeys.inbox });
      toast.success(`Delegated to ${chosen?.name ?? "your colleague"}`, {
        description: `${startsToday ? "From now" : `From ${fmtDate(start)}`} until the end of ${fmtDate(end)}. You can revoke it at any time.`,
      });
      onClose();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog
      open
      onOpenChange={(open) => { if (!open && !busy) onClose(); }}
      size="md"
      title="Delegate my approvals"
      description="While you are away, a colleague can decide the requests that are waiting on you. Each decision is recorded as made on your behalf."
      footer={
        <>
          <Button variant="ghost" disabled={busy} onClick={onClose}>Cancel</Button>
          <Button variant="primary" loading={busy} disabled={!valid} onClick={() => void submit()}>Delegate</Button>
        </>
      }
    >
      <div className="space-y-4">
        <Field
          label="Delegate to"
          hint={fallback && candidates.length > 0 ? "The full member list is not available right now; these are colleagues from earlier delegations." : "An active member of this workspace. External auditors cannot be delegates."}
        >
          {(props) => (
            <Select {...props} value={to} onChange={(e) => setTo(e.target.value)} disabled={directory.membersLoading || candidates.length === 0}>
              <option value="">{directory.membersLoading ? "Loading members…" : candidates.length === 0 ? "Nobody to choose from" : "Choose a colleague"}</option>
              {candidates.map((c) => <option key={c.id} value={c.id}>{c.name} · {c.detail}</option>)}
            </Select>
          )}
        </Field>
        {!directory.membersLoading && candidates.length === 0 && (
          <Callout tone="warn" icon={<TriangleAlert className="h-4 w-4 text-warn" />} title={fallback ? "The member list could not be loaded" : "There is nobody to delegate to yet"}>
            {fallback
              ? "A delegate has to be picked from the workspace’s members, and that list is unavailable right now."
              : "You are the only active member of this workspace. Invite a colleague from Organisation first."}
            {fallback && <div className="mt-2"><Button size="sm" onClick={directory.retryMembers}>Try again</Button></div>}
          </Callout>
        )}
        {chosen?.canApprove === false && (
          <Callout tone="warn" icon={<TriangleAlert className="h-4 w-4 text-warn" />} title={`${chosen.name}’s role cannot approve`}>
            The delegation can be created, but it has no effect until their role includes approving requests.
          </Callout>
        )}

        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="From">
            {(props) => <Input {...props} type="date" value={start} min={today} onChange={(e) => setStart(e.target.value)} />}
          </Field>
          <Field label="Until the end of" error={dateProblem} hint={`At most ${MAX_DELEGATION_DAYS} days.`}>
            {(props) => <Input {...props} type="date" value={end} min={start || today} max={maxEnd} onChange={(e) => setEnd(e.target.value)} />}
          </Field>
        </div>

        <Field label="Only for requests up to" optional hint="Leave empty to delegate everything within your own approval limit.">
          {(props) => <MoneyInput {...props} value={cap} onValueChange={setCap} placeholder="No cap" />}
        </Field>

        {subjectTypes.length > 0 && (
          <fieldset>
            <legend className="sr-only">What the delegation covers</legend>
            <label className="flex items-start gap-2.5 text-[13px] text-ink-2">
              <Checkbox checked={limitTypes} onChange={(e) => setLimitTypes(e.target.checked)} className="mt-0.5" />
              <span><span className="font-medium text-ink">Only for certain kinds of request.</span> Otherwise it covers everything you can approve.</span>
            </label>
            {limitTypes && (
              <div className="mt-2 grid gap-x-4 gap-y-1.5 pl-6 sm:grid-cols-2">
                {subjectTypes.map((type) => (
                  <label key={type} className="flex items-center gap-2 text-[13px] text-ink-2">
                    <Checkbox checked={types.includes(type)} onChange={(e) => setTypes((prev) => (e.target.checked ? [...prev, type] : prev.filter((t) => t !== type)))} />
                    {subjectPlural(type)}
                  </label>
                ))}
                {types.length === 0 && <p role="alert" className="text-xs text-neg sm:col-span-2">Pick at least one kind, or untick the box above.</p>}
              </div>
            )}
          </fieldset>
        )}

        <Field label="Reason" optional hint="Shown in the delegations list and kept in the audit trail.">
          {(props) => <Textarea {...props} rows={2} value={reason} onChange={(e) => setReason(e.target.value)} maxLength={500} placeholder="e.g. On leave until 6 January" />}
        </Field>

        <p className="rounded-[10px] border border-line bg-surface-2/50 px-3.5 py-2.5 text-[12.5px] leading-relaxed text-ink-2">
          One hop only — your delegate cannot pass your authority on. A delegate can never approve something that you, or they, submitted.
        </p>
        {error && <Callout tone="neg" title="The delegation was not created">{error}</Callout>}
      </div>
    </Dialog>
  );
}

function Person({ name, me }: { name: string; me: boolean }) {
  return (
    <span className="inline-flex min-w-0 items-center gap-1.5">
      <Avatar name={name} size={22} />
      <span className="truncate">{name}</span>
      {me && <span className="text-xs text-ink-3">(you)</span>}
    </span>
  );
}

/** Who has handed their approval authority to whom, for how long and within what limits. */
export function Delegations() {
  const { session, can } = useSession();
  const queryClient = useQueryClient();
  const now = useNow();
  const me = session?.user.id ?? "";
  const canDelegate = can("approvals.delegate");
  const [formNonce, setFormNonce] = useState<number | null>(null);
  const [revoking, setRevoking] = useState<Delegation | null>(null);
  const [revokeBusy, setRevokeBusy] = useState(false);
  const [revokeError, setRevokeError] = useState<string | null>(null);

  const delegations = useQuery({
    queryKey: approvalKeys.delegations,
    queryFn: () => api.get<{ items: Delegation[] }>("/delegations"),
  });
  const rows = delegations.data?.items ?? [];

  const revoke = async () => {
    if (!revoking) return;
    setRevokeBusy(true);
    setRevokeError(null);
    try {
      await api.delete(`/delegations/${revoking.id}`);
      await queryClient.invalidateQueries({ queryKey: approvalKeys.delegations });
      void queryClient.invalidateQueries({ queryKey: approvalKeys.inbox });
      void queryClient.invalidateQueries({ queryKey: ["badge", "approvals"] });
      toast.success("Delegation revoked", { description: `${revoking.to_name} can no longer approve for ${revoking.from_user_id === me ? "you" : revoking.from_name}.` });
      setRevoking(null);
    } catch (error) {
      setRevokeError(errorMessage(error));
    } finally {
      setRevokeBusy(false);
    }
  };

  const newButton = canDelegate ? (
    <Button variant="primary" icon={<Plus className="h-4 w-4" />} onClick={() => setFormNonce(Date.now())}>Delegate my approvals</Button>
  ) : undefined;

  return (
    <div className="space-y-4">
      <Card>
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-line px-5 py-3">
          <p className="min-w-0 max-w-2xl text-[13px] leading-relaxed text-ink-3">
            A delegate decides in your name for a set period. One hop only, and never for requests that you or they submitted.
          </p>
          {newButton}
        </div>
        <DataState
          loading={delegations.isPending}
          error={delegations.error}
          onRetry={() => void delegations.refetch()}
          empty={rows.length === 0}
          emptyState={
            <EmptyState
              icon={<Forward className="h-5 w-5" />}
              title="Nobody has delegated their approvals"
              description="Going on leave? Hand your approvals to a colleague for up to 180 days so nothing waits for you. Their decisions are recorded as made on your behalf."
              action={newButton}
            />
          }
        >
          <Table>
            <THead>
              <tr>
                <Th>From → to</Th>
                <Th className="hidden sm:table-cell">Window</Th>
                <Th className="hidden lg:table-cell">Limits</Th>
                <Th className="hidden xl:table-cell">Reason</Th>
                <Th>Status</Th>
                <Th><span className="sr-only">Actions</span></Th>
              </tr>
            </THead>
            <tbody>
              {rows.map((d) => {
                const state = stateOf(d, now);
                const badge = STATE_BADGE[state];
                const live = state === "active" || state === "scheduled";
                const mayRevoke = live && (d.from_user_id === me || can("org.policies.manage"));
                const limits = [
                  d.max_amount_minor !== null ? <>Up to <Money value={d.max_amount_minor} paise="auto" /></> : null,
                  d.subject_types?.length ? d.subject_types.map(subjectPlural).join(", ") : null,
                ].filter(Boolean);
                return (
                  <Tr key={d.id} className={live ? undefined : "text-ink-3"}>
                    <Td>
                      <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-ink">
                        <Person name={d.from_name} me={d.from_user_id === me} />
                        <ArrowRight className="h-3.5 w-3.5 shrink-0 text-ink-3" aria-hidden="true" /><span className="sr-only">delegates to</span>
                        <Person name={d.to_name} me={d.to_user_id === me} />
                      </div>
                      <p className="mt-1 text-xs text-ink-3 sm:hidden">{fmtDate(d.starts_at)} – {fmtDate(d.ends_at)}</p>
                    </Td>
                    <Td className="hidden whitespace-nowrap text-ink-2 sm:table-cell">{fmtDate(d.starts_at)} – {fmtDate(d.ends_at)}</Td>
                    <Td className="hidden text-[13px] text-ink-2 lg:table-cell">
                      {limits.length === 0 ? <span className="text-ink-3">Everything they can approve</span> : limits.map((item, index) => <div key={index}>{item}</div>)}
                    </Td>
                    <Td className="hidden max-w-xs text-[13px] text-ink-2 xl:table-cell"><span className="line-clamp-2 break-words">{d.reason ?? <span className="text-ink-3">—</span>}</span></Td>
                    <Td>
                      <Badge tone={badge.tone} dot>{badge.label}</Badge>
                      {d.revoked_at && <p className="mt-0.5 text-xs text-ink-3">{fmtDate(d.revoked_at)}</p>}
                    </Td>
                    <Td className="text-right">
                      {mayRevoke && <Button size="sm" onClick={() => { setRevokeError(null); setRevoking(d); }} aria-label={`Revoke delegation from ${d.from_name} to ${d.to_name}`}>Revoke</Button>}
                    </Td>
                  </Tr>
                );
              })}
            </tbody>
          </Table>
        </DataState>
      </Card>

      {formNonce !== null && canDelegate && <DelegationForm key={formNonce} known={rows} onClose={() => setFormNonce(null)} />}

      <ConfirmDialog
        open={revoking !== null}
        onOpenChange={(open) => { if (!open) setRevoking(null); }}
        title="Revoke this delegation?"
        description="It ends immediately. Decisions already made under it stand, and requests still pending go back to waiting on the original approver."
        confirmLabel="Revoke delegation"
        busy={revokeBusy}
        error={revokeError}
        onConfirm={() => void revoke()}
      >
        {revoking && (
          <div className="rounded-[10px] border border-line bg-surface-2/50 px-3.5 py-3 text-sm text-ink">
            <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
              <Person name={revoking.from_name} me={revoking.from_user_id === me} />
              <ArrowRight className="h-3.5 w-3.5 shrink-0 text-ink-3" aria-hidden="true" /><span className="sr-only">delegates to</span>
              <Person name={revoking.to_name} me={revoking.to_user_id === me} />
            </div>
            <p className="mt-1.5 text-xs text-ink-3">{fmtDate(revoking.starts_at)} – {fmtDate(revoking.ends_at)}</p>
          </div>
        )}
      </ConfirmDialog>
    </div>
  );
}
