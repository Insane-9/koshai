"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Copy, Link2, RotateCcw, ShieldCheck } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Badge, Callout, Skeleton } from "@/components/ui/card";
import { Field, Input, Textarea } from "@/components/ui/input";
import { Dialog, Sheet } from "@/components/ui/overlay";
import { DescriptionList } from "@/components/ui/page";
import { Money } from "@/components/ui/table";
import { api, errorMessage } from "@/lib/api";
import { cn } from "@/lib/cn";
import { fmtDate, fmtDateTime, inr, shortHash, titleCase, todayIST } from "@/lib/format";
import { useSession } from "@/lib/session";
import type { JournalEntry, Proposal } from "./types";

function HashRow({ label, hex }: { label: string; hex: string }) {
  return (
    <div className="flex items-center justify-between gap-3 py-1.5">
      <span className="text-[12.5px] text-ink-3">{label}</span>
      <button type="button" className="code inline-flex items-center gap-1.5 text-[12px] text-ink-2 hover:text-ink" title={hex}
        onClick={() => navigator.clipboard.writeText(hex).then(() => toast.success("Hash copied"))}>
        {shortHash(hex, 10)} <Copy className="h-3 w-3" />
      </button>
    </div>
  );
}

/** Drill-down for one posted entry: its lines, provenance and cryptographic seal. */
export function EntrySheet({ entryId, onClose, onNavigate }: { entryId: string | null; onClose: () => void; onNavigate: (id: string) => void }) {
  const { can } = useSession();
  const queryClient = useQueryClient();
  const [reversing, setReversing] = useState(false);
  const [on, setOn] = useState(todayIST());
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const { data: entry, isPending, error: loadError } = useQuery({
    queryKey: ["journal", entryId],
    queryFn: () => api.get<JournalEntry>(`/ledger/journals/${entryId}`),
    enabled: Boolean(entryId),
  });

  const reverse = async () => {
    if (!entry) return;
    setBusy(true);
    setError(null);
    try {
      const proposal = await api.post<Proposal>(`/ledger/journals/${entry.id}/reverse`, { on, reason });
      setReversing(false);
      setReason("");
      void queryClient.invalidateQueries({ queryKey: ["journals"] });
      void queryClient.invalidateQueries({ queryKey: ["journal", entry.id] });
      void queryClient.invalidateQueries({ queryKey: ["proposals"] });
      if (proposal.status === "posted" && proposal.posted_entry_id) {
        toast.success("Reversal posted");
        onNavigate(proposal.posted_entry_id);
      } else {
        toast.success("Reversal sent for approval", { description: "It will post once a second person approves it." });
      }
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const canReverse = entry && entry.entry_type !== "reversal" && !entry.reversed_by_id && can("ledger.journal.reverse");

  return (
    <>
      <Sheet
        open={Boolean(entryId)}
        onOpenChange={(open) => !open && onClose()}
        width="lg"
        title={entry ? <span className="flex items-center gap-2"><span className="num text-ink-3">#{entry.seq}</span> {entry.narration}</span> : "Journal entry"}
        description={entry ? `${fmtDate(entry.entry_date)} · ${entry.entity_name} · ${entry.period_name}` : undefined}
        footer={canReverse ? <Button icon={<RotateCcw className="h-4 w-4" />} onClick={() => setReversing(true)}>Reverse entry</Button> : undefined}
      >
        {isPending && <div className="space-y-3"><Skeleton className="h-5 w-2/3" /><Skeleton className="h-28 w-full" /><Skeleton className="h-20 w-full" /></div>}
        {loadError && <Callout tone="neg" title="Could not load this entry">{errorMessage(loadError)}</Callout>}
        {entry && (
          <div className="space-y-6">
            <div className="flex flex-wrap items-center gap-2">
              <Badge tone="neutral" className="capitalize">{titleCase(entry.entry_type)}</Badge>
              {entry.source_type && <Badge tone="info">{titleCase(entry.source_type)}</Badge>}
              {entry.reversed_by_id && (
                <button type="button" onClick={() => onNavigate(entry.reversed_by_id!)}><Badge tone="neg"><Link2 className="h-3 w-3" /> Reversed — view reversal</Badge></button>
              )}
              {entry.reverses_entry_id && (
                <button type="button" onClick={() => onNavigate(entry.reverses_entry_id!)}><Badge tone="warn"><Link2 className="h-3 w-3" /> Reverses #{entry.reverses_seq}</Badge></button>
              )}
            </div>

            <div className="overflow-hidden rounded-[12px] border border-line">
              <table className="w-full text-[13.5px]">
                <thead>
                  <tr className="border-b border-line bg-surface-2/60 text-left text-[11px] font-semibold uppercase tracking-wider text-ink-3">
                    <th className="px-3 py-2">Account</th><th className="px-3 py-2 text-right">Debit</th><th className="px-3 py-2 text-right">Credit</th>
                  </tr>
                </thead>
                <tbody>
                  {entry.lines.map((line) => (
                    <tr key={line.id} className="border-b border-line/60 last:border-0">
                      <td className={cn("px-3 py-2", line.credit_minor > 0 && "pl-8")}>
                        <span className="num mr-2 text-ink-3">{line.account_code}</span>{line.account_name}
                        {(line.cost_center_name || line.memo) && (
                          <div className="mt-0.5 text-xs text-ink-3">{[line.cost_center_name, line.memo].filter(Boolean).join(" · ")}</div>
                        )}
                        {line.txn_currency && line.txn_amount_minor !== null && (
                          <div className="num mt-0.5 text-xs text-ink-3">{line.txn_currency} {inr(line.txn_amount_minor, { symbol: false })} @ {(Number(line.fx_rate_e8) / 1e8).toFixed(4)}</div>
                        )}
                      </td>
                      <td className="px-3 py-2 text-right"><Money value={line.debit_minor} dashZero symbol={false} /></td>
                      <td className="px-3 py-2 text-right"><Money value={line.credit_minor} dashZero symbol={false} /></td>
                    </tr>
                  ))}
                </tbody>
                <tfoot>
                  <tr className="border-t border-line bg-surface-2/60 font-medium">
                    <td className="px-3 py-2 text-ink-3">Total</td>
                    <td className="px-3 py-2 text-right"><Money value={entry.total_minor} /></td>
                    <td className="px-3 py-2 text-right"><Money value={entry.total_minor} /></td>
                  </tr>
                </tfoot>
              </table>
            </div>

            <DescriptionList items={[
              { label: "Posted", value: fmtDateTime(entry.posted_at) },
              { label: "Prepared by", value: entry.created_by_name ?? "System" },
              ...(entry.approval_request_id ? [{ label: "Approval", value: <Link className="text-accent hover:underline" href={`/approvals?request=${entry.approval_request_id}`}>View approval trail</Link> }] : []),
            ]} />

            <section className="rounded-[12px] border border-line bg-surface-2/50 p-4">
              <h3 className="flex items-center gap-2 text-[13.5px] font-semibold text-ink"><ShieldCheck className="h-4 w-4 text-pos" /> Sealed in the hash chain</h3>
              <p className="mt-1 text-[12.5px] leading-relaxed text-ink-3">
                This entry&apos;s contents and the previous entry&apos;s seal were hashed together with SHA-256. Changing a single paisa anywhere before it would break every seal after it.
              </p>
              <div className="mt-2 divide-y divide-line/70">
                <HashRow label="This entry" hex={entry.entry_hash_hex} />
                <HashRow label="Previous entry" hex={entry.prev_hash_hex} />
              </div>
            </section>
          </div>
        )}
      </Sheet>

      <Dialog
        open={reversing}
        onOpenChange={setReversing}
        size="sm"
        title="Reverse this entry"
        description="Posted entries are never edited. A reversal posts the mirror image and links the two."
        footer={<><Button variant="ghost" onClick={() => setReversing(false)}>Cancel</Button><Button variant="primary" loading={busy} disabled={reason.trim().length < 3} onClick={() => void reverse()}>Post reversal</Button></>}
      >
        <div className="space-y-4">
          <Field label="Reversal date">{(props) => <Input {...props} type="date" value={on} min={entry?.entry_date} onChange={(e) => setOn(e.target.value)} />}</Field>
          <Field label="Reason" hint="Recorded permanently with the reversal." error={error}>
            {(props) => <Textarea {...props} value={reason} onChange={(e) => setReason(e.target.value)} maxLength={500} placeholder="e.g. Duplicate of #142" />}
          </Field>
        </div>
      </Dialog>
    </>
  );
}
