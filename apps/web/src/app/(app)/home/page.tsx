"use client";

import { useQuery } from "@tanstack/react-query";
import { ArrowRight, Bot, CalendarClock, Check, Inbox, ListChecks, Mic, PenLine, ShieldAlert, ShieldCheck, Users } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";
import { LookInto } from "@/components/assistant/look-into";
import { CashPlanCard } from "@/components/commerce/cash-plan";
import { Dashboard } from "@/components/dashboard/dashboard";
import type { DashboardWidget } from "@/components/dashboard/grid";
import { DemoTries } from "@/components/shell/demo";
import { Button } from "@/components/ui/button";
import { Badge, Card, CardBody, CardHeader, Skeleton } from "@/components/ui/card";
import { BarList, TrendChart } from "@/components/ui/charts";
import { Page, StatCard } from "@/components/ui/page";
import { Tooltip } from "@/components/ui/tooltip";
import { useCapture } from "@/components/voice/capture-context";
import { api, type Page as Paged } from "@/lib/api";
import { cn } from "@/lib/cn";
import { fmtDate, fmtMonth, fyLabel, inr, inrCompact, todayIST } from "@/lib/format";
import { useSession } from "@/lib/session";

interface TrendMonth { month: string; revenue_minor: number; other_income_minor?: number; total_expense_minor: number; cash_closing_minor: number }
interface Dashboard {
  as_of: string;
  cash: { total_minor: number; accounts: { name: string; code: string; amount_minor?: number; balance_minor?: number }[] };
  month_to_date: { income_minor: number; expense_minor: number; net_profit_minor: number; revenue_minor: number };
  fiscal_year_to_date: { income_minor: number; expense_minor: number; net_profit_minor: number; revenue_minor: number };
  burn: { gross_burn_minor: number; cash_in_minor: number; net_burn_minor: number; method?: string };
  /** `months` is a decimal string (exact, never a float on the wire); null when not burning cash. */
  runway: { months: string | number | null; status: string };
  trend: TrendMonth[];
  top_expenses: { account_id: string; name: string; fytd_minor: number; mtd_minor: number }[];
  receivables: { total_minor: number };
  payables: { total_minor: number };
  approvals: { pending_for_you: number };
  proposals: { unposted: number };
  chain: { ok?: boolean; checked?: number } | null;
  checks: { cash_matches_ledger: boolean };
}
interface RedFlag { severity: string; code: string; title: string; detail?: string }
interface DueItem { key?: string; id?: string; title: string; authority?: string; due_date: string; verification_status?: string }

function greeting(): string {
  const hour = Number(new Intl.DateTimeFormat("en-IN", { hour: "numeric", hour12: false, timeZone: "Asia/Kolkata" }).format(new Date()));
  return hour < 12 ? "Good morning" : hour < 17 ? "Good afternoon" : "Good evening";
}

function TodoRow({ icon, label, count, href, tone = "accent" }: { icon: ReactNode; label: string; count: number; href: string; tone?: "accent" | "neutral" }) {
  return (
    <Link href={href} className="group flex items-center gap-3 rounded-[10px] px-3 py-2.5 hover:bg-surface-2">
      <span className={cn("flex h-8 w-8 items-center justify-center rounded-full", count > 0 && tone === "accent" ? "bg-accent-soft text-accent" : "bg-surface-2 text-ink-3")}>{icon}</span>
      <span className="flex-1 text-[13.5px] text-ink">{label}</span>
      <span className={cn("num text-sm font-medium", count > 0 ? "text-ink" : "text-ink-3")}>{count}</span>
      <ArrowRight className="h-3.5 w-3.5 text-ink-3 opacity-0 transition-opacity group-hover:opacity-100" />
    </Link>
  );
}

function GettingStarted({ steps }: { steps: { done: boolean; title: string; body: string; action: ReactNode }[] }) {
  return (
    <Card className="overflow-hidden">
      <CardHeader title="Three steps to books that keep themselves" description="You can skip any of these and come back later." />
      <ol className="divide-y divide-line/70 border-t border-line">
        {steps.map((step, i) => (
          <li key={step.title} className="flex flex-wrap items-center gap-4 px-5 py-4">
            <span className={cn("num flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-xs font-medium", step.done ? "bg-pos text-white" : "border border-line-strong text-ink-2")}>
              {step.done ? <Check className="h-3.5 w-3.5" strokeWidth={3} /> : i + 1}
            </span>
            <div className="min-w-0 flex-1">
              <div className={cn("text-sm font-medium", step.done ? "text-ink-3 line-through" : "text-ink")}>{step.title}</div>
              <p className="text-[13px] text-ink-3">{step.body}</p>
            </div>
            {!step.done && step.action}
          </li>
        ))}
      </ol>
    </Card>
  );
}

/** The same twelve months as the chart, for people who prefer figures. */
function TrendTable({ months }: { months: TrendMonth[] }) {
  return (
    <div className="max-h-72 overflow-auto">
      <table className="w-full text-[13px]">
        <thead><tr className="text-left text-xs text-ink-3"><th className="py-1.5 font-medium">Month</th><th className="py-1.5 text-right font-medium">Income</th><th className="py-1.5 text-right font-medium">Spend</th><th className="py-1.5 text-right font-medium">Cash</th></tr></thead>
        <tbody className="divide-y divide-line/70">
          {months.map((m) => (
            <tr key={m.month}><td className="py-1.5 text-ink">{fmtMonth(m.month)}</td><td className="num py-1.5 text-right">{inr(m.revenue_minor + (m.other_income_minor ?? 0), { paise: false })}</td><td className="num py-1.5 text-right">{inr(m.total_expense_minor, { paise: false })}</td><td className="num py-1.5 text-right">{inr(m.cash_closing_minor, { paise: false })}</td></tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export default function HomePage() {
  const { session, can } = useSession();
  const capture = useCapture();
  const today = todayIST();
  const firstName = session?.user.full_name.split(" ")[0] ?? "";
  const solo = session?.workspace?.mode !== "team";

  const dash = useQuery({ queryKey: ["dashboard"], queryFn: () => api.get<Dashboard>("/reports/dashboard"), enabled: can("ledger.read"), refetchInterval: 120_000 });
  const drafts = useQuery({ queryKey: ["badge", "drafts"], queryFn: () => api.get<Paged<unknown>>("/capture/drafts", { status: "draft", limit: 1 }), enabled: can("capture.read"), retry: false });
  const flags = useQuery({ queryKey: ["home", "red-flags"], queryFn: () => api.get<{ items: RedFlag[] }>("/copilot/red-flags"), enabled: can("copilot.ask"), retry: false, staleTime: 300_000 });
  const calendar = useQuery({ queryKey: ["home", "calendar"], queryFn: () => api.get<Paged<DueItem>>("/copilot/calendar"), enabled: can("copilot.ask"), retry: false, staleTime: 300_000 });

  const d = dash.data;
  const hasActivity = Boolean(d && (d.trend.some((m) => m.revenue_minor || m.total_expense_minor) || d.cash.total_minor !== 0));
  const draftCount = drafts.data?.total ?? drafts.data?.items.length ?? 0;
  const upcoming = (calendar.data?.items ?? []).filter((i) => i.due_date >= today).sort((a, b) => a.due_date.localeCompare(b.due_date)).slice(0, 8);
  const serious = (flags.data?.items ?? []).filter((f) => ["critical", "high", "medium"].includes(f.severity)).slice(0, 8);
  const runwayMonths = d?.runway.months === null || d?.runway.months === undefined ? null : Number(d.runway.months);
  /** Books without one entry: a row of zeros, or "not burning", would read as news about the business. */
  const blank = d?.runway.status === "nothing_recorded";
  const belowZero = Boolean(d && !blank && d.cash.total_minor < 0); // nearly always: nobody told the books what was there at the start
  const nothingYet = "Nothing recorded yet";
  const runwayText = !d ? "—" : d.runway.status === "out_of_cash" ? "Out of cash" : runwayMonths === null || !Number.isFinite(runwayMonths) ? "Not burning" : runwayMonths >= 36 ? "36+ months" : `${runwayMonths.toFixed(1)} months`;
  const runwayTone = !d ? "pos" : d.runway.status === "out_of_cash" ? "neg" : runwayMonths === null ? "pos" : runwayMonths < 6 ? "neg" : runwayMonths < 12 ? "warn" : "pos";

  const books = can("ledger.read");
  const advice = can("copilot.ask");
  const starting = books && !dash.isPending && !hasActivity;
  const widgets: DashboardWidget[] = [
    { id: "cash", title: "Cash and bank today", aliases: ["cash and bank", "cash balance", "bank balance", "cash", "hero", "greeting", "runway"], size: "full", minSize: "wide", render: ({ title }) => (
      <section className="grain relative overflow-hidden rounded-[20px] border border-line bg-surface p-6 shadow-sm sm:p-8">
        <div className="ledger-rule pointer-events-none absolute inset-0 opacity-60" aria-hidden="true" />
        <div className="relative flex flex-wrap items-end justify-between gap-6">
          <div className="min-w-0">
            <p className="eyebrow">{session?.workspace?.name} · {fyLabel(today)}</p>
            <h1 className="display mt-1 text-[32px] leading-tight text-ink sm:text-[38px]">{greeting()}, {firstName}</h1>
            <div className="mt-5">
              <div className="text-[13px] text-ink-3">{title}</div>
              {dash.isPending && can("ledger.read") ? <Skeleton className="mt-2 h-12 w-64" /> : (
                blank ? (
                  <>
                    <div className="display mt-1 text-[30px] leading-tight text-ink sm:text-[36px]">{nothingYet}</div>
                    <p className="mt-1.5 max-w-md text-[13.5px] text-ink-3">Tell Mira what you spent or earned, or bring in your opening balances. Your figures will appear here.</p>
                  </>
                ) : <div className="display num mt-1 text-[52px] leading-none text-ink sm:text-[64px]">{d ? inr(d.cash.total_minor, { paise: false }) : "—"}</div>
              )}
              {belowZero && <p className="mt-2 max-w-md text-[13.5px] text-ink-2">Below zero, because more went out than KoshAI knows you had. <Link href="/ledger/close?tab=opening" className="font-medium text-accent hover:underline">Add the money you started with</Link>.</p>}
              <div className="mt-3 flex flex-wrap items-center gap-2">
                {d && !blank && !belowZero && <Badge tone={runwayTone} dot>Runway: {runwayText}</Badge>}
                {d?.chain && !blank && (
                  <Tooltip content="Every ledger entry is sealed into a SHA-256 chain. This is the result of the latest verification.">
                    <span><Badge tone={d.chain.ok === false ? "neg" : "neutral"}>{d.chain.ok === false ? <ShieldAlert className="h-3 w-3" /> : <ShieldCheck className="h-3 w-3 text-pos" />} {d.chain.ok === false ? "Ledger integrity alert" : "Ledger verified"}</Badge></span>
                  </Tooltip>
                )}
                <Badge tone="neutral">{solo ? "Solo mode" : "Team mode"}</Badge>
              </div>
            </div>
          </div>
          {can("capture.create") && (
            <button type="button" onClick={() => capture.open()} className="group flex items-center gap-4 rounded-[18px] border border-accent-line bg-accent-soft/70 px-5 py-4 text-left transition-shadow hover:shadow-md">
              <span className="flex h-14 w-14 shrink-0 items-center justify-center rounded-full text-white shadow-md transition-transform group-hover:scale-105" style={{ background: "radial-gradient(circle at 32% 28%, #ffb27d 0%, var(--accent) 45%, #a83c05 100%)" }}>
                <Mic className="h-6 w-6" />
              </span>
              <span>
                <span className="block text-[15px] font-semibold text-ink">Say what happened</span>
                <span className="block text-[13px] text-ink-2">“Paid 2,000 cash for petrol”</span>
                <span className="mt-1 block text-xs text-ink-3"><span className="pointer-coarse:hidden">Hold Space anywhere to talk</span><span className="pointer-fine:hidden">Or say “Hey Mira”</span></span>
              </span>
            </button>
          )}
        </div>
      </section>
    ) },
    { id: "look", title: "Look into it", aliases: ["look into it", "agent", "what needs me today", "ask the agent"], size: "full", minSize: "half", render: ({ title }) => <LookInto title={title} solo={solo} /> },
    { id: "cash-plan", title: "Will your money last?", aliases: ["cash plan", "enough money", "what to do today"], size: "full", minSize: "half", render: ({ title }) => books && hasActivity && <CashPlanCard title={title} /> },
    { id: "revenue", title: "Revenue this month", aliases: ["revenue", "income this month", "sales", "kamai"], size: "quarter", render: ({ title }) => books && (
      <StatCard label={title} value={d && !blank ? inrCompact(d.month_to_date.revenue_minor) : "—"} hint={blank ? nothingYet : d ? `${inrCompact(d.fiscal_year_to_date.revenue_minor)} this financial year` : undefined} href="/reports/profit-loss" />
    ) },
    { id: "spend", title: "Spend this month", aliases: ["spend", "spending", "monthly spend", "kharcha"], size: "quarter", render: ({ title }) => books && (
      <StatCard label={title} value={d && !blank ? inrCompact(d.month_to_date.expense_minor) : "—"} hint={blank ? nothingYet : d ? `${inrCompact(d.fiscal_year_to_date.expense_minor)} this financial year` : undefined} href="/reports/profit-loss" />
    ) },
    { id: "burn", title: "Net burn / month", aliases: ["net burn", "burn", "burn rate"], size: "quarter", render: ({ title }) => books && (
      <StatCard label={title} value={d && !blank ? (d.burn.net_burn_minor > 0 ? inrCompact(d.burn.net_burn_minor) : d.burn.net_burn_minor < 0 ? "Cash positive" : inrCompact(0)) : "—"} hint={blank ? nothingYet : "Trailing average of cash out less cash in"} href="/reports" />
    ) },
    { id: "owed", title: "Owed to you / by you", aliases: ["receivables and payables", "receivables", "payables", "dues", "owed", "udhaar"], size: "quarter", render: ({ title }) => books && (
      <StatCard label={title} value={d && !blank ? `${inrCompact(d.receivables.total_minor)} / ${inrCompact(d.payables.total_minor)}` : "—"} hint={blank ? nothingYet : "Receivables and payables in the ledger"} href="/receivables" />
    ) },
    { id: "trend", title: "Money in, money out", aliases: ["money in money out", "money in and money out", "cash flow chart", "cash flow", "trend", "income and spend", "big chart", "chart", "graph"], size: "wide", minSize: "half", views: ["bars", "lines", "table"], render: ({ title, view }) => !books ? null : starting ? (
      <GettingStarted steps={[
              { done: false, title: "Capture your first transaction", body: "Speak or type it. You review a draft; nothing posts on its own.",
                action: <Button variant="accent" size="sm" icon={<Mic className="h-3.5 w-3.5" />} onClick={() => capture.open()}>Capture</Button> },
              { done: false, title: "Bring in opening balances", body: "Start from where your last books ended so reports are right from day one.",
                action: <Link href="/ledger/close"><Button size="sm" icon={<PenLine className="h-3.5 w-3.5" />}>Opening balances</Button></Link> },
              { done: !solo, title: "Invite your accountant or co-founder", body: "Adding a second approver switches on maker-checker control automatically.",
                action: <Link href="/org?tab=people"><Button size="sm" icon={<Users className="h-3.5 w-3.5" />}>Invite</Button></Link> },
            ]} />
    ) : (
      <Card>
              <CardHeader title={title} description="Last 12 months, from posted entries" action={<Link href="/reports" className="text-[13px] font-medium text-accent hover:underline">All reports</Link>} />
              <CardBody>
                {dash.isPending ? <Skeleton className="h-56 w-full" /> : dash.error ? <p className="py-10 text-center text-sm text-ink-3">Could not load the dashboard.</p> : view === "table" ? <TrendTable months={d?.trend ?? []} /> : (
                  <TrendChart
                    data={(d?.trend ?? []).map((m) => ({ label: fmtMonth(m.month), values: { revenue: m.revenue_minor + (m.other_income_minor ?? 0), expense: m.total_expense_minor, cash: m.cash_closing_minor } }))}
                    series={[{ key: "revenue", label: "Income", color: "var(--pos)", kind: view === "lines" ? "line" : "bar" }, { key: "expense", label: "Spend", color: "var(--ink-3)", kind: view === "lines" ? "line" : "bar" }, { key: "cash", label: "Cash", color: "var(--accent)", kind: "line" }]}
                  />
                )}
              </CardBody>
            </Card>
    ) },
    { id: "needs", title: "Needs you", aliases: ["to do", "todo", "to-do list", "tasks", "pending", "approvals"], size: "third", render: ({ title }) => (
      <Card>
            <CardHeader title={title} />
            <div className="px-2 pb-2">
              {can("capture.read") && <TodoRow icon={<Inbox className="h-4 w-4" />} label="Captures to review" count={draftCount} href="/capture" />}
              {can("approvals.read") && <TodoRow icon={<ListChecks className="h-4 w-4" />} label="Approvals waiting on you" count={d?.approvals.pending_for_you ?? 0} href="/approvals" />}
              {can("ledger.read") && <TodoRow icon={<PenLine className="h-4 w-4" />} label="Entries awaiting approval" count={d?.proposals.unposted ?? 0} href="/approvals?tab=all" tone="neutral" />}
            </div>
          </Card>
    ) },
    { id: "top-expenses", title: "Where the money went", aliases: ["top expenses", "biggest expenses", "largest expenses", "expense breakdown", "expenses"], size: "wide", minSize: "third", count: { min: 3, max: 10, initial: 6 }, render: ({ title, count }) => d && d.top_expenses.length > 0 && (
      <Card>
              <CardHeader title={title} description={`Largest expense accounts, ${fyLabel(today)} to date`} />
              <CardBody><BarList items={d.top_expenses.slice(0, count).map((e) => ({ label: e.name, value: e.fytd_minor }))} /></CardBody>
            </Card>
    ) },
    { id: "upcoming", title: "Coming up", aliases: ["upcoming dates", "upcoming", "due dates", "deadlines", "statutory dates", "compliance calendar", "calendar"], size: "third", count: { min: 2, max: 8, initial: 4 }, render: ({ title, count }) => advice && (
      <Card>
              <CardHeader title={title} description="Statutory dates for your entity" action={<Link href="/compliance" className="text-[13px] font-medium text-accent hover:underline">Calendar</Link>} />
              <ul className="divide-y divide-line/70 border-t border-line">
                {calendar.isPending && <li className="p-4"><Skeleton className="h-10 w-full" /></li>}
                {!calendar.isPending && upcoming.length === 0 && <li className="px-5 py-6 text-center text-[13px] text-ink-3">Nothing due soon.</li>}
                {upcoming.slice(0, count).map((item) => (
                  <li key={(item.key ?? item.id ?? item.title) + item.due_date} className="flex items-start gap-3 px-5 py-3">
                    <CalendarClock className="mt-0.5 h-4 w-4 shrink-0 text-ink-3" />
                    <div className="min-w-0 flex-1">
                      <div className="truncate text-[13.5px] text-ink">{item.title}</div>
                      <div className="text-xs text-ink-3">{fmtDate(item.due_date)}{item.authority ? ` · ${item.authority}` : ""}</div>
                    </div>
                    {item.verification_status && item.verification_status !== "verified" && (
                      <Tooltip content="This date comes from a rule that has not been verified by a professional yet. Confirm with your CA."><span><Badge tone="warn">Unverified</Badge></span></Tooltip>
                    )}
                  </li>
                ))}
              </ul>
            </Card>
    ) },
    { id: "red-flags", title: "Worth a look", aliases: ["red flags", "flags", "warnings", "pre-audit scan"], size: "third", count: { min: 2, max: 8, initial: 4 }, render: ({ title, count }) => advice && serious.length > 0 && (
      <Card>
              <CardHeader title={title} description="From the pre-audit scan" action={<Link href="/compliance?tab=red-flags" className="text-[13px] font-medium text-accent hover:underline">All</Link>} />
              <ul className="divide-y divide-line/70 border-t border-line">
                {serious.slice(0, count).map((flag) => (
                  <li key={flag.code + flag.title} className="flex items-start gap-3 px-5 py-3">
                    <ShieldAlert className={cn("mt-0.5 h-4 w-4 shrink-0", flag.severity === "medium" ? "text-warn" : "text-neg")} />
                    <div className="min-w-0"><div className="text-[13.5px] text-ink">{flag.title}</div>{flag.detail && <div className="line-clamp-2 text-xs text-ink-3">{flag.detail}</div>}</div>
                  </li>
                ))}
              </ul>
            </Card>
    ) },
    { id: "copilot", title: "Ask the CA Copilot", aliases: ["ca copilot", "copilot", "ask mira", "mira", "assistant"], size: "third", render: ({ title }) => advice && (
      <Link href="/copilot" className="flex items-start gap-3 rounded-[14px] border border-line bg-surface p-4 shadow-sm hover:shadow-md">
              <span className="flex h-9 w-9 items-center justify-center rounded-full bg-accent-soft text-accent"><Bot className="h-4.5 w-4.5" /></span>
              <span className="min-w-0 flex-1"><span className="block text-sm font-medium text-ink">{title}</span><span className="block text-[12.5px] text-ink-3">Answers grounded in your books and cited rules.</span></span>
              <ArrowRight className="h-4 w-4 text-ink-3" />
            </Link>
    ) },
  ];

  return <Page wide><DemoTries /><Dashboard id="home" name="Home" widgets={widgets} /></Page>;
}
