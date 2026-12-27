"use client";

import { Problem } from "@/components/report/problem";
import { useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, ArrowUpRight, Check, CircleHelp, FileText, Keyboard, Mic, ShieldX, Trash2, Volume2 } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";
import { toast } from "sonner";
import { AccountSelect } from "@/components/account-select";
import { Button } from "@/components/ui/button";
import { Badge, Callout, Kbd } from "@/components/ui/card";
import { Input, MoneyInput } from "@/components/ui/input";
import { Tooltip } from "@/components/ui/tooltip";
import { errorMessage } from "@/lib/api";
import { captureApi, type Draft, type DraftPatch } from "@/lib/capture";
import { cn } from "@/lib/cn";
import { fmtDate, inr, titleCase } from "@/lib/format";
import { speakAloud, stopSpeaking } from "@/lib/speech";

const DETAIL_LABEL = { brand: "Brand", serial: "Serial no.", warranty: "Warranty", invoice: "Invoice" } as const;
const SOURCE_ICON = { voice: Mic, text: Keyboard, document: FileText, email: FileText, sync: Keyboard } as const;

function Confidence({ value }: { value: number | undefined }) {
  if (value === undefined) return null;
  const level = value >= 0.9 ? 3 : value >= 0.75 ? 2 : 1;
  const label = level === 3 ? "High confidence" : level === 2 ? "Fairly confident — please check" : "Low confidence — please check";
  return (
    <Tooltip content={`${label} (${Math.round(value * 100)}%)`}>
      <span className="inline-flex items-center gap-[3px]" aria-label={label}>
        {[1, 2, 3].map((i) => (
          <span key={i} className={cn("h-1.5 w-1.5 rounded-full", i <= level ? (level === 3 ? "bg-pos" : level === 2 ? "bg-warn" : "bg-neg") : "bg-line-strong")} />
        ))}
      </span>
    </Tooltip>
  );
}

function Row({ label, confidence, children }: { label: string; confidence?: number; children: React.ReactNode }) {
  return (
    <div className="grid grid-cols-[92px_minmax(0,1fr)] items-center gap-3 py-1.5">
      <div className="flex items-center gap-2 text-[12.5px] text-ink-3">{label} <Confidence value={confidence} /></div>
      <div className="min-w-0">{children}</div>
    </div>
  );
}

/**
 * The reviewed voucher. Nothing here has touched the ledger: the user sees exactly which
 * accounts will be debited and credited, can correct any field, and only then confirms.
 */
export function DraftCard({ draft: initial, onChange, onDone, compact = false, inChat = false }: {
  draft: Draft; onChange?: (draft: Draft) => void; onDone?: (draft: Draft, action: "confirmed" | "discarded") => void; compact?: boolean;
  /** Inside a conversation the question and the sentence are already in the chat. */
  inChat?: boolean;
}) {
  const queryClient = useQueryClient();
  const [draft, setDraft] = useState(initial);
  // Follow the parent when it hands us a newer version of the draft (React's documented
  // "adjust state when a prop changes" pattern — no effect, no extra paint).
  const [seen, setSeen] = useState(initial);
  if (seen !== initial) {
    setSeen(initial);
    setDraft(initial);
  }
  const [busy, setBusy] = useState<null | "save" | "confirm" | "discard" | "readback">(null);
  const [error, setError] = useState<string | null>(null);

  const apply = (next: Draft) => { setDraft(next); onChange?.(next); };
  const editable = draft.status === "draft" || draft.status === "needs_clarification" || draft.status === "needs_attention";
  const f = draft.fields;
  const Icon = SOURCE_ICON[draft.source] ?? Keyboard;

  const save = async (patch: DraftPatch) => {
    setBusy("save");
    setError(null);
    try {
      apply(await captureApi.patch(draft.id, patch));
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  const confirm = async () => {
    setBusy("confirm");
    setError(null);
    try {
      const next = await captureApi.confirm(draft.id);
      apply(next);
      void queryClient.invalidateQueries({ queryKey: ["badge"] });
      void queryClient.invalidateQueries({ queryKey: ["capture"] });
      void queryClient.invalidateQueries({ queryKey: ["dashboard"] });
      const waiting = next.result?.approval_request_id && !next.result?.posted_entry_id;
      toast.success(waiting ? "Sent for approval" : "Posted to the ledger", {
        description: waiting ? "A second person needs to approve this before it posts." : `${inr(f.amount_minor)} · ${f.category_account?.name ?? titleCase(draft.kind)}`,
      });
      onDone?.(next, "confirmed");
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  const discard = async () => {
    setBusy("discard");
    try {
      const next = await captureApi.discard(draft.id);
      apply(next);
      void queryClient.invalidateQueries({ queryKey: ["badge"] });
      void queryClient.invalidateQueries({ queryKey: ["capture"] });
      onDone?.(next, "discarded");
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  const readback = async () => {
    setBusy("readback");
    try {
      const rb = await captureApi.readback(draft.id);
      if (!(await speakAloud(rb)) && !rb.audio_base64) toast.message(rb.text);
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setBusy(null);
    }
  };
  useEffect(() => stopSpeaking, []);

  if (draft.status === "rejected") {
    return (
      <Callout tone="neg" icon={<ShieldX className="h-4 w-4" />} title="Nothing was recorded">
        {draft.refusal_reason ?? "That did not look like a transaction."}
        {draft.transcript && <p className="mt-1.5 italic text-ink-3">“{draft.transcript}”</p>}
      </Callout>
    );
  }

  const ready = Boolean(f.amount_minor && f.category_account && (draft.kind === "bill" || f.payment_account) && f.entry_date) && draft.status !== "needs_clarification";
  const totalDr = draft.proposed_journal?.lines.reduce((s, l) => s + l.debit_minor, 0) ?? 0;

  return (
    <article className="overflow-hidden rounded-[16px] border border-line bg-surface shadow-md" aria-label={`${titleCase(draft.kind)} draft`}>
      <header className="flex items-start justify-between gap-4 px-5 pb-3 pt-4">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <Badge tone="accent"><Icon className="h-3 w-3" /> {titleCase(draft.kind)}</Badge>
            {draft.status !== "draft" && <Badge tone={draft.status === "posted" || draft.status === "confirmed" ? "pos" : "warn"} dot>{titleCase(draft.status)}</Badge>}
            <span className="flex items-center gap-1.5 text-xs text-ink-3"><Confidence value={draft.confidence} /> {Math.round(draft.confidence * 100)}%</span>
          </div>
          {draft.transcript && !inChat && <p className="mt-2 line-clamp-3 text-[13.5px] italic leading-relaxed text-ink-2">“{draft.transcript}”</p>}
        </div>
        <div className="shrink-0 text-right">
          <div className="num text-[26px] font-medium leading-none tracking-tight text-ink">{inr(f.amount_minor)}</div>
          {f.tax?.tax_minor ? <div className="num mt-1 text-xs text-ink-3">incl. GST {inr(f.tax.tax_minor)}</div> : null}
        </div>
      </header>

      {draft.clarification && editable && !inChat && (
        <div className="mx-5 mb-3 rounded-[12px] border border-warn/30 bg-warn-soft p-3.5">
          <p className="flex items-center gap-2 text-[13.5px] font-medium text-ink"><CircleHelp className="h-4 w-4 text-warn" /> {draft.clarification.question}</p>
          <div className="mt-2.5 flex flex-wrap gap-2">
            {draft.clarification.options.map((option) => (
              <button key={option.value} type="button" disabled={busy !== null}
                onClick={async () => { setBusy("save"); try { apply(await captureApi.clarify(draft.id, draft.clarification!.field, option.value)); } catch (err) { setError(errorMessage(err)); } finally { setBusy(null); } }}
                className="rounded-[9px] border border-line-strong bg-surface px-3 py-1.5 text-left text-[13px] font-medium text-ink shadow-sm hover:border-accent">
                {option.label}{option.hint && <span className="ml-1.5 font-normal text-ink-3">{option.hint}</span>}
              </button>
            ))}
          </div>
        </div>
      )}

      {draft.warnings.length > 0 && (
        <ul className="mx-5 mb-3 space-y-1.5">
          {draft.warnings.map((w) => (
            <li key={w.code + w.message} className="flex items-start gap-2 text-[12.5px] text-warn"><AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" /> <span className="text-ink-2">{w.message}</span></li>
          ))}
        </ul>
      )}

      <div className="border-t border-dashed border-line-strong px-5 py-2.5">
        <Row label={draft.kind === "income" ? "From" : "To"} confidence={draft.field_confidence.counterparty}>
          {editable ? <Input defaultValue={f.counterparty ?? ""} key={`cp-${f.counterparty}`} onBlur={(e) => e.target.value !== (f.counterparty ?? "") && void save({ counterparty: e.target.value || null })} placeholder="Who was it?" className="h-8" /> : <span className="text-sm">{f.counterparty ?? "—"}</span>}
        </Row>
        <Row label="Amount" confidence={draft.field_confidence.amount_minor}>
          {editable ? <MoneyInput value={f.amount_minor} onValueChange={() => undefined} onBlur={(e) => { const raw = e.target.value.replace(/[₹,\s]/g, ""); const minor = /^\d+(\.\d{0,2})?$/.test(raw) ? Math.round(Number(raw) * 100) : null; if (minor !== null && minor !== f.amount_minor) void save({ amount_minor: minor }); }} className="h-8" /> : <span className="num text-sm">{inr(f.amount_minor)}</span>}
        </Row>
        <Row label="Category" confidence={draft.field_confidence.category_account}>
          {editable ? <AccountSelect value={f.category_account?.id ?? ""} onChange={(e) => e.target.value && void save({ category_account_id: e.target.value })} filter={(a) => !a.is_cash} className="h-8" /> : <span className="text-sm">{f.category_account ? `${f.category_account.code} · ${f.category_account.name}` : "—"}</span>}
        </Row>
        {draft.kind !== "bill" && (
          <Row label={draft.kind === "income" ? "Into" : "Paid from"} confidence={draft.field_confidence.payment_account}>
            {editable ? <AccountSelect value={f.payment_account?.id ?? ""} onChange={(e) => e.target.value && void save({ payment_account_id: e.target.value })} filter={(a) => a.is_cash || a.subtype === "card" || a.type === "liability"} placeholder="Which account?" className="h-8" /> : <span className="text-sm">{f.payment_account?.name ?? "—"}</span>}
          </Row>
        )}
        <Row label="Date" confidence={draft.field_confidence.entry_date}>
          {editable ? <Input type="date" defaultValue={f.entry_date ?? ""} key={`d-${f.entry_date}`} onChange={(e) => e.target.value && e.target.value !== f.entry_date && void save({ entry_date: e.target.value })} className="h-8 w-44" /> : <span className="text-sm">{fmtDate(f.entry_date)}</span>}
        </Row>
      </div>

      {(draft.details?.length ?? 0) > 0 && (
        <dl className="border-t border-dashed border-line-strong px-5 py-2.5 text-sm" aria-label="Item details">
          {draft.details?.map((d) => (
            <div key={d.field} className="grid grid-cols-[92px_minmax(0,1fr)] gap-3 py-1">
              <dt className="text-[12.5px] text-ink-3">{DETAIL_LABEL[d.field]}</dt>
              <dd className="flex min-w-0 items-center gap-1.5 text-ink">{d.field === "invoice" && <FileText className="h-3.5 w-3.5 shrink-0 text-ink-3" aria-hidden="true" />}<span className="truncate">{d.value}</span></dd>
            </div>
          ))}
        </dl>
      )}

      {draft.proposed_journal && !compact && (
        <div className="border-t border-dashed border-line-strong bg-surface-2/50 px-5 py-3">
          <div className="eyebrow mb-1.5 flex items-center justify-between">
            <span>Proposed entry</span>
            <span className="normal-case tracking-normal text-ink-3">balanced · {inr(totalDr)}</span>
          </div>
          <table className="w-full text-[13px]">
            <tbody>
              {draft.proposed_journal.lines.map((line, i) => (
                <tr key={i}>
                  <td className={cn("py-0.5", line.credit_minor > 0 && "pl-5")}>
                    <span className="mr-2 text-[11px] font-semibold uppercase text-ink-3">{line.debit_minor > 0 ? "Dr" : "Cr"}</span>
                    <span className="num mr-1.5 text-ink-3">{line.account_code}</span>{line.account_name}
                  </td>
                  <td className="num w-28 text-right">{line.debit_minor > 0 ? inr(line.debit_minor, { symbol: false }) : ""}</td>
                  <td className="num w-28 text-right">{line.credit_minor > 0 ? inr(line.credit_minor, { symbol: false }) : ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {error && <Problem className="border-t border-line px-5 py-2.5 text-[13px] text-neg">{error}</Problem>}

      <footer className="flex items-center gap-2 border-t border-line px-4 py-3">
        {editable ? (
          <>
            <Button variant="ghost" size="sm" icon={<Trash2 className="h-3.5 w-3.5" />} loading={busy === "discard"} disabled={busy !== null} onClick={() => void discard()}>Discard</Button>
            <Button variant="ghost" size="sm" icon={<Volume2 className="h-3.5 w-3.5" />} loading={busy === "readback"} disabled={busy !== null} onClick={() => void readback()}>Read back</Button>
            <Button variant="accent" className="ml-auto" icon={<Check className="h-4 w-4" />} loading={busy === "confirm"} disabled={!ready || (busy !== null && busy !== "confirm")} onClick={() => void confirm()}>
              Confirm <Kbd className="ml-1 border-black/15 bg-black/10 text-current">⏎</Kbd>
            </Button>
          </>
        ) : (
          <>
            <span className="text-[13px] text-ink-3">
              {draft.status === "posted" ? "Posted to the ledger." : draft.status === "confirmed" ? "Waiting for approval." : draft.status === "discarded" ? "Discarded." : titleCase(draft.status)}
            </span>
            {draft.result?.posted_entry_id && (
              <Link href={`/ledger?entry=${draft.result.posted_entry_id}`} className="ml-auto inline-flex items-center gap-1 text-[13px] font-medium text-accent hover:underline">View entry <ArrowUpRight className="h-3.5 w-3.5" /></Link>
            )}
            {!draft.result?.posted_entry_id && draft.result?.approval_request_id && (
              <Link href={`/approvals?request=${draft.result.approval_request_id}`} className="ml-auto inline-flex items-center gap-1 text-[13px] font-medium text-accent hover:underline">Track approval <ArrowUpRight className="h-3.5 w-3.5" /></Link>
            )}
          </>
        )}
      </footer>
    </article>
  );
}
