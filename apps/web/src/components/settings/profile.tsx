"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Monitor, Moon, Sun } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";
import { useTheme } from "@/components/theme";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Avatar, Badge, Card, CardBody, CardHeader, EmptyState, Skeleton } from "@/components/ui/card";
import { DescriptionList } from "@/components/ui/page";
import { api, errorMessage } from "@/lib/api";
import { cn } from "@/lib/cn";
import { fmtDate, titleCase } from "@/lib/format";
import { SYSTEM_ROLE_NAMES } from "@/lib/permission-catalogue";
import { useSession } from "@/lib/session";

interface Workspace {
  id: string;
  name: string;
  mode: string;
  status: string;
  role_key: string;
  role_name: string;
  expires_at?: string | null;
}

const THEMES = [
  { value: "light", label: "Light", hint: "Ink on warm paper", icon: Sun },
  { value: "dark", label: "Dark", hint: "Easier at night", icon: Moon },
  { value: "system", label: "Match my device", hint: "Follows your system setting", icon: Monitor },
] as const;

function Appearance() {
  const { theme, resolved, setTheme } = useTheme();
  return (
    <Card>
      <CardHeader title="Appearance" description="Saved on this device only." />
      <CardBody>
        <div role="radiogroup" aria-label="Theme" className="grid gap-2.5 sm:grid-cols-3">
          {THEMES.map((option) => {
            const selected = theme === option.value;
            return (
              <button
                key={option.value}
                type="button"
                role="radio"
                aria-checked={selected}
                onClick={() => setTheme(option.value)}
                className={cn(
                  "flex items-start gap-3 rounded-[12px] border p-3.5 text-left transition-colors",
                  selected ? "border-accent bg-accent-soft" : "border-line bg-surface hover:bg-surface-2",
                )}
              >
                <span className={cn("flex h-9 w-9 shrink-0 items-center justify-center rounded-[9px] border", selected ? "border-accent-line bg-surface text-accent" : "border-line bg-surface-2 text-ink-2")}>
                  <option.icon className="h-[18px] w-[18px]" strokeWidth={1.8} aria-hidden="true" />
                </span>
                <span className="min-w-0 flex-1">
                  <span className="block text-sm font-medium text-ink">{option.label}</span>
                  <span className="mt-0.5 block text-xs text-ink-3">
                    {option.value === "system" && selected ? `Currently ${resolved}` : option.hint}
                  </span>
                </span>
                {selected && <Check className="h-4 w-4 shrink-0 text-accent" strokeWidth={2.4} aria-hidden="true" />}
              </button>
            );
          })}
        </div>
      </CardBody>
    </Card>
  );
}

function Workspaces() {
  const { session, refresh } = useSession();
  const router = useRouter();
  const queryClient = useQueryClient();
  const [switching, setSwitching] = useState<string | null>(null);
  // Same key and shape as the workspace switcher in the top bar.
  const workspaces = useQuery({
    queryKey: ["workspaces"],
    queryFn: () => api.get<{ items: Workspace[] }>("/auth/workspaces"),
    staleTime: 60_000,
  });
  const currentId = session?.workspace?.id ?? null;
  const rows = workspaces.data?.items ?? [];

  const switchTo = async (workspace: Workspace) => {
    setSwitching(workspace.id);
    try {
      await api.post("/auth/workspaces/switch", { org_id: workspace.id });
      queryClient.clear(); // nothing from the previous workspace may linger in memory
      await refresh();
      router.replace("/home");
      router.refresh();
    } catch (error) {
      toast.error(`Could not switch to ${workspace.name}`, { description: errorMessage(error) });
      setSwitching(null);
    }
  };

  return (
    <Card>
      <CardHeader title="Workspaces" description="Every set of books you belong to, and what you can do there." />
      {workspaces.isPending ? (
        <div className="space-y-3 px-5 pb-5" aria-busy="true" aria-label="Loading workspaces"><Skeleton className="h-10 w-full" /><Skeleton className="h-10 w-full" /></div>
      ) : workspaces.error ? (
        <EmptyState className="py-10" title="Could not load your workspaces" description={errorMessage(workspaces.error)} action={<Button onClick={() => void workspaces.refetch()}>Try again</Button>} />
      ) : rows.length === 0 ? (
        <EmptyState className="py-10" title="You do not belong to a workspace yet" description="Create one from onboarding, or ask a colleague to invite you." />
      ) : (
        <ul className="divide-y divide-line/70 border-t border-line">
          {rows.map((workspace) => {
            const current = workspace.id === currentId;
            return (
              <li key={workspace.id} className="flex flex-wrap items-center gap-x-3 gap-y-2 px-5 py-3">
                <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-[9px] bg-ink text-sm font-semibold text-ink-inverse" aria-hidden="true">
                  {workspace.name.trim()[0]?.toUpperCase() ?? "?"}
                </span>
                <div className="min-w-0 flex-1 basis-40">
                  <p className="flex flex-wrap items-center gap-2 text-sm font-medium text-ink">
                    <span className="break-words">{workspace.name}</span>
                    {current && <Badge tone="accent">Current</Badge>}
                    {workspace.status !== "active" && <Badge tone="warn">{titleCase(workspace.status)}</Badge>}
                  </p>
                  <p className="mt-0.5 text-xs text-ink-3">
                    {workspace.mode === "solo" ? "Solo — one approver" : "Team — dual control"}
                    {workspace.expires_at && ` · Access ends ${fmtDate(workspace.expires_at)}`}
                  </p>
                </div>
                <Badge>{workspace.role_name}</Badge>
                {!current && (
                  <Button size="sm" loading={switching === workspace.id} disabled={switching !== null} onClick={() => void switchTo(workspace)} aria-label={`Switch to ${workspace.name}`}>
                    Switch
                  </Button>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </Card>
  );
}

/** Inline editor for your own display name (PATCH /auth/profile). */
function NameField({ name }: { name: string }) {
  const { refresh } = useSession();
  const [editing, setEditing] = useState(false);
  const [value, setValue] = useState(name);
  const [busy, setBusy] = useState(false);
  const save = async () => {
    const next = value.trim();
    if (!next || next === name) { setEditing(false); setValue(name); return; }
    setBusy(true);
    try {
      await api.patch("/auth/profile", { full_name: next });
      await refresh();
      toast.success("Name updated");
      setEditing(false);
    } catch (e) {
      toast.error(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };
  if (!editing) {
    return (
      <span className="inline-flex items-center gap-2">
        {name}
        <Button size="sm" variant="ghost" onClick={() => { setValue(name); setEditing(true); }}>Edit</Button>
      </span>
    );
  }
  return (
    <form className="flex items-center justify-end gap-2" onSubmit={(e) => { e.preventDefault(); void save(); }}>
      <Input aria-label="Your name" value={value} onChange={(e) => setValue(e.target.value)} maxLength={200} autoFocus className="h-8 w-56" />
      <Button size="sm" variant="ghost" onClick={() => { setEditing(false); setValue(name); }}>Cancel</Button>
      <Button size="sm" variant="primary" type="submit" loading={busy} disabled={!value.trim()}>Save</Button>
    </form>
  );
}

/** Who you are here, where you belong, and how the app looks on this device. */
export function ProfileTab() {
  const { session } = useSession();
  if (!session) return null;
  const role = session.role ? SYSTEM_ROLE_NAMES[session.role] ?? titleCase(session.role) : null;
  return (
    <div className="space-y-6">
      <Card>
        <div className="flex flex-wrap items-center gap-4 px-5 pt-5">
          <Avatar name={session.user.full_name} size={56} />
          <div className="min-w-0">
            <h2 className="display break-words text-[24px] leading-tight text-ink">{session.user.full_name}</h2>
            <p className="break-all text-sm text-ink-3">{session.user.email}</p>
          </div>
        </div>
        <CardBody className="pt-3">
          <DescriptionList items={[
            { label: "Name", value: <NameField key={session.user.full_name} name={session.user.full_name} /> },
            {
              label: "Email",
              value: <><span className="break-all">{session.user.email}</span><span className="mt-0.5 block text-xs text-ink-3">Your sign-in. It cannot be changed here.</span></>,
            },
            ...(session.workspace ? [{ label: "Workspace", value: session.workspace.name }] : []),
            ...(role ? [{ label: "Your role", value: role }] : []),
          ]} />
        </CardBody>
      </Card>
      <Workspaces />
      <Appearance />
    </div>
  );
}
