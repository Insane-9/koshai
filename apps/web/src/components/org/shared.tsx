"use client";

import { Problem } from "@/components/report/problem";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { LockKeyhole } from "lucide-react";
import { useCallback, useId, type ReactNode, type SelectHTMLAttributes } from "react";
import { approvalKeys } from "@/components/approvals/types";
import { Button } from "@/components/ui/button";
import { Checkbox, Select } from "@/components/ui/input";
import { Dialog } from "@/components/ui/overlay";
import { api, type Page as Paged } from "@/lib/api";
import { cn } from "@/lib/cn";
import { inr } from "@/lib/format";
import { useSession } from "@/lib/session";
import { orgKeys, type Entity, type Member, type OrgChart, type OrgTree, type PermissionCatalogue, type Role, type Workspace } from "./types";

/* ---------------------------------- queries --------------------------------- */

export function useWorkspace() {
  return useQuery({ queryKey: orgKeys.workspace, queryFn: () => api.get<Workspace>("/org") });
}

/** Active members, for pickers (owner of a unit, holder of a seat, escalation proxy). */
export function useDirectoryMembers(enabled = true) {
  return useQuery({
    queryKey: orgKeys.directory,
    queryFn: () => api.get<Paged<Member>>("/org/members", { status: "active", limit: 500 }),
    enabled,
    staleTime: 30_000,
  });
}

export function useRoles(enabled = true) {
  return useQuery({ queryKey: orgKeys.roles, queryFn: () => api.get<Paged<Role>>("/org/roles"), enabled });
}

export function usePermissionCatalogue(enabled = true) {
  return useQuery({
    queryKey: orgKeys.permissions,
    queryFn: () => api.get<PermissionCatalogue>("/org/permissions"),
    enabled,
    staleTime: 5 * 60_000,
  });
}

export function useEntities(includeArchived = false, enabled = true) {
  return useQuery({
    queryKey: orgKeys.entities(includeArchived),
    queryFn: () => api.get<Paged<Entity>>("/org/entities", { include_archived: includeArchived }),
    enabled,
  });
}

export function useOrgTree(includeArchived = false, enabled = true) {
  return useQuery({
    queryKey: orgKeys.tree(includeArchived),
    queryFn: () => api.get<OrgTree>("/org/tree", { include_archived: includeArchived }),
    enabled,
  });
}

export function useOrgChart(enabled = true) {
  return useQuery({ queryKey: orgKeys.chart, queryFn: () => api.get<OrgChart>("/org/chart"), enabled });
}

/**
 * Call after any organisation change. Everything under `["org"]` is refetched, along with the
 * pickers the approval screens keep. Pass `session: true` when the change can alter what the
 * shell shows (workspace name, solo/team mode).
 */
export function useOrgSync() {
  const queryClient = useQueryClient();
  const { refresh } = useSession();
  return useCallback(
    (options?: { session?: boolean }) => {
      void queryClient.invalidateQueries({ queryKey: orgKeys.all });
      void queryClient.invalidateQueries({ queryKey: approvalKeys.members });
      void queryClient.invalidateQueries({ queryKey: approvalKeys.roles });
      void queryClient.invalidateQueries({ queryKey: approvalKeys.workspace });
      if (options?.session) void refresh().catch(() => undefined);
    },
    [queryClient, refresh],
  );
}

/* --------------------------------- small UI --------------------------------- */

/** Marks an action that needs a fresh authenticator code; the API client shows the prompt itself. */
export function LockHint({ children = "Asks for your authenticator code", className }: { children?: ReactNode; className?: string }) {
  return (
    <span className={cn("inline-flex items-center gap-1 text-xs text-ink-3", className)}>
      <LockKeyhole className="h-3 w-3 shrink-0" aria-hidden="true" />
      {children}
    </span>
  );
}

export const lockIcon = <LockKeyhole className="h-4 w-4" aria-hidden="true" />;

/** The server's message for a failed form, shown above the footer. */
export function FormError({ message, className }: { message: string | null | undefined; className?: string }) {
  if (!message) return null;
  return <Problem className={cn("rounded-[8px] border border-neg/20 bg-neg-soft px-3 py-2 text-[13px] text-neg", className)}>{message}</Problem>;
}

export const limitText = (minor: number | null | undefined) => (minor === null || minor === undefined ? "No limit" : inr(minor, { paise: "auto" }));

/** A dialog that only explains: used when an action is blocked and there is nothing to confirm. */
export function NoticeDialog({ title, onClose, children, action }: { title: ReactNode; onClose: () => void; children: ReactNode; action?: ReactNode }) {
  return (
    <Dialog open onOpenChange={(open) => { if (!open) onClose(); }} size="sm" title={title}
      footer={<>{action}<Button variant={action ? "ghost" : "secondary"} onClick={onClose}>Close</Button></>}>
      <div className="space-y-3 text-[13.5px] leading-relaxed text-ink-2">{children}</div>
    </Dialog>
  );
}

interface MemberSelectProps extends Omit<SelectHTMLAttributes<HTMLSelectElement>, "value" | "onChange"> {
  members: Pick<Member, "user_id" | "name" | "role_name" | "is_me">[];
  value: string | null;
  onChange: (userId: string | null) => void;
  /** Label of the empty choice; omit to force a pick. */
  noneLabel?: string;
  /** The current value when that person is no longer in `members` (suspended, removed). */
  fallback?: { user_id: string; name: string } | null;
}

export function MemberSelect({ members, value, onChange, noneLabel, fallback, ...rest }: MemberSelectProps) {
  const missing = fallback && !members.some((m) => m.user_id === fallback.user_id) ? fallback : null;
  return (
    <Select value={value ?? ""} onChange={(e) => onChange(e.target.value || null)} {...rest}>
      {noneLabel !== undefined && <option value="">{noneLabel}</option>}
      {missing && <option value={missing.user_id}>{missing.name} (no longer active)</option>}
      {members.map((m) => (
        <option key={m.user_id} value={m.user_id}>{m.name}{m.is_me ? " (you)" : ""} · {m.role_name}</option>
      ))}
    </Select>
  );
}

/**
 * Which legal entities a member may work in. `null` means every entity, including ones added
 * later; a list restricts them to exactly those.
 */
export function EntityScopePicker({
  entities, value, onChange, disabled = false, error,
}: { entities: Entity[]; value: string[] | null; onChange: (scope: string[] | null) => void; disabled?: boolean; error?: string | null }) {
  const name = useId();
  const restricted = value !== null;
  const live = entities.filter((e) => e.status === "active");
  const toggle = (id: string, on: boolean) => {
    const current = value ?? [];
    onChange(on ? [...current, id] : current.filter((x) => x !== id));
  };
  return (
    <fieldset className="space-y-2" disabled={disabled}>
      <legend className="text-[13px] font-medium text-ink-2">Legal entities</legend>
      <label className="flex items-start gap-2.5 text-sm text-ink">
        <input type="radio" name={name} className="mt-0.5 h-4 w-4 accent-[var(--accent)]" checked={!restricted} onChange={() => onChange(null)} />
        <span>All entities<span className="block text-xs text-ink-3">Including any added later.</span></span>
      </label>
      <label className="flex items-start gap-2.5 text-sm text-ink">
        <input type="radio" name={name} className="mt-0.5 h-4 w-4 accent-[var(--accent)]" checked={restricted} onChange={() => onChange(value ?? [])} disabled={live.length === 0} />
        <span>Only selected entities<span className="block text-xs text-ink-3">They see and act on nothing outside these.</span></span>
      </label>
      {restricted && (
        <div className="ml-6 space-y-1.5 rounded-[10px] border border-line bg-surface-2/60 p-3">
          {live.map((entity) => (
            <label key={entity.id} className="flex items-center gap-2.5 text-sm text-ink">
              <Checkbox checked={value.includes(entity.id)} onChange={(e) => toggle(entity.id, e.target.checked)} />
              <span className="min-w-0 truncate">{entity.name}</span>
              {entity.is_default && <span className="text-xs text-ink-3">Default</span>}
            </label>
          ))}
          {value.length === 0 && <p className="text-xs text-warn">Pick at least one entity, or choose “All entities”.</p>}
        </div>
      )}
      {error && <Problem className="text-xs text-neg">{error}</Problem>}
    </fieldset>
  );
}

/** Names for an entity scope, e.g. "All entities" or "Acme Pvt Ltd +1". */
export function scopeText(scope: string[] | null, entities: Entity[] | undefined): string {
  if (!scope || scope.length === 0) return "All entities";
  const names = scope.map((id) => entities?.find((e) => e.id === id)?.name).filter((n): n is string => Boolean(n));
  if (names.length === 0) return `${scope.length} ${scope.length === 1 ? "entity" : "entities"}`;
  return names.length === 1 ? names[0]! : `${names[0]} +${scope.length - 1}`;
}

/** A labelled figure row used in the read-only parts of drawers and cards. */
export function Fact({ label, children, className }: { label: ReactNode; children: ReactNode; className?: string }) {
  return (
    <div className={cn("min-w-0", className)}>
      <dt className="eyebrow">{label}</dt>
      <dd className="mt-0.5 min-w-0 break-words text-sm text-ink">{children}</dd>
    </div>
  );
}
