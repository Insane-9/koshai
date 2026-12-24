"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { LogOut, MonitorSmartphone } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Badge, Card, EmptyState, Skeleton } from "@/components/ui/card";
import { ConfirmDialog } from "@/components/ui/confirm";
import { DataState } from "@/components/ui/table";
import { Tooltip } from "@/components/ui/tooltip";
import { api, ApiError, errorMessage } from "@/lib/api";
import { fmtDateTime, relativeTime } from "@/lib/format";
import { useSession } from "@/lib/session";
import { describeUserAgent } from "@/lib/user-agent";
import { DeviceIcon } from "./device";
import { SESSIONS_KEY } from "./security";

export interface MySession {
  id: string;
  created_at: string;
  last_seen_at: string;
  absolute_expires_at: string;
  ip: string | null;
  user_agent: string | null;
  current: boolean;
}

function SessionSummary({ session }: { session: MySession }) {
  const device = describeUserAgent(session.user_agent);
  return (
    <div className="flex items-start gap-3 rounded-[10px] border border-line bg-surface-2/50 px-3.5 py-3">
      <DeviceIcon kind={device.kind} className="bg-surface" />
      <div className="min-w-0">
        <p className="text-sm font-medium text-ink">{device.label}</p>
        <p className="mt-0.5 text-xs text-ink-3">{session.ip ? <span className="code">{session.ip}</span> : "Unknown address"} · last active {relativeTime(session.last_seen_at)}</p>
      </div>
    </div>
  );
}

/** Every place this account is signed in, with a way to end any of them. */
export function SessionsTab() {
  const { signOut } = useSession();
  const queryClient = useQueryClient();
  const [revoking, setRevoking] = useState<MySession | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [everywhere, setEverywhere] = useState(false);
  const [leaving, setLeaving] = useState(false);

  const sessions = useQuery({ queryKey: SESSIONS_KEY, queryFn: () => api.get<{ items: MySession[] }>("/auth/sessions") });
  // This device first, then most recently active.
  const rows = [...(sessions.data?.items ?? [])].sort((a, b) => Number(b.current) - Number(a.current));
  const others = rows.filter((s) => !s.current).length;

  const revoke = async () => {
    if (!revoking) return;
    setBusy(true);
    setProblem(null);
    try {
      await api.delete(`/auth/sessions/${revoking.id}`);
      toast.success("Session signed out", { description: `${describeUserAgent(revoking.user_agent).label} has to sign in again.` });
      setRevoking(null);
      await queryClient.invalidateQueries({ queryKey: SESSIONS_KEY });
    } catch (error) {
      if (error instanceof ApiError && error.status === 404) {
        // Already gone (expired or signed out elsewhere) — the outcome the user wanted.
        setRevoking(null);
        toast.success("That session had already ended");
        await queryClient.invalidateQueries({ queryKey: SESSIONS_KEY });
      } else {
        setProblem(errorMessage(error));
      }
    } finally {
      setBusy(false);
    }
  };

  const leaveEverywhere = async () => {
    setLeaving(true);
    await signOut(true); // ends every session, then loads the login page
  };

  return (
    <div className="space-y-4">
      <Card>
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-line px-5 py-3">
          <p className="min-w-0 max-w-2xl flex-1 basis-60 text-[13px] leading-relaxed text-ink-3">
            Devices signed in to your account right now. Sign out any you do not recognise, then change your password.
          </p>
          <Button icon={<LogOut className="h-4 w-4" />} onClick={() => setEverywhere(true)}>Sign out everywhere</Button>
        </div>
        <DataState
          loading={sessions.isPending}
          error={sessions.error}
          onRetry={() => void sessions.refetch()}
          empty={rows.length === 0}
          skeleton={<div className="space-y-4 p-5" aria-busy="true" aria-label="Loading sessions"><Skeleton className="h-10 w-full" /><Skeleton className="h-10 w-full" /></div>}
          emptyState={<EmptyState icon={<MonitorSmartphone className="h-5 w-5" />} title="No active sessions" description="Sessions appear here while a device is signed in." />}
        >
          <ul className="divide-y divide-line/70">
            {rows.map((session) => {
              const device = describeUserAgent(session.user_agent);
              return (
                <li key={session.id} className="flex flex-wrap items-center gap-x-3 gap-y-2 px-5 py-3.5">
                  <DeviceIcon kind={device.kind} />
                  <div className="min-w-0 flex-1 basis-52">
                    <p className="flex flex-wrap items-center gap-2 text-sm font-medium text-ink">
                      <span title={session.user_agent ?? undefined}>{device.label}</span>
                      {session.current && <Badge tone="pos" dot>This device</Badge>}
                    </p>
                    <p className="mt-0.5 text-xs leading-relaxed text-ink-3">
                      {session.ip ? <span className="code">{session.ip}</span> : "Unknown address"}
                      {" · "}
                      <Tooltip content={fmtDateTime(session.last_seen_at)}><span tabIndex={0}>{session.current ? "Active now" : `Active ${relativeTime(session.last_seen_at)}`}</span></Tooltip>
                      {" · "}Signed in <time dateTime={session.created_at}>{fmtDateTime(session.created_at)}</time>
                    </p>
                  </div>
                  {!session.current && (
                    <Button size="sm" onClick={() => { setProblem(null); setRevoking(session); }} aria-label={`Sign out ${device.label}${session.ip ? ` at ${session.ip}` : ""}`}>
                      Sign out
                    </Button>
                  )}
                </li>
              );
            })}
          </ul>
        </DataState>
      </Card>
      <p className="px-1 text-xs leading-relaxed text-ink-3">
        Sessions end on their own after a period of inactivity, and always within a fixed time of signing in. Device names are read from what the browser reports and can be imprecise.
      </p>

      <ConfirmDialog
        open={revoking !== null}
        onOpenChange={(open) => { if (!open) setRevoking(null); }}
        title="Sign out this device?"
        description="It is signed out immediately and needs your password and authenticator code to get back in."
        confirmLabel="Sign out device"
        busy={busy}
        error={problem}
        onConfirm={() => void revoke()}
      >
        {revoking && <SessionSummary session={revoking} />}
      </ConfirmDialog>

      <ConfirmDialog
        open={everywhere}
        onOpenChange={setEverywhere}
        title="Sign out everywhere?"
        description="Every session on your account ends, including this one. You will need your password and authenticator code to sign in again."
        confirmLabel="Sign out everywhere"
        busy={leaving}
        onConfirm={() => void leaveEverywhere()}
      >
        <p className="rounded-[10px] border border-line bg-surface-2/50 px-3.5 py-3 text-[13px] leading-relaxed text-ink-2">
          <strong className="font-semibold text-ink">{rows.length === 1 ? "1 session" : `${rows.length} sessions`}</strong> will end
          {others > 0 ? ` — this device and ${others} other${others === 1 ? "" : "s"}.` : " — this device."}
        </p>
      </ConfirmDialog>
    </div>
  );
}
