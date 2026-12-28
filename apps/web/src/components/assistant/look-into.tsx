"use client";

import { Problem } from "@/components/report/problem";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowRight, Check, CircleAlert, Search, Trash2 } from "lucide-react";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { Button, Spinner } from "@/components/ui/button";
import { ReportLink } from "@/components/report/problem";
import { Card, CardHeader } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { api } from "@/lib/api";
import { fmtDate } from "@/lib/format";

interface Point { title: string; detail: string; page: string }
interface Look {
  id: string; question: string; status: "working" | "done" | "failed"; steps: { name: string; ok: boolean }[];
  answer: { summary: string; points: Point[]; left_out: number } | null; problem: string | null; created_at: string;
}

const CHECKED: Record<string, string> = {
  list_money_to_collect: "Unpaid invoices", list_bills_to_pay: "Bills to pay", get_cash_plan: "Cash plan", list_pending_approvals: "Approvals",
  get_approval: "One approval", get_month_end_checklist: "Month-end checklist", get_cash_position: "Cash and bank", get_profit_and_loss: "Profit and loss",
  get_balance_sheet: "Balance sheet", list_journal_entries: "Recent entries", search_accounts: "Accounts",
};
const PAGES: Record<string, { href: string; label: string }> = {
  receivables: { href: "/receivables", label: "Get paid" }, payables: { href: "/payables", label: "Bills" }, cash_plan: { href: "/cash-plan", label: "Cash plan" },
  approvals: { href: "/approvals", label: "Approvals" }, month_end: { href: "/ledger/close", label: "Month end" }, reports: { href: "/reports", label: "Reports" },
  ledger: { href: "/ledger", label: "Ledger" },
};
const WHY: Record<string, string> = {
  switched_off: "Sarvam calls have been switched off in the admin settings. Please contact the admin.",
  no_credits: "You ran out of AI credits. Ask the admin for more, then ask this again.",
  figures_did_not_match: "The answer had amounts or dates that are not in your books, so it is not shown. Please ask again.",
  nothing_read: "Nothing in your books could be read for this. Try asking about money, bills, approvals or month end.",
  stopped: "This was interrupted. Please ask again.",
  turn_limit: "This took too many steps. Try a smaller question.",
};

/** Questions a Sarvam Managed Agent works through by reading this workspace. It cannot change anything. */
export function LookInto({ title, solo }: { title: string; solo: boolean }) {
  const client = useQueryClient();
  const [text, setText] = useState("");
  const [open, setOpen] = useState<string | null>(null);
  const looks = useQuery({
    queryKey: ["assistant", "looks"], queryFn: () => api.get<{ can_look: boolean; items: Look[] }>("/assistant/looks"),
    refetchInterval: (q) => (q.state.data?.items.some((i) => i.status === "working") ? 1500 : false),
  });
  const refresh = () => client.invalidateQueries({ queryKey: ["assistant", "looks"] });
  const ask = useMutation({
    mutationFn: (question: string) => api.post<Look>("/assistant/looks", { question }),
    onSuccess: (row) => { setText(""); setOpen(row.id); void refresh(); },
  });
  const remove = useMutation({ mutationFn: (id: string) => api.delete(`/assistant/looks/${id}`), onSuccess: () => { setOpen(null); void refresh(); } });

  const items = looks.data?.items ?? [];
  const shown = items.find((i) => i.id === open) ?? items[0];
  const working = ask.isPending || items.some((i) => i.status === "working");
  const answerRef = useRef<HTMLDivElement>(null);
  const finished = shown && shown.id === open && shown.status !== "working" ? shown.id : null;
  useEffect(() => { if (finished) answerRef.current?.scrollIntoView({ block: "nearest", behavior: "smooth" }); }, [finished]);

  if (!looks.data?.can_look && items.length === 0) return null;
  const ready = ["What needs me today?", solo ? "Will my money last this month?" : "Who is holding up approvals?", "What is left before month end?"];
  return (
    <Card>
      <CardHeader title={title} description="Ask, and an agent reads your books to find out. It can look, never change or pay." />
      {looks.data?.can_look && (
        <div className="space-y-3 px-5 pb-4">
          <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); if (text.trim().length > 2 && !working) ask.mutate(text.trim()); }}>
            <Input aria-label="Your question" placeholder="Ask about your business, in any language" maxLength={500} value={text} onChange={(e) => setText(e.target.value)} />
            <Button type="submit" variant="accent" disabled={text.trim().length < 3 || working} icon={<Search className="h-4 w-4" />}>Look</Button>
          </form>
          <div className="flex flex-wrap gap-2">
            {ready.map((q) => <Button key={q} size="sm" disabled={working} onClick={() => ask.mutate(q)}>{q}</Button>)}
          </div>
          {ask.error && <Problem className="text-[13px] text-neg">{ask.error.message}</Problem>}
        </div>
      )}
      {shown && (
        <div ref={answerRef} className="border-t border-line px-5 py-4" aria-live="polite" aria-busy={shown.status === "working"}>
          <div className="flex items-start justify-between gap-3">
            <p className="min-w-0 break-words text-[13px] text-ink-3">“{shown.question}” · {fmtDate(shown.created_at)}</p>
            {shown.status !== "working" && (
              <button type="button" aria-label="Delete this question" className="-m-2 shrink-0 p-2 text-ink-3 hover:text-ink" disabled={remove.isPending} onClick={() => remove.mutate(shown.id)}><Trash2 className="h-4 w-4" /></button>
            )}
          </div>
          <Answer look={shown} />
          {shown.status !== "working" && <ReportLink className="mt-3" label="Report this answer" report={{ source: "mira", shown: [shown.answer?.summary, ...(shown.answer?.points ?? []).map((x) => `${x.title}: ${x.detail}`)].filter(Boolean).join("\n") || (WHY[shown.problem ?? ""] ?? "This could not be answered just now."), said: shown.question }} />}
        </div>
      )}
      {items.length > 1 && (
        <details className="border-t border-line px-5 py-3">
          <summary className="cursor-pointer text-[13px] text-ink-2">Earlier questions</summary>
          <ul className="mt-2 space-y-1">
            {items.filter((i) => i.id !== shown?.id).map((i) => (
              <li key={i.id}><button type="button" className="max-w-full truncate text-left text-[13.5px] text-accent hover:underline" onClick={() => setOpen(i.id)}>{i.question}</button></li>
            ))}
          </ul>
        </details>
      )}
    </Card>
  );
}

function Answer({ look }: { look: Look }) {
  const { answer } = look;
  return (
    <>
      {look.status === "working" && <p className="mt-2 flex items-center gap-2 text-[14px] text-ink-2"><Spinner className="h-4 w-4" />{look.steps.length ? "Working out what matters" : "Deciding what to check"}</p>}
      {look.status === "failed" && <p className="mt-2 text-[14px] text-ink-2">{WHY[look.problem ?? ""] ?? "This could not be answered just now. Please try again."}</p>}
      {answer?.summary && <p className="mt-2 max-w-prose text-[16px] font-medium leading-snug text-ink">{answer.summary}</p>}
      {answer && answer.points.length > 0 && (
        <ol className="mt-3 divide-y divide-line/70">
          {answer.points.map((x, i) => { const page = PAGES[x.page]; return (
            <li key={i} className="flex flex-wrap items-center gap-x-4 gap-y-1 py-2.5">
              <div className="min-w-0 flex-1 basis-56">
                <p className="break-words text-[14.5px] font-medium text-ink">{x.title}</p>
                <p className="break-words text-[13px] text-ink-2">{x.detail}</p>
              </div>
              {page && <Link href={page.href} className="flex items-center gap-1 text-[13px] font-medium text-accent hover:underline">{page.label} <ArrowRight className="h-3.5 w-3.5" /></Link>}
            </li>
          ); })}
        </ol>
      )}
      {look.steps.length > 0 && (
        <ul aria-label="What was checked" className="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-[12.5px] text-ink-3">
          {look.steps.filter((s) => CHECKED[s.name]).map((s) => (
            <li key={s.name + s.ok} className="flex items-center gap-1">
              {s.ok ? <Check className="h-3.5 w-3.5 text-pos" /> : <CircleAlert className="h-3.5 w-3.5 text-warn" />}{CHECKED[s.name]}{!s.ok && " could not be read"}
            </li>
          ))}
        </ul>
      )}
      {answer && (
        <p className="mt-2 text-[12.5px] text-ink-3">
          {answer.left_out > 0 && `${answer.left_out} ${answer.left_out === 1 ? "part was" : "parts were"} left out, because an amount or date was not in your books. `}
          Written by an AI agent from Sarvam. Every amount shown is in your books. Open the page before you act.
        </p>
      )}
    </>
  );
}
