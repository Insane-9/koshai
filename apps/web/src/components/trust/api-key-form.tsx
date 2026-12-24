"use client";

import { useQueryClient } from "@tanstack/react-query";
import { Check, Copy, KeyRound, TriangleAlert } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Callout } from "@/components/ui/card";
import { Checkbox, Field, Input, Select } from "@/components/ui/input";
import { Dialog } from "@/components/ui/overlay";
import { api, ApiError, errorMessage } from "@/lib/api";
import { fmtDate, todayIST } from "@/lib/format";
import { API_KEY_SCOPE_MODULES } from "@/lib/permission-catalogue";
import { useSession } from "@/lib/session";
import { maskedKey, trustKeys, type CreatedApiKey } from "./types";

const MAX_SCOPES = 40;
const EXPIRY_CHOICES = [
  { value: "30", label: "30 days" },
  { value: "90", label: "90 days" },
  { value: "365", label: "1 year" },
  { value: "custom", label: "On a date I choose" },
  { value: "never", label: "Never" },
] as const;
type Expiry = (typeof EXPIRY_CHOICES)[number]["value"];

/** A module's checkbox: ticked, empty, or a dash when only some of its scopes are chosen. */
function GroupCheckbox({ checked, indeterminate, onChange, label }: { checked: boolean; indeterminate: boolean; onChange: (checked: boolean) => void; label: string }) {
  const ref = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (ref.current) ref.current.indeterminate = indeterminate;
  }, [indeterminate]);
  return (
    <input
      ref={ref}
      type="checkbox"
      checked={checked}
      onChange={(e) => onChange(e.target.checked)}
      aria-label={label}
      className="h-4 w-4 shrink-0 rounded-[4px] border border-line-strong bg-surface accent-[var(--accent)] focus-visible:ring-2 focus-visible:ring-accent/30"
    />
  );
}

/**
 * Create a machine credential. Only scopes the signed-in person holds are offered (the API
 * enforces the same rule), and security or membership administration is never available to keys.
 */
export function ApiKeyForm({ onClose, onCreated }: { onClose: () => void; onCreated: (key: CreatedApiKey) => void }) {
  const { can } = useSession();
  const queryClient = useQueryClient();
  const [name, setName] = useState("");
  const [expiry, setExpiry] = useState<Expiry>("90");
  const [customDate, setCustomDate] = useState("");
  const [scopes, setScopes] = useState<Set<string>>(() => new Set());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const modules = useMemo(
    () => API_KEY_SCOPE_MODULES.map((m) => ({ ...m, permissions: m.permissions.filter((p) => can(p.key)) })).filter((m) => m.permissions.length > 0),
    [can],
  );
  const offered = modules.flatMap((m) => m.permissions.map((p) => p.key));
  const tomorrow = todayIST(1);
  const dateProblem = expiry === "custom" && (!customDate ? "Choose a date." : customDate < tomorrow ? "The key must expire in the future." : null);
  const problem =
    name.trim().length === 0 ? "Name the key after what will use it"
      : scopes.size === 0 ? "Choose at least one permission"
        : scopes.size > MAX_SCOPES ? `A key can hold at most ${MAX_SCOPES} permissions`
          : dateProblem || null;

  const setMany = (keys: string[], on: boolean) => setScopes((prev) => {
    const next = new Set(prev);
    for (const key of keys) { if (on) next.add(key); else next.delete(key); }
    return next;
  });

  const submit = async () => {
    setBusy(true);
    setError(null);
    try {
      const expiresAt =
        expiry === "never" ? null
          : expiry === "custom" ? `${customDate}T23:59:59+05:30`
            : new Date(Date.now() + Number(expiry) * 86_400_000).toISOString();
      // Called directly (not through a cached mutation) so the secret only ever lives in the reveal dialog's state.
      const created = await api.post<CreatedApiKey>("/auth/api-keys", { name: name.trim(), scopes: offered.filter((key) => scopes.has(key)), expires_at: expiresAt });
      void queryClient.invalidateQueries({ queryKey: trustKeys.apiKeys });
      onCreated(created);
    } catch (err) {
      setError(
        err instanceof ApiError && err.code === "step_up_required"
          ? "Creating a key needs a code from your authenticator app. No key was created."
          : `${errorMessage(err)} No key was created.`,
      );
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog
      open
      onOpenChange={(open) => { if (!open && !busy) onClose(); }}
      size="lg"
      title="Create an API key"
      description="For scripts, integrations and MCP clients. A key acts with exactly the permissions you tick — never more than your own."
      footer={
        <>
          <p className="mr-auto min-w-0 truncate text-[13px] text-ink-3" aria-live="polite">{problem ?? `${scopes.size} ${scopes.size === 1 ? "permission" : "permissions"} selected`}</p>
          <Button variant="ghost" disabled={busy} onClick={onClose}>Cancel</Button>
          <Button variant="primary" loading={busy} disabled={Boolean(problem)} icon={<KeyRound className="h-4 w-4" />} onClick={() => void submit()}>Create key</Button>
        </>
      }
    >
      <div className="space-y-5">
        <div className="grid gap-4 sm:grid-cols-[minmax(0,1fr)_13rem]">
          <Field label="Name" hint="What will use it — you will recognise it later by this.">
            {(props) => <Input {...props} value={name} onChange={(e) => setName(e.target.value)} maxLength={200} autoFocus placeholder="e.g. Tally nightly export" />}
          </Field>
          <Field label="Expires">
            {(props) => (
              <Select {...props} value={expiry} onChange={(e) => setExpiry(e.target.value as Expiry)}>
                {EXPIRY_CHOICES.map((choice) => <option key={choice.value} value={choice.value}>{choice.label}</option>)}
              </Select>
            )}
          </Field>
        </div>
        {expiry === "custom" && (
          <Field label="Expiry date" error={customDate ? dateProblem || null : null} hint="The key stops working at the end of this day.">
            {(props) => <Input {...props} type="date" value={customDate} min={tomorrow} onChange={(e) => setCustomDate(e.target.value)} className="sm:w-52" />}
          </Field>
        )}
        {expiry === "never" && (
          <Callout tone="warn" icon={<TriangleAlert className="h-4 w-4 text-warn" />} title="A key that never expires is a standing risk">
            If it leaks, it works until someone notices and revokes it. Prefer an expiry and rotate the key.
          </Callout>
        )}

        <div role="group" aria-labelledby="api-key-permissions">
          <div className="flex flex-wrap items-end justify-between gap-2">
            <div>
              <h3 id="api-key-permissions" className="text-[13px] font-medium text-ink-2">Permissions</h3>
              <p className="text-xs text-ink-3">Give the key only what its job needs. Security and member administration are never available to keys.</p>
            </div>
            <div className="flex gap-1">
              <Button size="sm" variant="ghost" onClick={() => setScopes(new Set(offered.filter((key) => key.endsWith(".read"))))}>Read-only</Button>
              <Button size="sm" variant="ghost" disabled={scopes.size === 0} onClick={() => setScopes(new Set())}>Clear</Button>
            </div>
          </div>

          {modules.length === 0 ? (
            <Callout tone="warn" className="mt-3" title="You hold no permissions that a key can carry">Ask a workspace owner to create the key instead.</Callout>
          ) : (
            <div className="mt-3 divide-y divide-line overflow-hidden rounded-[12px] border border-line">
              {modules.map((module) => {
                const keys = module.permissions.map((p) => p.key);
                const chosen = keys.filter((key) => scopes.has(key)).length;
                return (
                  <div key={module.module} role="group" aria-label={module.label}>
                    <label className="flex items-center gap-2.5 bg-surface-2/60 px-3.5 py-2">
                      <GroupCheckbox checked={chosen === keys.length} indeterminate={chosen > 0 && chosen < keys.length} onChange={(on) => setMany(keys, on)} label={`All ${module.label} permissions`} />
                      <span className="text-[13px] font-semibold text-ink">{module.label}</span>
                      <span className="num ml-auto text-xs text-ink-3">{chosen} of {keys.length}</span>
                    </label>
                    <ul className="grid gap-x-4 px-3.5 py-1.5 sm:grid-cols-2">
                      {module.permissions.map((permission) => (
                        <li key={permission.key}>
                          <label className="flex items-start gap-2.5 py-1.5">
                            <Checkbox checked={scopes.has(permission.key)} onChange={(e) => setMany([permission.key], e.target.checked)} className="mt-0.5" />
                            <span className="min-w-0">
                              <span className="block text-[13px] leading-snug text-ink">{permission.description}</span>
                              <span className="code block break-all text-[11.5px] text-ink-3">{permission.key}</span>
                            </span>
                          </label>
                        </li>
                      ))}
                    </ul>
                  </div>
                );
              })}
            </div>
          )}
        </div>

        {error && <Callout tone="neg" title="The key was not created">{error}</Callout>}
      </div>
    </Dialog>
  );
}

/**
 * Shows a freshly created key exactly once. It cannot be dismissed by accident: the only way
 * out is to confirm the key has been stored, after which it is dropped from memory.
 */
export function ApiKeyReveal({ created, onDone }: { created: CreatedApiKey; onDone: () => void }) {
  const [stored, setStored] = useState(false);
  const [copied, setCopied] = useState(false);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(created.key);
      setCopied(true);
      toast.success("Key copied", { description: "Paste it into your secret manager, then clear your clipboard." });
    } catch {
      toast.error("Could not copy automatically", { description: "Select the key and copy it by hand." });
    }
  };

  return (
    <Dialog
      open
      onOpenChange={() => undefined}
      dismissible={false}
      size="md"
      title="Store this key now"
      description={`“${created.name}” was created. This is the only time the full key is shown.`}
      footer={<Button variant="primary" disabled={!stored} icon={<Check className="h-4 w-4" />} onClick={onDone}>Done</Button>}
    >
      <div className="space-y-4">
        <Callout tone="warn" icon={<TriangleAlert className="h-4 w-4 text-warn" />} title="It cannot be shown again">
          We keep only a fingerprint of the key, so nobody — including us — can recover it later. If you lose it, revoke it and create a new one.
        </Callout>

        <div>
          <span id="new-api-key-label" className="text-[13px] font-medium text-ink-2">API key</span>
          <div className="mt-1.5 flex items-stretch gap-2">
            <code aria-labelledby="new-api-key-label" className="code min-w-0 flex-1 select-all break-all rounded-[8px] border border-line-strong bg-surface-2 px-3 py-2 text-[12.5px] leading-relaxed text-ink">
              {created.key}
            </code>
            <Button className="h-auto shrink-0" icon={copied ? <Check className="h-4 w-4 text-pos" /> : <Copy className="h-4 w-4" />} onClick={() => void copy()}>
              {copied ? "Copied" : "Copy"}
            </Button>
          </div>
          <p className="mt-1.5 text-xs leading-relaxed text-ink-3">
            Send it as <span className="code text-ink-2">Authorization: Bearer {maskedKey(created.prefix)}</span>.{" "}
            {created.expires_at ? `It expires on ${fmtDate(created.expires_at)}.` : "It does not expire."}{" "}
            It carries {created.scopes.length} {created.scopes.length === 1 ? "permission" : "permissions"}.
          </p>
        </div>

        <label className="flex items-start gap-2.5 text-[13px] text-ink-2">
          <Checkbox checked={stored} onChange={(e) => setStored(e.target.checked)} className="mt-0.5" />
          I have stored this key somewhere safe, such as a password or secret manager.
        </label>
      </div>
    </Dialog>
  );
}
