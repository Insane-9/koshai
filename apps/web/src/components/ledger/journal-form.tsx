"use client";

import { Problem } from "@/components/report/problem";
import { useQueryClient } from "@tanstack/react-query";
import { Plus, Scale, Trash2 } from "lucide-react";
import { useMemo, useState } from "react";
import { toast } from "sonner";
import { AccountSelect } from "@/components/account-select";
import { Button } from "@/components/ui/button";
import { Field, Input, MoneyInput } from "@/components/ui/input";
import { Dialog } from "@/components/ui/overlay";
import { api, errorMessage } from "@/lib/api";
import { cn } from "@/lib/cn";
import { inr, todayIST } from "@/lib/format";
import type { Proposal } from "./types";

interface Line { key: number; account: string; debit: number | null; credit: number | null; memo: string }
let counter = 0;
const blank = (): Line => ({ key: ++counter, account: "", debit: null, credit: null, memo: "" });

/**
 * Manual journal entry. The form cannot submit an unbalanced entry, and the server and the
 * database each check again. In a team workspace the entry waits for a second approver.
 */
export function JournalForm({ open, onOpenChange, onPosted }: { open: boolean; onOpenChange: (open: boolean) => void; onPosted?: (entryId: string) => void }) {
  const queryClient = useQueryClient();
  const [date, setDate] = useState(todayIST());
  const [narration, setNarration] = useState("");
  const [lines, setLines] = useState<Line[]>(() => [blank(), blank()]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const totals = useMemo(() => {
    const debit = lines.reduce((s, l) => s + (l.debit ?? 0), 0);
    const credit = lines.reduce((s, l) => s + (l.credit ?? 0), 0);
    return { debit, credit, diff: debit - credit };
  }, [lines]);
  const filled = lines.filter((l) => l.account && ((l.debit ?? 0) > 0 || (l.credit ?? 0) > 0));
  const valid = narration.trim().length > 0 && filled.length >= 2 && totals.diff === 0 && totals.debit > 0 && filled.every((l) => !((l.debit ?? 0) > 0 && (l.credit ?? 0) > 0));

  const update = (key: number, patch: Partial<Line>) => setLines((prev) => prev.map((l) => (l.key === key ? { ...l, ...patch } : l)));
  const reset = () => { setNarration(""); setLines([blank(), blank()]); setError(null); setDate(todayIST()); };

  /** Put the difference on the first empty line (or a new one) so the entry balances. */
  const autoBalance = () => {
    if (totals.diff === 0) return;
    const side = totals.diff > 0 ? "credit" : "debit";
    const amount = Math.abs(totals.diff);
    setLines((prev) => {
      const target = prev.find((l) => !(l.debit ?? 0) && !(l.credit ?? 0));
      if (target) return prev.map((l) => (l.key === target.key ? { ...l, [side]: amount } : l));
      return [...prev, { ...blank(), [side]: amount }];
    });
  };

  const submit = async () => {
    setBusy(true);
    setError(null);
    try {
      const proposal = await api.post<Proposal>("/ledger/journals", {
        entry_date: date,
        narration: narration.trim(),
        lines: filled.map((l) => ({
          account: l.account,
          ...(l.debit ? { debit_minor: l.debit } : { credit_minor: l.credit }),
          ...(l.memo.trim() ? { memo: l.memo.trim() } : {}),
        })),
      });
      void queryClient.invalidateQueries({ queryKey: ["journals"] });
      void queryClient.invalidateQueries({ queryKey: ["proposals"] });
      void queryClient.invalidateQueries({ queryKey: ["accounts"] });
      void queryClient.invalidateQueries({ queryKey: ["dashboard"] });
      if (proposal.status === "posted" && proposal.posted_entry_id) {
        toast.success("Entry posted", { description: `${inr(totals.debit)} · sealed into the ledger` });
        onPosted?.(proposal.posted_entry_id);
      } else {
        toast.success("Sent for approval", { description: "The entry will post once a second person approves it." });
      }
      reset();
      onOpenChange(false);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      size="xl"
      title="New journal entry"
      description="Debits must equal credits. Once posted, an entry can only be corrected by a reversal."
      footer={
        <>
          <div className={cn("mr-auto flex items-center gap-2 text-[13px]", totals.diff === 0 && totals.debit > 0 ? "text-pos" : "text-ink-3")}>
            <Scale className="h-4 w-4" />
            {totals.diff === 0 ? (totals.debit > 0 ? `Balanced · ${inr(totals.debit)}` : "Enter at least two lines") : (
              <span className="text-neg">Out by {inr(Math.abs(totals.diff))} <button type="button" className="ml-1 font-medium text-accent underline" onClick={autoBalance}>balance it</button></span>
            )}
          </div>
          <Button variant="ghost" onClick={() => onOpenChange(false)}>Cancel</Button>
          <Button variant="primary" loading={busy} disabled={!valid} onClick={() => void submit()}>Post entry</Button>
        </>
      }
    >
      <div className="grid gap-4 sm:grid-cols-[180px_1fr]">
        <Field label="Date">{(props) => <Input {...props} type="date" value={date} onChange={(e) => setDate(e.target.value)} />}</Field>
        <Field label="Narration">{(props) => <Input {...props} value={narration} onChange={(e) => setNarration(e.target.value)} maxLength={1000} placeholder="What is this entry for?" autoFocus />}</Field>
      </div>

      <div className="mt-5">
        <div className="mb-1.5 hidden grid-cols-[minmax(0,1.6fr)_130px_130px_minmax(0,1fr)_32px] gap-2 px-0.5 text-[11.5px] font-semibold uppercase tracking-wider text-ink-3 md:grid">
          <span>Account</span><span className="text-right">Debit</span><span className="text-right">Credit</span><span>Note</span><span />
        </div>
        <div className="space-y-2">
          {lines.map((line, index) => (
            <div key={line.key} className="grid grid-cols-2 gap-2 rounded-[10px] border border-line p-2 md:grid-cols-[minmax(0,1.6fr)_130px_130px_minmax(0,1fr)_32px] md:border-0 md:p-0">
              <AccountSelect aria-label={`Line ${index + 1} account`} className="col-span-2 md:col-span-1" value={line.account} onChange={(e) => update(line.key, { account: e.target.value })} />
              <MoneyInput aria-label={`Line ${index + 1} debit`} value={line.debit} onValueChange={(v) => update(line.key, { debit: v, ...(v ? { credit: null } : {}) })} />
              <MoneyInput aria-label={`Line ${index + 1} credit`} value={line.credit} onValueChange={(v) => update(line.key, { credit: v, ...(v ? { debit: null } : {}) })} />
              <Input aria-label={`Line ${index + 1} note`} className="col-span-2 md:col-span-1" value={line.memo} onChange={(e) => update(line.key, { memo: e.target.value })} placeholder="Optional" maxLength={500} />
              <button type="button" aria-label={`Remove line ${index + 1}`} disabled={lines.length <= 2} onClick={() => setLines((prev) => prev.filter((l) => l.key !== line.key))}
                className="col-span-2 flex h-9 items-center justify-center rounded-[8px] text-ink-3 hover:bg-surface-2 hover:text-neg disabled:opacity-30 md:col-span-1">
                <Trash2 className="h-4 w-4" />
              </button>
            </div>
          ))}
        </div>
        <Button variant="ghost" size="sm" className="mt-2" icon={<Plus className="h-3.5 w-3.5" />} onClick={() => setLines((prev) => [...prev, blank()])}>Add line</Button>
      </div>
      {error && <Problem className="mt-3 text-[13px] text-neg">{error}</Problem>}
    </Dialog>
  );
}
