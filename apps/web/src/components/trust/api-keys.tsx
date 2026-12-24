"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { KeyRound, Plus } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Badge, Card, EmptyState } from "@/components/ui/card";
import { ConfirmDialog } from "@/components/ui/confirm";
import { DataState, Table, Td, Th, THead, Tr } from "@/components/ui/table";
import { Tooltip } from "@/components/ui/tooltip";
import { api, ApiError, errorMessage } from "@/lib/api";
import { cn } from "@/lib/cn";
import { fmtDate, fmtDateTime, relativeTime } from "@/lib/format";
import { PERMISSION_DESCRIPTIONS } from "@/lib/permission-catalogue";
import { useSession } from "@/lib/session";
import { useNow } from "@/lib/use-now";
import { ApiKeyForm, ApiKeyReveal } from "./api-key-form";
import { keyState, maskedKey, trustKeys, type ApiKey, type CreatedApiKey, type KeyState } from "./types";

const STATE_BADGE: Record<KeyState, { tone: "pos" | "warn" | "neutral"; label: string }> = {
  active: { tone: "pos", label: "Active" },
  expiring: { tone: "warn", label: "Expires soon" },
  expired: { tone: "neutral", label: "Expired" },
  revoked: { tone: "neutral", label: "Revoked" },
};
const SCOPES_SHOWN = 3;

function ScopeChips({ scopes }: { scopes: string[] }) {
  const shown = scopes.slice(0, SCOPES_SHOWN);
  const rest = scopes.slice(SCOPES_SHOWN);
  return (
    <ul className="flex flex-wrap gap-1" aria-label={`${scopes.length} ${scopes.length === 1 ? "permission" : "permissions"}`}>
      {shown.map((scope) => (
        <li key={scope}>
          <Tooltip content={PERMISSION_DESCRIPTIONS[scope] ?? scope}>
            <span tabIndex={0} className="code inline-block rounded-[6px] border border-line bg-surface-2 px-1.5 py-0.5 text-[11.5px] text-ink-2">{scope}</span>
          </Tooltip>
        </li>
      ))}
      {rest.length > 0 && (
        <li>
          <Tooltip content={<span className="code block whitespace-pre-line text-[11.5px]">{rest.join("\n")}</span>}>
            <span tabIndex={0} className="inline-block rounded-[6px] border border-line bg-surface px-1.5 py-0.5 text-[11.5px] font-medium text-ink-2">+{rest.length} more</span>
          </Tooltip>
        </li>
      )}
    </ul>
  );
}

/** Machine credentials for this workspace: what each can do, when it was last used, and a way to end it. */
export function ApiKeysTab() {
  const { can, session } = useSession();
  const queryClient = useQueryClient();
  const now = useNow();
  const canManage = can("trust.manage") && session?.role !== "auditor";
  const [formNonce, setFormNonce] = useState<number | null>(null);
  // The full key exists only here, between creation and the user confirming it is stored.
  const [created, setCreated] = useState<CreatedApiKey | null>(null);
  const [revoking, setRevoking] = useState<ApiKey | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  const keys = useQuery({ queryKey: trustKeys.apiKeys, queryFn: () => api.get<{ items: ApiKey[] }>("/auth/api-keys") });
  const rows = keys.data?.items ?? [];

  const revoke = async () => {
    if (!revoking) return;
    setBusy(true);
    setProblem(null);
    try {
      await api.delete(`/auth/api-keys/${revoking.id}`);
      toast.success(`“${revoking.name}” was revoked`, { description: "Anything still using it is refused from now on." });
      setRevoking(null);
      await queryClient.invalidateQueries({ queryKey: trustKeys.apiKeys });
    } catch (error) {
      if (error instanceof ApiError && error.status === 404) {
        setRevoking(null);
        toast.success("That key had already been revoked");
        await queryClient.invalidateQueries({ queryKey: trustKeys.apiKeys });
      } else {
        setProblem(errorMessage(error));
      }
    } finally {
      setBusy(false);
    }
  };

  const createButton = canManage ? (
    <Button variant="primary" icon={<Plus className="h-4 w-4" />} onClick={() => setFormNonce(Date.now())}>Create key</Button>
  ) : undefined;

  return (
    <div className="space-y-4">
      <Card>
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-line px-5 py-3">
          <p className="min-w-0 max-w-2xl flex-1 basis-60 text-[13px] leading-relaxed text-ink-3">
            Keys let scripts, connectors and MCP clients act in this workspace without a person signing in. Each is limited to the permissions it was given.
          </p>
          {createButton}
        </div>
        <DataState
          loading={keys.isPending}
          error={keys.error}
          onRetry={() => void keys.refetch()}
          empty={rows.length === 0}
          emptyState={
            <EmptyState
              icon={<KeyRound className="h-5 w-5" />}
              title="No API keys"
              description="Nothing outside the app can reach this workspace. Create a key when a script or integration needs access — scoped to just what it needs."
              action={createButton}
            />
          }
        >
          <Table>
            <THead>
              <tr>
                <Th>Key</Th>
                <Th className="hidden lg:table-cell">Permissions</Th>
                <Th className="hidden md:table-cell">Last used</Th>
                <Th className="hidden sm:table-cell">Expires</Th>
                <Th>Status</Th>
                {canManage && <Th><span className="sr-only">Actions</span></Th>}
              </tr>
            </THead>
            <tbody>
              {rows.map((key) => {
                const state = keyState(key, now);
                const badge = STATE_BADGE[state];
                const live = state === "active" || state === "expiring";
                return (
                  <Tr key={key.id} className={cn(!live && "bg-surface-2/40")}>
                    <Td>
                      <p className={cn("break-words font-medium", live ? "text-ink" : "text-ink-3")}>{key.name}</p>
                      <p className="code mt-0.5 text-[12px] text-ink-2">{maskedKey(key.prefix)}</p>
                      <p className="mt-0.5 text-xs text-ink-3">Created by {key.created_by_name} on {fmtDate(key.created_at)}</p>
                      <div className="mt-1.5 lg:hidden"><ScopeChips scopes={key.scopes} /></div>
                    </Td>
                    <Td className="hidden max-w-xs align-top lg:table-cell"><ScopeChips scopes={key.scopes} /></Td>
                    <Td className="hidden whitespace-nowrap align-top md:table-cell">
                      {key.last_used_at ? (
                        <>
                          <Tooltip content={fmtDateTime(key.last_used_at)}><time dateTime={key.last_used_at} tabIndex={0} className="text-ink-2">{relativeTime(key.last_used_at)}</time></Tooltip>
                          {key.last_used_ip && <span className="code block text-xs text-ink-3">{key.last_used_ip}</span>}
                        </>
                      ) : <span className="text-ink-3">Never used</span>}
                    </Td>
                    <Td className="hidden whitespace-nowrap align-top text-ink-2 sm:table-cell">{key.expires_at ? fmtDate(key.expires_at) : <span className="text-ink-3">Never</span>}</Td>
                    <Td className="align-top">
                      <Badge tone={badge.tone} dot>{badge.label}</Badge>
                      {key.revoked_at && <p className="mt-0.5 text-xs text-ink-3">{fmtDate(key.revoked_at)}</p>}
                    </Td>
                    {canManage && (
                      <Td className="text-right align-top">
                        {!key.revoked_at && <Button size="sm" onClick={() => { setProblem(null); setRevoking(key); }} aria-label={`Revoke key ${key.name}`}>Revoke</Button>}
                      </Td>
                    )}
                  </Tr>
                );
              })}
            </tbody>
          </Table>
        </DataState>
      </Card>
      <p className="px-1 text-xs leading-relaxed text-ink-3">
        Only a fingerprint of each key is stored. Keys can never manage members, roles, sessions or other keys.
      </p>

      {formNonce !== null && canManage && (
        <ApiKeyForm key={formNonce} onClose={() => setFormNonce(null)} onCreated={(key) => { setFormNonce(null); setCreated(key); }} />
      )}
      {created && (
        <ApiKeyReveal
          created={created}
          onDone={() => {
            setCreated(null);
            toast.success("Key created", { description: "It is listed here by its prefix. Revoke it any time." });
          }}
        />
      )}

      <ConfirmDialog
        open={revoking !== null}
        onOpenChange={(open) => { if (!open) setRevoking(null); }}
        title="Revoke this API key?"
        description="It stops working immediately and cannot be restored. Anything that uses it will start failing until you give it a new key."
        confirmLabel="Revoke key"
        busy={busy}
        error={problem}
        onConfirm={() => void revoke()}
      >
        {revoking && (
          <div className="rounded-[10px] border border-line bg-surface-2/50 px-3.5 py-3">
            <p className="break-words text-sm font-medium text-ink">{revoking.name}</p>
            <p className="code mt-0.5 text-[12px] text-ink-2">{maskedKey(revoking.prefix)}</p>
            <p className="mt-1 text-xs text-ink-3">
              {revoking.last_used_at ? `Last used ${relativeTime(revoking.last_used_at)}` : "Never used"} · {revoking.scopes.length} {revoking.scopes.length === 1 ? "permission" : "permissions"}
            </p>
          </div>
        )}
      </ConfirmDialog>
    </div>
  );
}
