"use client";

import { useQuery } from "@tanstack/react-query";
import { ArrowUpRight, RotateCcw } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";
import type { JournalEntry } from "@/components/ledger/types";
import { Callout, Skeleton } from "@/components/ui/card";
import { DescriptionList } from "@/components/ui/page";
import { Money } from "@/components/ui/table";
import { useAccounts } from "@/lib/accounts";
import { api, ApiError, errorMessage } from "@/lib/api";
import { cn } from "@/lib/cn";
import { fmtDate, fmtDateTime, inr } from "@/lib/format";
import { factText } from "@/lib/plain-facts";
import { useSession } from "@/lib/session";
import type { ApprovalDetail } from "./types";

interface ProposalLine {
  account: string;
  debit_minor?: number;
  credit_minor?: number;
  memo?: string | null;
  txn_currency?: string | null;
  txn_amount_minor?: number | null;
  fx_rate_e8?: number | null;
}

interface JournalProposal {
  id: string;
  kind: "journal" | "reversal";
  status: "pending" | "posted" | "rejected" | "cancelled" | "failed";
  posted_entry_id: string | null;
  payload: {
    entry_date?: string; narration?: string; entry_type?: string; lines?: ProposalLine[];
    entry_id?: string; on?: string; reason?: string;
  } | null;
}

interface PreviewLine {
  key: string;
  code: string | null;
  name: string;
  note: string | null;
  debit: number;
  credit: number;
}

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const ISO_DATE = /^\d{4}-\d{2}-\d{2}$/;
const ISO_DATETIME = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/;

const SUMMARY_LABELS: Record<string, string> = { on: "Reversal date", seq: "Entry number" };

function labelOf(key: string): string {
  if (SUMMARY_LABELS[key]) return SUMMARY_LABELS[key];
  const words = key.replace(/_minor$/, "").replace(/[_.-]+/g, " ").trim();
  return words ? words.charAt(0).toUpperCase() + words.slice(1) : key;
}

/** One summary value as plain text. API strings are rendered by React as text, never as markup. */
function formatValue(key: string, value: unknown): ReactNode {
  if (value === null || value === undefined || value === "") return <span className="text-ink-3">—</span>;
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (typeof value === "number") {
    return /_minor$/.test(key) ? <span className="num">{inr(value)}</span> : <span className="num">{value.toLocaleString("en-IN")}</span>;
  }
  if (typeof value === "string") {
    if (UUID.test(value)) return <span className="code text-[12px] text-ink-2" title={value}>{value.slice(0, 8)}…</span>;
    if (ISO_DATE.test(value)) return fmtDate(value);
    if (ISO_DATETIME.test(value)) return fmtDateTime(value);
    if (/(^|_)(type|kind|status|mode)$/.test(key)) return labelOf(value);
    return <span className="whitespace-pre-wrap break-words">{value}</span>;
  }
  if (Array.isArray(value)) {
    const simple = value.every((item) => typeof item === "string" || typeof item === "number");
    return simple ? value.join(", ") : `${value.length} ${value.length === 1 ? "item" : "items"}`;
  }
  return <span className="text-[12.5px] text-ink-2">{factText(key, value).text}</span>;
}

/** The deterministic facts the submitter's screen attached to the request. */
export function SummaryList({ summary }: { summary: Record<string, unknown> | null }) {
  // Internal ids mean nothing to an approver; the preview above links to the record itself.
  const entries = Object.entries(summary ?? {}).filter(([, value]) => !(typeof value === "string" && UUID.test(value)));
  if (entries.length === 0) return null;
  return <DescriptionList items={entries.map(([key, value]) => ({ label: labelOf(key), value: formatValue(key, value) }))} />;
}

function LinesTable({ lines, total, caption }: { lines: PreviewLine[]; total: number | null; caption: string }) {
  return (
    <div className="overflow-x-auto rounded-[12px] border border-line">
      <table className="w-full min-w-[22rem] text-[13.5px]">
        <caption className="sr-only">{caption}</caption>
        <thead>
          <tr className="border-b border-line bg-surface-2/60 text-left text-[11px] font-semibold uppercase tracking-wider text-ink-3">
            <th scope="col" className="px-3 py-2">Account</th>
            <th scope="col" className="px-3 py-2 text-right">Debit</th>
            <th scope="col" className="px-3 py-2 text-right">Credit</th>
          </tr>
        </thead>
        <tbody>
          {lines.map((line) => (
            <tr key={line.key} className="border-b border-line/60 last:border-0">
              <td className={cn("px-3 py-2", line.credit > 0 && "pl-8")}>
                {line.code && <span className="num mr-2 text-ink-3">{line.code}</span>}{line.name}
                {line.note && <div className="mt-0.5 text-xs text-ink-3">{line.note}</div>}
              </td>
              <td className="px-3 py-2 text-right"><Money value={line.debit} dashZero symbol={false} /></td>
              <td className="px-3 py-2 text-right"><Money value={line.credit} dashZero symbol={false} /></td>
            </tr>
          ))}
        </tbody>
        {total !== null && (
          <tfoot>
            <tr className="border-t border-line bg-surface-2/60 font-medium">
              <td className="px-3 py-2 text-ink-3">Total</td>
              <td className="px-3 py-2 text-right"><Money value={total} /></td>
              <td className="px-3 py-2 text-right"><Money value={total} /></td>
            </tr>
          </tfoot>
        )}
      </table>
    </div>
  );
}

function PreviewError({ error, what }: { error: unknown; what: string }) {
  const gone = error instanceof ApiError && error.status === 404;
  return (
    <Callout tone="warn" title={`Could not load ${what}`}>
      {gone ? "It no longer exists. The summary below is what was submitted." : errorMessage(error)}
    </Callout>
  );
}

function PostedLink({ entryId, children }: { entryId: string; children: ReactNode }) {
  return (
    <Link href={`/ledger?entry=${entryId}`} className="inline-flex items-center gap-1 text-[13px] font-medium text-accent hover:underline">
      {children} <ArrowUpRight className="h-3.5 w-3.5" aria-hidden="true" />
    </Link>
  );
}

function fxNote(line: ProposalLine): string | null {
  if (!line.txn_currency || line.txn_amount_minor === null || line.txn_amount_minor === undefined || !line.fx_rate_e8) return null;
  return `${line.txn_currency} ${inr(line.txn_amount_minor, { symbol: false })} @ ${(Number(line.fx_rate_e8) / 1e8).toFixed(4)}`;
}

/** A proposed journal entry: the exact lines that will be posted if the request is approved. */
function JournalPreview({ request }: { request: ApprovalDetail }) {
  const proposal = useQuery({
    queryKey: ["proposals", "detail", request.subject_id],
    queryFn: () => api.get<JournalProposal>(`/ledger/proposals/${request.subject_id}`),
  });
  const accounts = useAccounts({ includeInactive: true });

  if (proposal.isPending) return <Skeleton className="h-32 w-full" />;
  if (proposal.error) return <PreviewError error={proposal.error} what="the proposed entry" />;

  const payload = proposal.data.payload ?? {};
  const byRef = new Map<string, { code: string; name: string }>();
  for (const account of accounts.data?.items ?? []) {
    byRef.set(account.id, account);
    byRef.set(account.code, account);
    if (account.system_key) byRef.set(account.system_key, account);
  }
  const lines: PreviewLine[] = (payload.lines ?? []).map((line, index) => {
    const account = byRef.get(line.account);
    return {
      key: `${index}`,
      code: account?.code ?? null,
      name: account?.name ?? (accounts.isPending ? "Loading account…" : UUID.test(line.account) ? "Account not found" : line.account),
      note: [line.memo, fxNote(line)].filter(Boolean).join(" · ") || null,
      debit: Number(line.debit_minor ?? 0),
      credit: Number(line.credit_minor ?? 0),
    };
  });
  const posted = proposal.data.status === "posted" && proposal.data.posted_entry_id;

  return (
    <div className="space-y-3">
      {payload.narration && <p className="whitespace-pre-wrap break-words text-sm leading-relaxed text-ink">{payload.narration}</p>}
      <LinesTable lines={lines} total={Number(request.amount_minor)} caption="Lines of the proposed journal entry" />
      <p className="text-xs leading-relaxed text-ink-3">
        {posted ? "These lines were posted exactly as shown." : request.status === "pending"
          ? `Approving posts these lines exactly as shown${payload.entry_date ? `, dated ${fmtDate(payload.entry_date)}` : ""}. Nothing is in the books until then.`
          : "These lines were proposed and never posted."}
      </p>
      {posted && <PostedLink entryId={posted}>View the posted entry</PostedLink>}
    </div>
  );
}

/** A proposed reversal: the posted entry it will mirror, and why. */
function ReversalPreview({ request }: { request: ApprovalDetail }) {
  const summary = request.summary ?? {};
  const entryId = typeof summary.entry_id === "string" && UUID.test(summary.entry_id) ? summary.entry_id : null;
  const on = typeof summary.on === "string" ? summary.on : null;

  const entry = useQuery({
    queryKey: ["journal", entryId],
    queryFn: () => api.get<JournalEntry>(`/ledger/journals/${entryId}`),
    enabled: Boolean(entryId),
  });
  const proposal = useQuery({
    queryKey: ["proposals", "detail", request.subject_id],
    queryFn: () => api.get<JournalProposal>(`/ledger/proposals/${request.subject_id}`),
    enabled: request.status === "approved",
  });

  if (!entryId) return null;
  if (entry.isPending) return <Skeleton className="h-32 w-full" />;
  if (entry.error) return <PreviewError error={entry.error} what="the entry being reversed" />;

  const original = entry.data;
  const lines: PreviewLine[] = original.lines.map((line) => ({
    key: line.id,
    code: line.account_code,
    name: line.account_name,
    note: [line.cost_center_name, line.memo].filter(Boolean).join(" · ") || null,
    debit: Number(line.debit_minor),
    credit: Number(line.credit_minor),
  }));
  const postedId = proposal.data?.posted_entry_id ?? original.reversed_by_id;

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
        <p className="min-w-0 text-sm text-ink">
          <RotateCcw className="mr-1.5 inline h-3.5 w-3.5 text-ink-3" aria-hidden="true" />
          Entry being reversed: <span className="num text-ink-3">#{original.seq}</span> <span className="break-words">{original.narration}</span>
        </p>
        <PostedLink entryId={original.id}>Open entry</PostedLink>
      </div>
      <LinesTable lines={lines} total={Number(original.total_minor)} caption={`Lines of entry ${original.seq}, which this request reverses`} />
      <p className="text-xs leading-relaxed text-ink-3">
        Posted {fmtDate(original.entry_date)} · {original.entity_name}.{" "}
        {request.status === "pending"
          ? `Approving posts the mirror image of these lines${on ? ` on ${fmtDate(on)}` : ""} and links the two entries. The original is never edited.`
          : request.status === "approved" ? "The reversal posted the mirror image of these lines." : "No reversal was posted."}
      </p>
      {request.status === "approved" && postedId && <PostedLink entryId={postedId}>View the reversal entry</PostedLink>}
    </div>
  );
}

/**
 * What a request will actually do. Journals and reversals show their ledger lines; every
 * subject shows the summary its own screen attached at submission.
 */
export function SubjectPreview({ request }: { request: ApprovalDetail }) {
  const { can } = useSession();
  const ledger = can("ledger.read");
  return (
    <div className="space-y-4">
      {ledger && request.subject_type === "journal" && <JournalPreview request={request} />}
      {ledger && request.subject_type === "journal_reversal" && <ReversalPreview request={request} />}
      <SummaryList summary={request.summary} />
    </div>
  );
}
