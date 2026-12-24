"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { AlarmClock, CheckCheck, FileSearch, Inbox as InboxIcon, LockKeyhole, Send, UserRoundCheck, UsersRound } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Avatar, Badge, Card, EmptyState, StatusBadge } from "@/components/ui/card";
import { Select } from "@/components/ui/input";
import { DataState, Money, Pagination, Table, Td, Th, THead, Tr } from "@/components/ui/table";
import { Tooltip } from "@/components/ui/tooltip";
import { api } from "@/lib/api";
import { fmtDate, relativeTime } from "@/lib/format";
import { useSession } from "@/lib/session";
import { useNow } from "@/lib/use-now";
import { useWorkspaceProfile } from "./directory";
import {
  approvalKeys, approvalsNeeded, delegationFor, likelyNeedsAuthenticator, subjectLabel,
  type ApprovalRow, type Delegation, type InboxRow, type PoliciesResponse, type RequestStatus,
} from "./types";

const LIMIT = 50;

function LockHint() {
  return (
    <Tooltip content="Approving needs a code from your authenticator app">
      <span className="inline-flex items-center text-accent" tabIndex={0}>
        <LockKeyhole className="h-3.5 w-3.5" aria-hidden="true" />
        <span className="sr-only">Needs authenticator</span>
      </span>
    </Tooltip>
  );
}

function stepHint(row: InboxRow): string | null {
  const pool = row.approver_ids.length;
  if (row.mode === "all" && pool > 1) return `All ${pool} must approve`;
  if (row.mode === "quorum") return `${approvalsNeeded(row)} of ${pool} must approve`;
  return null;
}

/** Requests waiting on the signed-in person, directly or for someone who delegated to them. */
export function Inbox({ onOpen, onShowAll }: { onOpen: (id: string) => void; onShowAll: () => void }) {
  const { session, can } = useSession();
  const now = useNow();
  const me = session?.user.id ?? "";
  const { stepUpThresholdMinor } = useWorkspaceProfile();

  const inbox = useQuery({
    queryKey: approvalKeys.inbox,
    queryFn: () => api.get<{ items: InboxRow[]; total: number }>("/approvals", { view: "inbox" }),
    refetchInterval: 60_000,
  });
  const rows = inbox.data?.items ?? [];
  const delegated = rows.some((row) => row.via_delegation);
  const delegations = useQuery({
    queryKey: approvalKeys.delegations,
    queryFn: () => api.get<{ items: Delegation[] }>("/delegations"),
    enabled: delegated,
  });
  // Only needed to explain an empty inbox: is this workspace in solo mode?
  const policies = useQuery({
    queryKey: approvalKeys.policies,
    queryFn: () => api.get<PoliciesResponse>("/approval-policies"),
    enabled: can("org.read") && inbox.isSuccess && rows.length === 0,
    staleTime: 60_000,
  });
  const solo = policies.data ? policies.data.solo_mode : session?.workspace?.mode === "solo";

  return (
    <Card>
      <DataState
        loading={inbox.isPending}
        error={inbox.error}
        onRetry={() => void inbox.refetch()}
        empty={rows.length === 0}
        emptyState={
          solo ? (
            <EmptyState
              icon={<UserRoundCheck className="h-5 w-5" />}
              title="Nothing needs your approval"
              description="This workspace is in solo mode: you are the only person who can approve, so what you submit is approved at once and marked “self-approved” in the audit trail. Add an approver and dual control turns on — every entry then needs a second person."
              action={
                <div className="flex flex-wrap justify-center gap-2">
                  {can("org.members.manage") && (
                    <Link href="/org" className="inline-flex h-9 items-center gap-2 rounded-[8px] bg-ink px-3.5 text-sm font-medium text-ink-inverse shadow-sm hover:bg-ink/90">
                      <UsersRound className="h-4 w-4" /> Add an approver
                    </Link>
                  )}
                  <Button onClick={onShowAll}>See self-approved requests</Button>
                </div>
              }
            />
          ) : (
            <EmptyState
              icon={<CheckCheck className="h-5 w-5" />}
              title="You’re all caught up"
              description="Requests that need your decision appear here — including ones you can decide for a colleague who delegated their approvals to you."
            />
          )
        }
      >
        <Table>
          <THead>
            <tr>
              <Th>Request</Th>
              <Th className="hidden md:table-cell">Submitted by</Th>
              <Th className="hidden sm:table-cell">Waiting</Th>
              <Th num>Amount</Th>
            </tr>
          </THead>
          <tbody>
            {rows.map((row) => {
              const delegation = row.via_delegation ? delegationFor(delegations.data?.items, me, row, row.approver_ids) : null;
              const overdue = row.escalate_at !== null && new Date(row.escalate_at).getTime() <= now;
              const hint = stepHint(row);
              return (
                <Tr key={row.id} interactive onClick={() => onOpen(row.id)} aria-label={`Review: ${row.title}`}>
                  <Td>
                    <div className="flex items-center gap-2">
                      <span className="min-w-0 break-words font-medium text-ink">{row.title}</span>
                      {likelyNeedsAuthenticator(row, stepUpThresholdMinor) && <LockHint />}
                    </div>
                    <div className="mt-1 flex flex-wrap items-center gap-1.5">
                      <Badge>{subjectLabel(row.subject_type)}</Badge>
                      {row.via_delegation && (
                        <Badge tone="info"><UserRoundCheck className="h-3 w-3" /> {delegation ? `Acting for ${delegation.from_name}` : "Acting under a delegation"}</Badge>
                      )}
                      {hint && <span className="text-xs text-ink-3">Step {row.step_no} · {hint}</span>}
                      {overdue && <Badge tone="warn"><AlarmClock className="h-3 w-3" /> Overdue</Badge>}
                    </div>
                    <p className="mt-1 text-xs text-ink-3 md:hidden">
                      {row.submitted_by_name}<span className="sm:hidden"> · {relativeTime(row.created_at)}</span>
                    </p>
                  </Td>
                  <Td className="hidden md:table-cell">
                    <span className="flex items-center gap-2 text-ink-2"><Avatar name={row.submitted_by_name} size={22} /> <span className="truncate">{row.submitted_by_name}</span></span>
                  </Td>
                  <Td muted className="hidden whitespace-nowrap sm:table-cell">
                    <Tooltip content={`Submitted ${fmtDate(row.created_at)}`}><span tabIndex={0}>{relativeTime(row.created_at)}</span></Tooltip>
                  </Td>
                  <Td num><Money value={row.amount_minor} dashZero /></Td>
                </Tr>
              );
            })}
          </tbody>
        </Table>
      </DataState>
    </Card>
  );
}

const STATUS_OPTIONS: { value: RequestStatus | ""; label: string }[] = [
  { value: "", label: "All statuses" },
  { value: "pending", label: "Pending" },
  { value: "approved", label: "Approved" },
  { value: "rejected", label: "Rejected" },
  { value: "cancelled", label: "Withdrawn" },
  { value: "failed", label: "Failed" },
];

/** "Submitted by me" and "All": every request with its outcome, newest first. */
export function RequestList({ view, onOpen }: { view: "submitted" | "all"; onOpen: (id: string) => void }) {
  const [status, setStatus] = useState<RequestStatus | "">("");
  const [offset, setOffset] = useState(0);

  const list = useQuery({
    queryKey: approvalKeys.list(view, status, offset),
    queryFn: () => api.get<{ items: ApprovalRow[]; total: number }>("/approvals", { view, status, limit: LIMIT, offset }),
    placeholderData: keepPreviousData,
  });
  const rows = list.data?.items ?? [];
  const total = Number(list.data?.total ?? 0);
  const mine = view === "submitted";

  return (
    <Card>
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line p-3">
        <p className="px-2 text-[13px] text-ink-3">
          {mine ? "Everything you sent for approval, and what became of it." : "Every request in this workspace, including self-approved ones."}
        </p>
        <Select value={status} onChange={(e) => { setStatus(e.target.value as RequestStatus | ""); setOffset(0); }} aria-label="Filter by status" className="w-40">
          {STATUS_OPTIONS.map((option) => <option key={option.value} value={option.value}>{option.label}</option>)}
        </Select>
      </div>
      <DataState
        loading={list.isPending}
        error={list.error}
        onRetry={() => void list.refetch()}
        empty={rows.length === 0}
        emptyState={
          status ? (
            <EmptyState icon={<FileSearch className="h-5 w-5" />} title="No requests with this status"
              action={<Button onClick={() => { setStatus(""); setOffset(0); }}>Show all statuses</Button>} />
          ) : mine ? (
            <EmptyState icon={<Send className="h-5 w-5" />} title="You have not sent anything for approval"
              description="Journal entries, bills, payroll runs and other work you prepare show up here while they wait for a second person — and keep their full trail afterwards." />
          ) : (
            <EmptyState icon={<InboxIcon className="h-5 w-5" />} title="No approval requests yet"
              description="As soon as someone posts an entry or submits a bill, the request and its trail are kept here." />
          )
        }
      >
        <Table>
          <THead>
            <tr>
              <Th>Request</Th>
              {!mine && <Th className="hidden md:table-cell">Submitted by</Th>}
              <Th className="hidden sm:table-cell">Submitted</Th>
              <Th>Status</Th>
              <Th num>Amount</Th>
            </tr>
          </THead>
          <tbody>
            {rows.map((row) => (
              <Tr key={row.id} interactive onClick={() => onOpen(row.id)} aria-label={`Open: ${row.title}`}>
                <Td>
                  <span className="break-words font-medium text-ink">{row.title}</span>
                  <div className="mt-1 flex flex-wrap items-center gap-1.5">
                    <Badge>{subjectLabel(row.subject_type)}</Badge>
                    {row.resolution === "solo_self_approved" && <Badge tone="info"><UserRoundCheck className="h-3 w-3" /> Self-approved</Badge>}
                    {row.status === "pending" && <span className="text-xs text-ink-3">At step {row.current_step}</span>}
                  </div>
                  <p className="mt-1 text-xs text-ink-3 md:hidden">
                    {!mine && row.submitted_by_name}<span className="sm:hidden">{!mine && " · "}{fmtDate(row.created_at)}</span>
                  </p>
                </Td>
                {!mine && (
                  <Td className="hidden md:table-cell">
                    <span className="flex items-center gap-2 text-ink-2"><Avatar name={row.submitted_by_name} size={22} /> <span className="truncate">{row.submitted_by_name}</span></span>
                  </Td>
                )}
                <Td muted className="hidden whitespace-nowrap sm:table-cell">{fmtDate(row.created_at)}</Td>
                <Td><StatusBadge status={row.status === "cancelled" ? "withdrawn" : row.status} /></Td>
                <Td num><Money value={row.amount_minor} dashZero /></Td>
              </Tr>
            ))}
          </tbody>
        </Table>
        <Pagination total={total} limit={LIMIT} offset={offset} onChange={setOffset} />
      </DataState>
    </Card>
  );
}
