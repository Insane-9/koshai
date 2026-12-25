"use client";

import { useQuery } from "@tanstack/react-query";
import { ArrowRight, CircleCheck, CircleX, Fingerprint, KeyRound, LockKeyhole, MonitorSmartphone, ShieldAlert, ShieldCheck, UsersRound } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";
import { eventLabel, isFailure, isNewDevice } from "@/components/settings/sign-in-activity";
import { Button } from "@/components/ui/button";
import { Avatar, Badge, Card, CardHeader, Skeleton } from "@/components/ui/card";
import { StatCard } from "@/components/ui/page";
import { Dashboard } from "@/components/dashboard/dashboard";
import type { DashboardWidget } from "@/components/dashboard/grid";
import { api, errorMessage } from "@/lib/api";
import { fmtDate, relativeTime } from "@/lib/format";
import { useSession } from "@/lib/session";
import { useNow } from "@/lib/use-now";
import { describeUserAgent } from "@/lib/user-agent";
import { incidentKeys, incidentNumber, type Incident } from "./incidents";
import { securityEventKeys, securityEventLabel, type SecurityEvent } from "./security-events";
import { isUnavailable, isLive, keyState, maskedKey, RECENT_DAYS, trustKeys, withinDays, type ApiKey, type OrgSessionsResponse } from "./types";

/**
 * One card on the Trust overview. New panels (incidents, access log, connectors…) use this
 * wrapper so they share the header, the "see all" link and the loading / error treatment.
 */
export function OverviewPanel({
  title, description, href, linkLabel, loading = false, error, onRetry, children,
}: {
  title: string; description?: string; href?: string; linkLabel?: string;
  loading?: boolean; error?: unknown; onRetry?: () => void; children: ReactNode;
}) {
  return (
    <Card className="flex flex-col">
      <CardHeader
        title={title}
        description={description}
        action={href && linkLabel ? (
          <Link href={href} className="inline-flex items-center gap-1 text-[13px] font-medium text-accent hover:underline">
            {linkLabel} <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
          </Link>
        ) : undefined}
      />
      <div className="flex-1 px-5 pb-5">
        {loading ? (
          <div className="space-y-3" aria-busy="true" aria-label={`Loading ${title.toLowerCase()}`}><Skeleton className="h-9 w-full" /><Skeleton className="h-9 w-full" /><Skeleton className="h-9 w-2/3" /></div>
        ) : error ? (
          <div role="alert" className="rounded-[10px] border border-neg/20 bg-neg-soft px-3.5 py-3 text-[13px] text-ink-2">
            <p className="font-semibold text-ink">Could not load this</p>
            <p>{errorMessage(error)}</p>
            {onRetry && <Button size="sm" className="mt-2" onClick={onRetry}>Try again</Button>}
          </div>
        ) : children}
      </div>
    </Card>
  );
}

function Quiet({ icon, children }: { icon: ReactNode; children: ReactNode }) {
  return (
    <p className="flex items-start gap-2.5 rounded-[10px] border border-line bg-surface-2/50 px-3.5 py-3 text-[13px] leading-relaxed text-ink-2">
      <span className="mt-0.5 shrink-0">{icon}</span><span>{children}</span>
    </p>
  );
}

function keyConcerns(key: ApiKey, now: number): string[] {
  const concerns: string[] = [];
  if (keyState(key, now) === "expiring" && key.expires_at) concerns.push(`Expires ${fmtDate(key.expires_at)}`);
  if (!key.expires_at) concerns.push("Never expires");
  if (!key.last_used_at) concerns.push("Never used");
  return concerns;
}

/** Who and what can reach this workspace right now, at a glance. */
export function TrustOverview() {
  const { session } = useSession();
  const now = useNow();
  const sessions = useQuery({ queryKey: trustKeys.orgSessions, queryFn: () => api.get<OrgSessionsResponse>("/auth/org-sessions") });
  const keys = useQuery({ queryKey: trustKeys.apiKeys, queryFn: () => api.get<{ items: ApiKey[] }>("/auth/api-keys") });

  const events = useQuery({
    queryKey: securityEventKeys.list(true, 0),
    queryFn: () => api.get<{ items: SecurityEvent[]; total: number }>("/trust/events", { unresolved_only: true, limit: 50, offset: 0 }),
  });
  const incidents = useQuery({ queryKey: incidentKeys.all, queryFn: () => api.get<{ items: Incident[]; total: number }>("/trust/incidents", { limit: 100 }) });
  const openIncidents = (incidents.data?.items ?? []).filter((i) => i.status !== "closed");
  const unresolved = events.data?.items ?? [];

  const live = sessions.data?.items ?? [];
  const members = new Set(live.map((s) => s.user_id)).size;
  const history = sessions.data?.login_history ?? [];
  const recent = history.filter((event) => withinDays(event.at, RECENT_DAYS, now));
  const failures = recent.filter(isFailure);
  const newDevices = recent.filter(isNewDevice);
  const notable = recent.filter((event) => isFailure(event) || isNewDevice(event)).slice(0, 6);

  const liveKeys = (keys.data?.items ?? []).filter((key) => isLive(key, now));
  const expiring = liveKeys.filter((key) => keyState(key, now) === "expiring").length;
  const unused = liveKeys.filter((key) => !key.last_used_at).length;
  const flagged = liveKeys.map((key) => ({ key, concerns: keyConcerns(key, now) })).filter((item) => item.concerns.length > 0);

  const figure = (query: { isPending: boolean; isError: boolean }, value: number) =>
    query.isPending ? <Skeleton className="h-[26px] w-10" /> : query.isError ? "—" : value;
  const keyHint = keys.isError ? "Could not load" : keys.isPending ? "" : liveKeys.length === 0 ? "No machine access"
    : [expiring > 0 ? `${expiring} expiring soon` : null, unused > 0 ? `${unused} never used` : null].filter(Boolean).join(" · ") || "All in use, none expiring soon";

  const widgets: DashboardWidget[] = [
    { id: "signed-in", title: "Signed in now", aliases: ["signed in", "active members", "who is online"], size: "quarter", render: ({ title }) => (
      <StatCard label={title} icon={<UsersRound className="h-4 w-4" />} href="/trust?tab=sessions" value={figure(sessions, members)}
          hint={sessions.isError ? "Could not load" : sessions.isPending ? "" : `${members === 1 ? "member" : "members"} · ${live.length} ${live.length === 1 ? "session" : "sessions"}`} />
    ) },
    { id: "api-keys", title: "Active API keys", aliases: ["keys", "key count"], size: "quarter", render: ({ title }) => (
      <StatCard label={title} icon={<KeyRound className="h-4 w-4" />} href="/trust?tab=keys" value={figure(keys, liveKeys.length)} hint={keyHint} />
    ) },
    { id: "failed", title: "Failed sign-ins", aliases: ["failed logins", "failures"], size: "quarter", render: ({ title }) => (
      <StatCard label={title} icon={<ShieldAlert className="h-4 w-4" />} href="/trust?tab=sessions#history" value={figure(sessions, failures.length)}
          hint={sessions.isError ? "Could not load" : `Last ${RECENT_DAYS} days`} />
    ) },
    { id: "new-devices", title: "New-device sign-ins", aliases: ["new devices", "devices"], size: "quarter", render: ({ title }) => (
      <StatCard label={title} icon={<MonitorSmartphone className="h-4 w-4" />} href="/trust?tab=sessions#history" value={figure(sessions, newDevices.length)}
          hint={sessions.isError ? "Could not load" : `Last ${RECENT_DAYS} days`} />
    ) },
    { id: "people", title: "People signed in", aliases: ["people", "sessions"], size: "half", minSize: "third", render: ({ title }) => (
      <OverviewPanel title={title} description="Most recently active first." href="/trust?tab=sessions" linkLabel="All sessions"
          loading={sessions.isPending} error={sessions.error} onRetry={() => void sessions.refetch()}>
          {live.length === 0 ? (
            <Quiet icon={<UsersRound className="h-4 w-4 text-ink-3" />}>Nobody is signed in to this workspace right now.</Quiet>
          ) : (
            <ul className="divide-y divide-line/70">
              {live.slice(0, 5).map((row) => (
                <li key={row.id} className="flex items-center gap-3 py-2.5 first:pt-0 last:pb-0">
                  <Avatar name={row.full_name} size={30} />
                  <div className="min-w-0 flex-1">
                    <p className="truncate text-sm font-medium text-ink">{row.full_name}{row.user_id === session?.user.id && <span className="ml-1.5 text-xs font-normal text-ink-3">(you)</span>}</p>
                    <p className="truncate text-xs text-ink-3">{describeUserAgent(row.user_agent).label}{row.ip ? ` · ${row.ip}` : ""}</p>
                  </div>
                  <span className="shrink-0 text-xs text-ink-3">{relativeTime(row.last_seen_at)}</span>
                </li>
              ))}
              {live.length > 5 && <li className="pt-2.5 text-xs text-ink-3">and {live.length - 5} more</li>}
            </ul>
          )}
        </OverviewPanel>
    ) },
    { id: "machines", title: "Machine access", aliases: ["machines", "keys to review"], size: "half", minSize: "third", render: ({ title }) => (
      <OverviewPanel title={title} description="API keys that deserve a second look." href="/trust?tab=keys" linkLabel="All keys"
          loading={keys.isPending} error={keys.error} onRetry={() => void keys.refetch()}>
          {liveKeys.length === 0 ? (
            <Quiet icon={<LockKeyhole className="h-4 w-4 text-pos" />}>No active API keys. Nothing outside the app can reach this workspace.</Quiet>
          ) : flagged.length === 0 ? (
            <Quiet icon={<CircleCheck className="h-4 w-4 text-pos" />}>
              {liveKeys.length === 1 ? "The one active key has an expiry date and is in use." : `All ${liveKeys.length} active keys have an expiry date and are in use.`}
            </Quiet>
          ) : (
            <ul className="divide-y divide-line/70">
              {flagged.slice(0, 5).map(({ key, concerns }) => (
                <li key={key.id} className="py-2.5 first:pt-0 last:pb-0">
                  <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
                    <p className="min-w-0 break-words text-sm font-medium text-ink">{key.name}</p>
                    <span className="code text-[12px] text-ink-3">{maskedKey(key.prefix)}</span>
                  </div>
                  <div className="mt-1 flex flex-wrap gap-1.5">
                    {concerns.map((concern) => <Badge key={concern} tone="warn">{concern}</Badge>)}
                  </div>
                </li>
              ))}
              {flagged.length > 5 && <li className="pt-2.5 text-xs text-ink-3">and {flagged.length - 5} more</li>}
            </ul>
          )}
        </OverviewPanel>
    ) },
    { id: "notable", title: "Worth a look", aliases: ["suspicious sign-ins", "sign-in history"], size: "half", minSize: "third", render: ({ title }) => (
      <OverviewPanel title={title} description={`Failed attempts and first-time devices in the last ${RECENT_DAYS} days.`} href="/trust?tab=sessions#history" linkLabel="Sign-in history"
          loading={sessions.isPending} error={sessions.error} onRetry={() => void sessions.refetch()}>
          {notable.length === 0 ? (
            <Quiet icon={<CircleCheck className="h-4 w-4 text-pos" />}>No failed sign-ins and no new devices in the last {RECENT_DAYS} days.</Quiet>
          ) : (
            <ul className="divide-y divide-line/70">
              {notable.map((event, index) => {
                const failed = isFailure(event);
                return (
                  <li key={`${event.at}-${index}`} className="flex items-start gap-2.5 py-2.5 first:pt-0 last:pb-0">
                    {failed ? <CircleX className="mt-0.5 h-4 w-4 shrink-0 text-neg" aria-hidden="true" /> : <MonitorSmartphone className="mt-0.5 h-4 w-4 shrink-0 text-warn" aria-hidden="true" />}
                    <div className="min-w-0 flex-1">
                      <p className="text-sm text-ink">
                        {failed ? eventLabel(event) : "Signed in from a new device"}
                        <span className="text-ink-3"> · {event.full_name ?? event.email ?? "Unknown member"}</span>
                      </p>
                      <p className="truncate text-xs text-ink-3">{describeUserAgent(event.user_agent).label}{event.ip ? ` · ${event.ip}` : ""}</p>
                    </div>
                    <span className="shrink-0 text-xs text-ink-3">{relativeTime(event.at)}</span>
                  </li>
                );
              })}
            </ul>
          )}
        </OverviewPanel>
    ) },
    { id: "events", title: "Security events", aliases: ["events", "alerts"], size: "half", minSize: "third", render: ({ title }) => isUnavailable(events.error) ? null : (
      <OverviewPanel title={title} description="Flagged automatically and not yet reviewed." href="/trust?tab=events" linkLabel="All events"
          loading={events.isPending} error={events.error} onRetry={() => void events.refetch()}>
          {unresolved.length === 0 ? (
            <Quiet icon={<CircleCheck className="h-4 w-4 text-pos" />}>Every security event has been reviewed.</Quiet>
          ) : (
            <ul className="divide-y divide-line/70">
              {unresolved.slice(0, 5).map((event) => (
                <li key={event.id} className="flex items-center gap-2.5 py-2.5 first:pt-0 last:pb-0">
                  <ShieldAlert className="h-4 w-4 shrink-0 text-warn" aria-hidden="true" />
                  <span className="min-w-0 flex-1 text-sm text-ink">{securityEventLabel(event.kind)}</span>
                  <Badge tone={event.severity === "critical" || event.severity === "high" ? "neg" : "neutral"} className="capitalize">{event.severity}</Badge>
                  <span className="shrink-0 text-xs text-ink-3">{relativeTime(event.at)}</span>
                </li>
              ))}
              {Number(events.data?.total ?? 0) > 5 && <li className="pt-2.5 text-xs text-ink-3">and {Number(events.data?.total) - 5} more unresolved</li>}
            </ul>
          )}
        </OverviewPanel>
    ) },
    { id: "incidents", title: "Incidents", aliases: ["open incidents"], size: "half", minSize: "third", render: ({ title }) => isUnavailable(incidents.error) ? null : (
      <OverviewPanel title={title} description="Security problems still being handled." href="/trust?tab=incidents" linkLabel="All incidents"
          loading={incidents.isPending} error={incidents.error} onRetry={() => void incidents.refetch()}>
          {openIncidents.length === 0 ? (
            <Quiet icon={<CircleCheck className="h-4 w-4 text-pos" />}>No incidents are open.</Quiet>
          ) : (
            <ul className="divide-y divide-line/70">
              {openIncidents.slice(0, 5).map((incident) => (
                <li key={incident.id} className="flex items-center gap-2.5 py-2.5 first:pt-0 last:pb-0">
                  <span className="num shrink-0 text-xs text-ink-3">{incidentNumber(incident.number)}</span>
                  <span className="min-w-0 flex-1 truncate text-sm text-ink">{incident.title}</span>
                  <Badge tone={incident.severity === "SEV-1" ? "neg" : "warn"}>{incident.severity}</Badge>
                  <span className="shrink-0 text-xs capitalize text-ink-3">{incident.status}</span>
                </li>
              ))}
            </ul>
          )}
        </OverviewPanel>
    ) },
    { id: "enforced", title: "Always enforced", aliases: ["safeguards", "protections"], size: "half", minSize: "third", render: ({ title }) => (
      <OverviewPanel title={title} description="Safeguards that apply to everyone here and cannot be switched off.">
          <ul className="space-y-3 text-[13px] leading-relaxed text-ink-2">
            <li className="flex items-start gap-2.5">
              <ShieldCheck className="mt-0.5 h-4 w-4 shrink-0 text-pos" aria-hidden="true" />
              <span><span className="font-medium text-ink">Two-factor sign-in for every member.</span> A password alone never opens the books.</span>
            </li>
            <li className="flex items-start gap-2.5">
              <LockKeyhole className="mt-0.5 h-4 w-4 shrink-0 text-pos" aria-hidden="true" />
              <span>
                <span className="font-medium text-ink">A fresh authenticator code for sensitive actions.</span>{" "}
                Large approvals, policy changes and new API keys ask again{session?.step_up_window_minutes ? ` after ${session.step_up_window_minutes} minutes` : ""}.
              </span>
            </li>
            <li className="flex items-start gap-2.5">
              <Fingerprint className="mt-0.5 h-4 w-4 shrink-0 text-pos" aria-hidden="true" />
              <span><span className="font-medium text-ink">Scoped, fingerprint-only API keys.</span> A key holds only the permissions it was given and can never manage members, roles, sessions or other keys.</span>
            </li>
          </ul>
        </OverviewPanel>
    ) },
  ];
  return <Dashboard id="security" name="Security overview" widgets={widgets} />;
}
