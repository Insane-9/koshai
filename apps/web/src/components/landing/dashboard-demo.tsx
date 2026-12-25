"use client";

import { ArrowUp } from "lucide-react";
import { useMemo, useState, type FormEvent, type ReactNode } from "react";
import { DashboardGrid, type DashboardWidget } from "@/components/dashboard/grid";
import { interpretLayout } from "@/lib/dashboard/agent";
import { originalSpec, type DashboardSpec } from "@/lib/dashboard/spec";
import { DEMO_TRIES, DEMO_WIDGETS } from "@/lib/dashboard/demo";

const MONTHS: [string, number, number][] = [["Jul", 7.2, 5.9], ["Aug", 6.4, 6.1], ["Sep", 8.1, 6.6], ["Oct", 9.3, 7.0], ["Nov", 7.7, 8.2], ["Dec", 9.8, 7.4]];
const SPENT: [string, string, number][] = [["Salaries", "₹4,80,000", 100], ["Coffee beans", "₹1,35,000", 28], ["Rent", "₹85,000", 18]];

function Card({ title, children }: { title: string; children: ReactNode }) {
  return <div className="rounded-[14px] border border-line bg-surface p-4 sm:p-5"><p className="text-[13.5px] text-ink-2">{title}</p>{children}</div>;
}
const Figure = ({ value, note, tone = "text-ink" }: { value: string; note: string; tone?: string }) => (
  <><p className={`num mt-1.5 text-[25px] font-semibold tracking-tight ${tone}`}>{value}</p><p className="mt-1 text-[13px] text-ink-3">{note}</p></>
);

function Months({ view }: { view?: string }) {
  if (view === "table") {
    return (
      <table className="num mt-3 w-full text-[13.5px]"><thead><tr className="text-left text-ink-3"><th className="font-normal">Month</th><th className="text-right font-normal">In</th><th className="text-right font-normal">Out</th></tr></thead>
        <tbody>{MONTHS.map(([m, a, b]) => <tr key={m} className="border-t border-line"><td className="py-1">{m}</td><td className="text-right">₹{a.toFixed(1)} L</td><td className="text-right">₹{b.toFixed(1)} L</td></tr>)}</tbody></table>
    );
  }
  const line = (k: 1 | 2) => MONTHS.map((m, i) => `${(i + 0.5) * (100 / 6)},${100 - m[k] * 9.5}`).join(" ");
  return (
    <>
      <p className="mt-1 flex gap-4 text-[12.5px] text-ink-2"><span className="flex items-center gap-1.5"><i className="h-2 w-2 rounded-full bg-pos" />Money in</span><span className="flex items-center gap-1.5"><i className="h-2 w-2 rounded-full bg-accent" />Money out</span></p>
      <div role="img" aria-label="Money in and money out for six months. December: ₹9.8 lakh in, ₹7.4 lakh out." className="mt-3">
        <div className="relative h-[130px] border-b border-line-strong">
          {view === "lines" ? (
            <svg viewBox="0 0 100 100" preserveAspectRatio="none" className="absolute inset-0 h-full w-full" fill="none" strokeWidth="2">
              <polyline points={line(1)} vectorEffect="non-scaling-stroke" className="stroke-pos" /><polyline points={line(2)} vectorEffect="non-scaling-stroke" className="stroke-accent" />
            </svg>
          ) : <div className="flex h-full items-end">{MONTHS.map(([m, a, b]) => <div key={m} className="flex h-full flex-1 items-end justify-center gap-0.5"><i className="w-3 rounded-t-[3px] bg-pos sm:w-4" style={{ height: `${a * 9.5}%` }} /><i className="w-3 rounded-t-[3px] bg-accent sm:w-4" style={{ height: `${b * 9.5}%` }} /></div>)}</div>}
        </div>
        <div className="flex text-[12px] text-ink-3">{MONTHS.map(([m]) => <span key={m} className="flex-1 pt-1 text-center">{m}</span>)}</div>
      </div>
    </>
  );
}

const DRAW: Record<string, DashboardWidget["render"]> = {
  cash: ({ title }) => <Card title={title}><Figure value="₹6,40,000" note="Two accounts" /></Card>,
  spend: ({ title }) => <Card title={title}><Figure value="₹7,40,000" note="December so far" /></Card>,
  tax: ({ title }) => <Card title={title}><Figure value="₹10,00,000" note="GST, due on the 20th" tone="text-neg" /></Card>,
  late: ({ title }) => <Card title={title}><Figure value="₹4,20,000" note="Meridian Cafés, 18 days" /></Card>,
  chart: ({ title, view }) => <Card title={title}><Months view={view} /></Card>,
  expenses: ({ title }) => (
    <Card title={title}><ul className="mt-3 space-y-3">{SPENT.map(([name, amount, share]) => (
      <li key={name} className="text-[13.5px]"><span className="flex justify-between gap-3"><span>{name}</span><span className="num">{amount}</span></span><i className="mt-1.5 block h-1 rounded-full bg-ink-3" style={{ width: `${share}%` }} /></li>
    ))}</ul></Card>
  ),
};

/** The app's own layout engine on invented figures. It runs in the browser: nothing typed here is sent anywhere. */
export function DashboardDemo() {
  const widgets = useMemo<DashboardWidget[]>(() => DEMO_WIDGETS.map((w) => ({ ...w, render: DRAW[w.id] ?? (() => null) })), []);
  const [past, setPast] = useState<DashboardSpec[]>(() => [originalSpec(DEMO_WIDGETS)]);
  const [text, setText] = useState("");
  const [answer, setAnswer] = useState("");
  const spec = past.at(-1)!;

  const ask = (said: string) => {
    if (!said.trim()) return;
    const reply = interpretLayout(said, spec, DEMO_WIDGETS);
    if (reply.outcome === "changed") setPast((all) => [...all, reply.spec]);
    if (reply.outcome === "undo" || reply.outcome === "discard") setPast((all) => (all.length > 1 ? all.slice(0, -1) : all));
    setAnswer(reply.message.replace(/^Here's the preview\. /, "") || "In the app, this would be saved as your own version.");
    setText("");
  };
  const submit = (e: FormEvent) => { e.preventDefault(); ask(text); };

  return (
    <div className="mt-8">
      <form onSubmit={submit} className="flex items-center gap-2 rounded-[14px] border border-line-strong bg-surface p-1.5 pl-4 focus-within:border-ink">
        <input value={text} onChange={(e) => setText(e.target.value)} maxLength={160} aria-label="Tell the dashboard what to change" placeholder="Put tax first" autoComplete="off" className="h-11 min-w-0 flex-1 bg-transparent text-[16px] text-ink outline-none placeholder:text-ink-3" />
        <button type="submit" aria-label="Change the dashboard" className="grid h-11 w-11 shrink-0 place-items-center rounded-[10px] bg-ink text-ink-inverse hover:bg-ink-2"><ArrowUp className="h-5 w-5" /></button>
      </form>
      <div className="mt-3 flex flex-wrap gap-2">
        {DEMO_TRIES.map((said) => <button key={said} type="button" onClick={() => ask(said)} className="h-10 rounded-full border border-line-strong bg-surface px-4 text-[14px] text-ink hover:border-ink">{said}</button>)}
      </div>
      <p aria-live="polite" className="mb-4 mt-4 min-h-[44px] text-[14.5px] leading-snug text-ink-2">{answer}</p>
      <DashboardGrid spec={spec} widgets={widgets} />
      <p className="mt-4 text-[13px] text-ink-3">An invented company. In the app you can keep several versions and switch between them.</p>
    </div>
  );
}
