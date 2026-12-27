"use client";

import { CircleCheck, CircleX, KeyRound, MonitorSmartphone } from "lucide-react";
import { Badge } from "@/components/ui/card";
import { Table, Td, Th, THead, Tr } from "@/components/ui/table";
import { Tooltip } from "@/components/ui/tooltip";
import { cn } from "@/lib/cn";
import { fmtDateTime, relativeTime, titleCase } from "@/lib/format";
import { describeUserAgent } from "@/lib/user-agent";

export interface LoginEvent {
  event: string;
  success: boolean;
  ip: string | null;
  user_agent: string | null;
  detail: Record<string, unknown> | null;
  at: string;
  /** Present in the workspace-wide history only. */
  email?: string;
  full_name?: string;
}

const EVENT_LABELS: Record<string, { ok: string; failed?: string }> = {
  "login.success": { ok: "Signed in" },
  "login.password_failed": { ok: "Wrong password", failed: "Wrong password" },
  "signup": { ok: "Account created" },
  "mfa.enrolled": { ok: "Authenticator app set up" },
  "mfa.enroll_failed": { ok: "Authenticator setup", failed: "Wrong code during authenticator setup" },
  "mfa.failed": { ok: "Authenticator code", failed: "Wrong authenticator code at sign-in" },
  "mfa.recovery_code_used": { ok: "Signed in with a recovery code" },
  "mfa.step_up": { ok: "Confirmed a sensitive action", failed: "Wrong code for a sensitive action" },
  "mfa.recovery_codes_regenerated": { ok: "New recovery codes generated" },
  "mfa.later": { ok: "Chose to set up the authenticator later" },
  "email.verified": { ok: "Email verified" },
  "email.verify_failed": { ok: "Email code", failed: "Wrong email code" },
  "password.changed": { ok: "Password changed" },
  "password.reset_requested": { ok: "Password reset requested" },
  "password.reset": { ok: "Password reset" },
};

export function eventLabel(event: LoginEvent): string {
  const known = EVENT_LABELS[event.event];
  if (!known) return titleCase(event.event);
  return event.success ? known.ok : known.failed ?? known.ok;
}

export const isNewDevice = (event: LoginEvent) => event.event === "login.success" && event.detail?.new_device === true;
export const isFailure = (event: LoginEvent) => !event.success;

/**
 * Security events for one person or a whole workspace. Failures and first-time devices stand
 * out by icon, badge and row tint — never by colour alone.
 */
export function SignInActivity({ events, showMember = false }: { events: LoginEvent[]; showMember?: boolean }) {
  return (
    <Table>
      <THead>
        <tr>
          <Th>Event</Th>
          {showMember && <Th className="hidden md:table-cell">Member</Th>}
          <Th className="hidden sm:table-cell">Device</Th>
          <Th className="hidden lg:table-cell">IP address</Th>
          <Th className="text-right">When</Th>
        </tr>
      </THead>
      <tbody>
        {events.map((event, index) => {
          const failed = isFailure(event);
          const fresh = isNewDevice(event);
          const recovery = event.event === "mfa.recovery_code_used";
          const locked = event.detail?.locked === true;
          const device = describeUserAgent(event.user_agent);
          const who = event.full_name ?? event.email ?? null;
          return (
            <Tr key={`${event.at}-${index}`} className={cn(failed && "bg-neg-soft/40", !failed && fresh && "bg-warn-soft/40")}>
              <Td>
                <div className="flex items-start gap-2.5">
                  {failed ? <CircleX className="mt-0.5 h-4 w-4 shrink-0 text-neg" aria-hidden="true" />
                    : recovery ? <KeyRound className="mt-0.5 h-4 w-4 shrink-0 text-warn" aria-hidden="true" />
                      : fresh ? <MonitorSmartphone className="mt-0.5 h-4 w-4 shrink-0 text-warn" aria-hidden="true" />
                        : <CircleCheck className="mt-0.5 h-4 w-4 shrink-0 text-pos" aria-hidden="true" />}
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                      <span className="text-ink">{eventLabel(event)}</span>
                      {failed && <Badge tone="neg">Failed</Badge>}
                      {locked && <Badge tone="neg">Account locked</Badge>}
                      {fresh && <Badge tone="warn">New device</Badge>}
                      {recovery && <Badge tone="warn">Recovery code</Badge>}
                    </div>
                    <p className="mt-0.5 text-xs text-ink-3 sm:hidden">
                      {[showMember ? who : null, device.label, event.ip].filter(Boolean).join(" · ")}
                    </p>
                    {showMember && who && <p className="mt-0.5 hidden text-xs text-ink-3 sm:block md:hidden">{who}</p>}
                  </div>
                </div>
              </Td>
              {showMember && (
                <Td className="hidden md:table-cell">
                  <span className="block truncate text-ink-2">{event.full_name ?? "—"}</span>
                  {event.email && <span className="block truncate text-xs text-ink-3">{event.email}</span>}
                </Td>
              )}
              <Td className="hidden text-ink-2 sm:table-cell">
                <span title={event.user_agent ?? undefined}>{device.label}</span>
                {event.ip && <span className="code block text-xs text-ink-3 lg:hidden">{event.ip}</span>}
              </Td>
              <Td className="code hidden text-[12.5px] text-ink-2 lg:table-cell">{event.ip ?? "—"}</Td>
              <Td muted className="whitespace-nowrap text-right">
                <Tooltip content={fmtDateTime(event.at)}><time dateTime={event.at} tabIndex={0}>{relativeTime(event.at)}</time></Tooltip>
              </Td>
            </Tr>
          );
        })}
      </tbody>
    </Table>
  );
}
