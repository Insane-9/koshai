"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { History, MonitorSmartphone, SearchX } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { DeviceIcon } from "@/components/settings/device";
import { SESSIONS_KEY } from "@/components/settings/security";
import type { MySession } from "@/components/settings/sessions";
import { isFailure, isNewDevice, SignInActivity } from "@/components/settings/sign-in-activity";
import { Button } from "@/components/ui/button";
import { Avatar, Badge, Card, CardHeader, EmptyState } from "@/components/ui/card";
import { ConfirmDialog } from "@/components/ui/confirm";
import { Segmented } from "@/components/ui/overlay";
import { DataState, Table, Td, Th, THead, Tr } from "@/components/ui/table";
import { Tooltip } from "@/components/ui/tooltip";
import { api, ApiError, errorMessage } from "@/lib/api";
import { fmtDateTime, relativeTime } from "@/lib/format";
import { useSession } from "@/lib/session";
import { describeUserAgent } from "@/lib/user-agent";
import { trustKeys, type OrgSession, type OrgSessionsResponse } from "./types";

type HistoryFilter = "all" | "failed" | "new";

/** Every live session in the workspace, with revocation, and the workspace's sign-in history. */
export function OrgSessionsTab() {
  const { session: me, can } = useSession();
  const queryClient = useQueryClient();
  const canManage = can("trust.manage");
  const [revoking, setRevoking] = useState<OrgSession | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [filter, setFilter] = useState<HistoryFilter>("all");

  const sessions = useQuery({ queryKey: trustKeys.orgSessions, queryFn: () => api.get<OrgSessionsResponse>("/auth/org-sessions") });
  // Only used to mark which row is the session this browser is using.
  const mine = useQuery({ queryKey: SESSIONS_KEY, queryFn: () => api.get<{ items: MySession[] }>("/auth/sessions") });
  const currentId = mine.data?.items.find((s) => s.current)?.id ?? null;

  const rows = sessions.data?.items ?? [];
  const history = sessions.data?.login_history ?? [];
  const shown = history.filter((event) => (filter === "failed" ? isFailure(event) : filter === "new" ? isNewDevice(event) : true));
  const revokingSelf = revoking !== null && revoking.id === currentId;

  const revoke = async () => {
    if (!revoking) return;
    setBusy(true);
    setProblem(null);
    try {
      await api.delete(`/auth/org-sessions/${revoking.id}`);
      toast.success(`${revoking.full_name} was signed out`, { description: `${describeUserAgent(revoking.user_agent).label} has to sign in again. The action is in the audit log.` });
      setRevoking(null);
      await queryClient.invalidateQueries({ queryKey: trustKeys.orgSessions });
      void queryClient.invalidateQueries({ queryKey: SESSIONS_KEY });
    } catch (error) {
      if (error instanceof ApiError && error.status === 404) {
        setRevoking(null);
        toast.success("That session had already ended");
        await queryClient.invalidateQueries({ queryKey: trustKeys.orgSessions });
      } else {
        setProblem(errorMessage(error));
      }
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-6">
      <Card>
        <CardHeader title="Active sessions" description="Everyone signed in to this workspace right now. Revoking ends that session at once." />
        <DataState
          loading={sessions.isPending}
          error={sessions.error}
          onRetry={() => void sessions.refetch()}
          empty={rows.length === 0}
          emptyState={<EmptyState className="py-10" icon={<MonitorSmartphone className="h-5 w-5" />} title="Nobody is signed in" description="Sessions appear here while a member is signed in to this workspace." />}
        >
          <Table>
            <THead>
              <tr>
                <Th>Member</Th>
                <Th className="hidden sm:table-cell">Device</Th>
                <Th className="hidden lg:table-cell">IP address</Th>
                <Th className="hidden md:table-cell">Last active</Th>
                <Th className="hidden xl:table-cell">Signed in</Th>
                {canManage && <Th><span className="sr-only">Actions</span></Th>}
              </tr>
            </THead>
            <tbody>
              {rows.map((row) => {
                const device = describeUserAgent(row.user_agent);
                const current = row.id === currentId;
                return (
                  <Tr key={row.id}>
                    <Td>
                      <div className="flex items-center gap-2.5">
                        <Avatar name={row.full_name} size={28} />
                        <div className="min-w-0">
                          <p className="flex flex-wrap items-center gap-x-2 gap-y-0.5 font-medium text-ink">
                            <span className="break-words">{row.full_name}</span>
                            {current ? <Badge tone="pos" dot>This device</Badge> : row.user_id === me?.user.id ? <Badge>You</Badge> : null}
                          </p>
                          <p className="truncate text-xs text-ink-3">{row.email}</p>
                          <p className="mt-0.5 text-xs text-ink-3 sm:hidden">{device.label}{row.ip ? ` · ${row.ip}` : ""} · {relativeTime(row.last_seen_at)}</p>
                        </div>
                      </div>
                    </Td>
                    <Td className="hidden text-ink-2 sm:table-cell">
                      <span title={row.user_agent ?? undefined}>{device.label}</span>
                      {row.ip && <span className="code block text-xs text-ink-3 lg:hidden">{row.ip}</span>}
                      <span className="block text-xs text-ink-3 md:hidden">{relativeTime(row.last_seen_at)}</span>
                    </Td>
                    <Td className="code hidden text-[12.5px] text-ink-2 lg:table-cell">{row.ip ?? "—"}</Td>
                    <Td muted className="hidden whitespace-nowrap md:table-cell">
                      <Tooltip content={fmtDateTime(row.last_seen_at)}><time dateTime={row.last_seen_at} tabIndex={0}>{relativeTime(row.last_seen_at)}</time></Tooltip>
                    </Td>
                    <Td muted className="hidden whitespace-nowrap xl:table-cell">{fmtDateTime(row.created_at)}</Td>
                    {canManage && (
                      <Td className="text-right">
                        <Button size="sm" onClick={() => { setProblem(null); setRevoking(row); }} aria-label={`Revoke ${row.full_name}’s session on ${device.label}`}>Revoke</Button>
                      </Td>
                    )}
                  </Tr>
                );
              })}
            </tbody>
          </Table>
        </DataState>
      </Card>

      <Card id="history">
        <CardHeader
          title="Sign-in history"
          description="The latest security events for every member: sign-ins, failed attempts, password and authenticator changes."
          action={
            <Segmented<HistoryFilter> size="sm" value={filter} onChange={setFilter}
              options={[{ value: "all", label: "All" }, { value: "failed", label: "Failed" }, { value: "new", label: "New devices" }]} />
          }
          className="flex-wrap"
        />
        <DataState
          loading={sessions.isPending}
          error={sessions.error}
          onRetry={() => void sessions.refetch()}
          empty={shown.length === 0}
          emptyState={
            filter === "all"
              ? <EmptyState className="py-10" icon={<History className="h-5 w-5" />} title="No sign-in history yet" description="Events are recorded from each member’s first sign-in." />
              : <EmptyState className="py-10" icon={<SearchX className="h-5 w-5" />} title={filter === "failed" ? "No failed attempts in the recent history" : "No sign-ins from new devices in the recent history"}
                  action={<Button onClick={() => setFilter("all")}>Show all events</Button>} />
          }
        >
          <SignInActivity events={shown} showMember />
        </DataState>
      </Card>

      <ConfirmDialog
        open={revoking !== null}
        onOpenChange={(open) => { if (!open) setRevoking(null); }}
        title={revokingSelf ? "Revoke your own session?" : "Revoke this session?"}
        description={
          revokingSelf
            ? "This is the session you are using right now. You will be signed out immediately."
            : "The member is signed out of that device at once and needs their password and authenticator code to return. Their other sessions are not affected."
        }
        confirmLabel="Revoke session"
        busy={busy}
        error={problem}
        onConfirm={() => void revoke()}
      >
        {revoking && (
          <div className="flex items-start gap-3 rounded-[10px] border border-line bg-surface-2/50 px-3.5 py-3">
            <DeviceIcon kind={describeUserAgent(revoking.user_agent).kind} className="bg-surface" />
            <div className="min-w-0">
              <p className="break-words text-sm font-medium text-ink">{revoking.full_name}</p>
              <p className="truncate text-xs text-ink-3">{revoking.email}</p>
              <p className="mt-1 text-xs text-ink-3">
                {describeUserAgent(revoking.user_agent).label} · {revoking.ip ? <span className="code">{revoking.ip}</span> : "unknown address"} · last active {relativeTime(revoking.last_seen_at)}
              </p>
            </div>
          </div>
        )}
      </ConfirmDialog>
    </div>
  );
}
