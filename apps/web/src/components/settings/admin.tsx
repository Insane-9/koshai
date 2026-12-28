"use client";

import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";
import { PeopleCredits, WelcomeCredits } from "@/components/settings/people-credits";
import { SarvamBalance } from "@/components/shell/sarvam-credits";
import { Button } from "@/components/ui/button";
import { Badge, Card, CardBody, CardHeader, EmptyState } from "@/components/ui/card";
import { ConfirmDialog } from "@/components/ui/confirm";
import { Segmented } from "@/components/ui/overlay";
import { Switch } from "@/components/ui/switch";
import { DataState } from "@/components/ui/table";
import { api, errorMessage } from "@/lib/api";
import { fmtDateTime } from "@/lib/format";
import { useSession } from "@/lib/session";

interface Admin { has_sarvam: boolean; sarvam_on: boolean; open_reports: number; asking: number }
interface Reported {
  id: number; source: "error" | "mira" | "page" | "other" | "server"; shown: string; said: string | null; note: string | null; page: string | null; code: string | null;
  request_id: string | null; browser: string | null; reporter_name: string | null; reporter_email: string | null; workspace_name: string | null; status: "open" | "fixed"; created_at: string;
}
const KIND: Record<Reported["source"], string> = { error: "Error", mira: "Mira's reply", page: "Message", other: "Written in", server: "Server fault" };

/** For whoever runs this server. The API answers "not found" to everyone else. */
export function AdminTab() {
  const queries = useQueryClient();
  const { refresh } = useSession();
  const [asking, setAsking] = useState(false);
  const admin = useQuery({ queryKey: ["admin"], queryFn: () => api.get<Admin>("/support/admin") });
  const flip = useMutation({
    mutationFn: (sarvam_on: boolean) => api.put<Admin>("/support/admin/sarvam", { sarvam_on }),
    onSuccess: (now) => {
      queries.setQueryData(["admin"], now);
      void refresh();
      setAsking(false);
      toast.success(now.sarvam_on ? "Sarvam is on again" : "Sarvam is off for everyone");
    },
    onError: (err, on) => { if (on) toast.error(errorMessage(err)); }, // switching off shows it in the dialog
  });
  return (
    <div className="space-y-5">
      <DataState loading={admin.isPending} error={admin.error} empty={false} emptyState={null} onRetry={() => void admin.refetch()}>
        {admin.data && (
          <Card>
            <CardHeader title="Sarvam calls" description="One switch for every workspace on this server." />
            <CardBody>
              <label className="flex items-center justify-between gap-4">
                <span className="text-[14px]">
                  <span className="block font-medium text-ink">{admin.data.sarvam_on ? "On" : "Off"}</span>
                  <span className="block text-[13px] text-ink-3">
                    {!admin.data.has_sarvam ? "This server has no Sarvam key, so nothing is called either way."
                      : admin.data.sarvam_on ? "Mira's voice, answers and document reading use your credits."
                      : "Nothing is sent to Sarvam. Anyone who tries is told to contact the admin. Typed entries still work."}
                  </span>
                </span>
                <Switch aria-label="Sarvam calls" checked={admin.data.sarvam_on} busy={flip.isPending} onCheckedChange={(on) => { if (on) flip.mutate(true); else setAsking(true); }} />
              </label>
            </CardBody>
          </Card>
        )}
      </DataState>
      <SarvamBalance />
      <PeopleCredits asking={admin.data?.asking ?? 0} />
      <WelcomeCredits />
      <Reports open={admin.data?.open_reports ?? 0} />
      <ConfirmDialog open={asking} onOpenChange={(next) => { setAsking(next); flip.reset(); }} title="Switch Sarvam off for everyone?" confirmLabel="Switch off" busy={flip.isPending}
        error={flip.error ? errorMessage(flip.error) : null} onConfirm={() => flip.mutate(false)}>
        <p className="text-[13.5px] text-ink-2">Voice, spoken replies, Mira&apos;s longer answers and document reading stop at once in every workspace. You can switch them on again here.</p>
      </ConfirmDialog>
    </div>
  );
}

function Reports({ open }: { open: number }) {
  const queries = useQueryClient();
  const [status, setStatus] = useState<"open" | "fixed">("open");
  const list = useInfiniteQuery({
    queryKey: ["admin", "reports", status], initialPageParam: undefined as number | undefined,
    queryFn: ({ pageParam }) => api.get<{ items: Reported[]; has_more: boolean }>("/support/admin/reports", { status, before: pageParam }),
    getNextPageParam: (last) => (last.has_more ? last.items.at(-1)?.id : undefined),
  });
  const mark = useMutation({
    mutationFn: (r: Reported) => api.put(`/support/admin/reports/${r.id}`, { status: r.status === "open" ? "fixed" : "open" }),
    onSuccess: () => queries.invalidateQueries({ queryKey: ["admin"] }),
    onError: (err) => toast.error(errorMessage(err)),
  });
  const items = list.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <Card>
      <CardHeader title="Problem reports" description="What people sent with Report, and faults the server noticed by itself."
        action={<Segmented value={status} onChange={setStatus} options={[{ value: "open", label: `Open (${open})` }, { value: "fixed", label: "Fixed" }]} />} />
      <DataState loading={list.isPending} error={list.error} empty={items.length === 0} onRetry={() => void list.refetch()}
        emptyState={<EmptyState title={status === "open" ? "Nothing to fix" : "Nothing marked fixed yet"} description="Reports show here as soon as they are sent." />}>
        <ul className="divide-y divide-line/70 border-t border-line">
          {items.map((r) => (
            <li key={r.id} className="flex flex-wrap items-start gap-x-4 gap-y-2 px-5 py-3.5">
              <div className="min-w-0 flex-1 basis-64 space-y-1 text-[13.5px]">
                <p className="flex flex-wrap items-center gap-2 text-[12.5px] text-ink-3"><Badge tone={r.source === "server" || r.source === "error" ? "warn" : "neutral"}>{KIND[r.source]}</Badge> {r.id} · {fmtDateTime(r.created_at)}</p>
                {r.note && <p className="whitespace-pre-wrap break-words font-medium text-ink">{r.note}</p>}
                {r.source !== "other" && <p className="whitespace-pre-wrap break-words text-ink-2">{r.shown}</p>}
                {r.said && <p className="break-words text-ink-3">They said: “{r.said}”</p>}
                <p className="break-words text-[12.5px] text-ink-3">{[r.reporter_name ? `${r.reporter_name} (${r.reporter_email})` : r.source === "server" ? null : "Not signed in", r.workspace_name, r.page].filter(Boolean).join(" · ")}</p>
                {(r.code || r.request_id || r.browser) && (
                  <details className="text-[12px] text-ink-3"><summary className="cursor-pointer">Technical details</summary>
                    <p className="mt-1 break-all">{[r.code && `Code: ${r.code}`, r.request_id && `Request: ${r.request_id}`, r.browser].filter(Boolean).join(" · ")}</p></details>
                )}
              </div>
              <Button size="sm" loading={mark.isPending && mark.variables?.id === r.id} onClick={() => mark.mutate(r)}>{r.status === "open" ? "Mark fixed" : "Open again"}</Button>
            </li>
          ))}
        </ul>
        {list.hasNextPage && <div className="border-t border-line px-5 py-3"><Button size="sm" loading={list.isFetchingNextPage} onClick={() => void list.fetchNextPage()}>Show more</Button></div>}
      </DataState>
    </Card>
  );
}
