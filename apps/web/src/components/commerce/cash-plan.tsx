"use client";

import { useQuery } from "@tanstack/react-query";
import { ArrowRight, CircleCheck, TriangleAlert } from "lucide-react";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Badge, Card, CardBody, CardHeader, Skeleton } from "@/components/ui/card";
import { api } from "@/lib/api";
import { cn } from "@/lib/cn";
import { fmtDate, inr, inrCompact } from "@/lib/format";
import { useSession } from "@/lib/session";
import { AskPaymentDialog } from "./promises";

interface PlanEvent { on: string; amount_minor: number; what: string; kind: string; sure: boolean; note: string | null }
interface PlanAction {
  do: "collect" | "delay" | "pay"; title: string; why: string; amount_minor: number; invoice_id: string | null; bill_id: string | null;
  can_link: boolean; closes_gap: boolean;
}
export interface CashPlan {
  as_of: string; until: string; cash_minor: number; days: { on: string; cash_minor: number }[]; lowest_minor: number; lowest_on: string;
  short_on: string | null; gap_minor: number; gap_can_close: boolean; in_minor: number; out_minor: number; late_minor: number;
  events: PlanEvent[]; actions: PlanAction[]; left_out: string[];
}

export function useCashPlan(days = 45) {
  const { can } = useSession();
  return useQuery({ queryKey: ["commerce", "cash-plan", days], queryFn: () => api.get<CashPlan>("/reports/cash-plan", { days }), enabled: can("ledger.read") });
}

/** Nothing in the books that could make a plan. "You have enough" would be a false comfort here. */
export const isEmptyPlan = (plan: CashPlan) => plan.cash_minor === 0 && plan.events.length === 0 && plan.late_minor === 0 && plan.actions.length === 0;

/** The answer in one sentence. */
export function PlanAnswer({ plan }: { plan: CashPlan }) {
  if (isEmptyPlan(plan)) {
    return (
      <div>
        <p className="text-[19px] font-semibold leading-snug text-ink">Nothing to plan yet</p>
        <p className="mt-1 max-w-prose text-[14px] leading-relaxed text-ink-2">
          Add the <Link href="/ledger/close" className="font-medium text-accent hover:underline">money you have today</Link>, then your <Link href="/receivables" className="font-medium text-accent hover:underline">invoices</Link> and <Link href="/payables" className="font-medium text-accent hover:underline">bills</Link>. This page will then show the day your money runs short, if it does.
        </p>
      </div>
    );
  }
  const short = plan.short_on !== null;
  return (
    <div className="flex items-start gap-3">
      {short ? <TriangleAlert className="mt-1 h-5 w-5 shrink-0 text-neg" aria-hidden="true" /> : <CircleCheck className="mt-1 h-5 w-5 shrink-0 text-pos" aria-hidden="true" />}
      <div>
        <p className="text-[19px] font-semibold leading-snug text-ink">
          {short ? `Money runs short on ${fmtDate(plan.short_on!)}` : `You have enough until ${fmtDate(plan.until)}`}
        </p>
        <p className="mt-1 max-w-prose text-[14px] leading-relaxed text-ink-2">
          {short ? <>You need {inr(plan.gap_minor, { paise: false })} more by {fmtDate(plan.lowest_on)}. {plan.gap_can_close ? "The steps marked “Closes the gap” are enough." : plan.actions.length > 0 && "The steps below help, but do not cover all of it."}</>
            : <>The lowest your balance gets is {inr(plan.lowest_minor, { paise: false })}, on {fmtDate(plan.lowest_on)}.</>}
          {plan.cash_minor < 0 && <> Your balance starts below zero. If you had money before your first entry, <Link href="/ledger/close?tab=opening" className="font-medium text-accent hover:underline">add it</Link> and this will change.</>}
          {!short && plan.in_minor > 0 && plan.cash_minor < plan.out_minor && <> This needs customers to pay {inr(plan.in_minor, { paise: false })} on the days shown below.</>}
          {plan.late_minor > 0 && <> {inr(plan.late_minor, { paise: false })} is late from customers and is not counted.</>}
        </p>
      </div>
    </div>
  );
}

export function PlanActions({ plan, limit }: { plan: CashPlan; limit?: number }) {
  const { can } = useSession();
  const [ask, setAsk] = useState<PlanAction | null>(null);
  if (plan.actions.length === 0) return <p className="px-5 py-6 text-sm text-ink-3">Nothing to chase or pay this week.</p>;
  return (
    <>
      <ul className="divide-y divide-line/70">
        {plan.actions.slice(0, limit).map((a) => (
          <li key={a.do + (a.invoice_id ?? a.bill_id ?? a.title)} className="flex flex-wrap items-center gap-x-4 gap-y-2 px-5 py-3">
            <div className="min-w-0 flex-1 basis-56">
              <p className="text-[14.5px] font-medium text-ink">{a.title}</p>
              <p className="text-[13px] text-ink-3">{a.why}</p>
            </div>
            {a.closes_gap && <Badge tone="info">Closes the gap</Badge>}
            {a.do === "collect" && a.can_link && can("commerce.invoices.manage")
              ? <Button size="sm" onClick={() => setAsk(a)}>Send a link</Button>
              : <Link href={a.do === "collect" ? "/receivables" : a.bill_id ? "/payables" : "/compliance"} className="flex items-center gap-1 text-[13px] font-medium text-accent hover:underline">Open <ArrowRight className="h-3.5 w-3.5" /></Link>}
          </li>
        ))}
      </ul>
      {ask?.invoice_id && <AskPaymentDialog invoice={{ id: ask.invoice_id, customer_name: ask.title.replace(/^Ask (.*) for .*$/, "$1"), number: ask.why.split(":")[0] ?? "" }} onClose={() => setAsk(null)} />}
    </>
  );
}

/** The balance at the end of each day. It moves in steps, because money does. */
export function BalanceChart({ plan }: { plan: CashPlan }) {
  const [at, setAt] = useState<number | null>(null);
  const box = useRef<HTMLDivElement>(null);
  const [W, setW] = useState(720); // drawn at its real width, so the words stay readable on a phone
  useEffect(() => {
    const seen = new ResizeObserver(([entry]) => { if (entry && entry.contentRect.width > 0) setW(Math.round(entry.contentRect.width)); });
    if (box.current) seen.observe(box.current);
    return () => seen.disconnect();
  }, []);
  const H = 240, L = 58, R = 14, T = 22, B = 26;
  const values = plan.days.map((d) => d.cash_minor);
  const top = Math.max(0, ...values), low = Math.min(0, plan.lowest_minor, ...values), span = top - low || 1;
  const x = (i: number) => L + (i / Math.max(1, values.length - 1)) * (W - L - R);
  const y = (v: number) => T + ((top - v) / span) * (H - T - B);
  const path = values.map((v, i) => (i ? `H${x(i).toFixed(1)}V${y(v).toFixed(1)}` : `M${x(0)},${y(v).toFixed(1)}`)).join("");
  const lowest = plan.days.findIndex((d) => d.on === plan.lowest_on);
  const shown = at === null ? null : plan.days[at];
  const label = (iso: string) => fmtDate(iso).replace(/\s\d{4}$/, "");
  return (
    <div ref={box} className="relative">
      <svg height={H} viewBox={`0 0 ${W} ${H}`} className="w-full touch-pan-y" role="img" aria-label={`Balance from ${fmtDate(plan.as_of)} to ${fmtDate(plan.until)}. Lowest ${inr(plan.lowest_minor)} on ${fmtDate(plan.lowest_on)}.`}
        onPointerMove={(e) => { const at = e.currentTarget.getBoundingClientRect(); const px = ((e.clientX - at.left) / at.width) * W; setAt(Math.max(0, Math.min(values.length - 1, Math.round(((px - L) / (W - L - R)) * (values.length - 1))))); }}
        onPointerLeave={() => setAt(null)}>
        {[...new Set([top, 0, low])].map((t) => (
          <g key={t}>
            <line x1={L} x2={W - R} y1={y(t)} y2={y(t)} stroke={t === 0 ? "var(--line-strong)" : "var(--line)"} />
            <text x={L - 8} y={y(t) + 4} textAnchor="end" fontSize="11" fill="var(--ink-3)" className="num">{inrCompact(t)}</text>
          </g>
        ))}
        {[0, Math.floor((values.length - 1) / 2), values.length - 1].map((i, n) => <text key={i} x={x(i)} y={H - 6} textAnchor={n === 0 ? "start" : n === 1 ? "middle" : "end"} fontSize="11" fill="var(--ink-3)">{label(plan.days[i]!.on)}</text>)}
        <path d={path} fill="none" stroke="var(--accent)" strokeWidth="2" strokeLinejoin="round" />
        {lowest >= 0 && <circle cx={x(lowest)} cy={y(plan.lowest_minor)} r="4.5" fill={plan.lowest_minor < 0 ? "var(--neg)" : "var(--accent)"} stroke="var(--surface)" strokeWidth="2" />}
        {shown && <><line x1={x(at!)} x2={x(at!)} y1={T} y2={H - B} stroke="var(--ink-3)" /><circle cx={x(at!)} cy={y(shown.cash_minor)} r="4.5" fill="var(--accent)" stroke="var(--surface)" strokeWidth="2" /></>}
      </svg>
      {shown && (
        <div className="pointer-events-none absolute rounded-[10px] border border-line bg-surface px-3 py-2 text-xs shadow-md" style={{ left: x(at!) > W / 2 ? undefined : x(at!) + 12, right: x(at!) > W / 2 ? W - x(at!) + 12 : undefined, top: y(shown.cash_minor) < H / 2 ? y(shown.cash_minor) + 12 : y(shown.cash_minor) - 62 }}>
          <div className="text-ink-3">{fmtDate(shown.on)}</div><div className={cn("num font-semibold", shown.cash_minor < 0 ? "text-neg" : "text-ink")}>{inr(shown.cash_minor, { paise: false })}</div>
        </div>
      )}
    </div>
  );
}

/** Home: the answer and the first three things to do. */
export function CashPlanCard({ title }: { title: string }) {
  const plan = useCashPlan();
  return (
    <Card>
      <CardHeader title={title} action={<Link href="/cash-plan" className="text-[13px] font-medium text-accent hover:underline">See every day</Link>} />
      {plan.isPending ? <CardBody><Skeleton className="h-24 w-full" /></CardBody> : plan.error ? <CardBody><p className="text-sm text-ink-3">Could not load the cash plan.</p></CardBody> : (
        <><CardBody><PlanAnswer plan={plan.data} /></CardBody><div className="border-t border-line"><PlanActions plan={plan.data} limit={3} /></div></>
      )}
    </Card>
  );
}
