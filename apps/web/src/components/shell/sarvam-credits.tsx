"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ExternalLink } from "lucide-react";
import { useId, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Badge, Card, CardBody, CardHeader } from "@/components/ui/card";
import { Input, MoneyInput, Select } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/overlay";
import { api } from "@/lib/api";
import { cn } from "@/lib/cn";
import { useSession } from "@/lib/session";

interface Credits {
  credit_micro: number | null; spent_micro: number; stop_at_micro: number | null; stop_percent: number; spent_before_micro: number; paused: boolean; editable: boolean; balance_set_at: string | null;
  model: string; models: { id: string; name: string; note: string; input_inr: string; output_inr: string }[];
  items: { capability: string; calls: number; cost_micro: number }[];
  who?: { demo_micro: number; account_micro: number }; // missing for a moment while a new version goes live
}
export const SPENT_ON: Record<string, string> = {
  speak: "Speaking replies", transcribe: "Understanding speech", transcribe_stream: "Live speech", chat: "Answers and layouts", decide: "Quick decisions",
  embed: "Searching the law library", parse_document: "Reading documents", extract_document: "Extracting bills",
  talk: "Calls with customers", look: "Questions looked into", dub: "Voice notes in other languages", translate: "Translating", dictate: "Whole-day recordings",
};
/** Micro-rupees as rupees. Small amounts keep more digits, so a call that costs a paisa still shows. */
const rupees = (micro: number) => {
  const value = micro / 1_000_000;
  return `₹${value.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: value > 0 && value < 0.1 ? 4 : 2 })}`;
};

const PAGE = "https://indus.sarvam.ai/token-factory/billing";

/** Sarvam cannot be asked for the balance, so after a top-up the person copies it here. */
function TypeBalance() {
  const queries = useQueryClient();
  const [open, setOpen] = useState(false);
  const id = useId();
  const [paise, setPaise] = useState<number | null>(null);
  const save = useMutation({
    mutationFn: (value: number) => api.put("/assistant/credits", { balance_micro: value * 10_000 }),
    onSuccess: () => { void queries.invalidateQueries({ queryKey: ["sarvam-credits"] }); toast.success("Balance updated"); setOpen(false); setPaise(null); },
    onError: (err) => toast.error(err instanceof Error ? err.message : "The balance could not be saved."),
  });
  if (!open) return <button type="button" onClick={() => setOpen(true)} className="mt-2.5 text-[12.5px] font-medium text-accent hover:underline">Added credits? Update the balance</button>;
  return (
    <form className="mt-3 rounded-[10px] border border-line bg-surface-2/40 p-3" onSubmit={(e) => { e.preventDefault(); if (paise !== null) save.mutate(paise); }}>
      <label htmlFor={id} className="text-[12.5px] font-medium text-ink">Credits left now</label>
      <div className="mt-1.5 flex gap-2">
        <div className="min-w-0 flex-1"><MoneyInput id={id} value={paise} onValueChange={setPaise} autoFocus /></div>
        <Button type="submit" variant="primary" disabled={paise === null} loading={save.isPending}>Save</Button>
      </div>
      <p className="mt-1.5 text-[12px] text-ink-3">Copy “Credits left” from <a href={PAGE} target="_blank" rel="noreferrer" className="font-medium text-accent hover:underline">Sarvam’s billing page</a>.</p>
    </form>
  );
}

/** The share of the credits at which KoshAI stops calling Sarvam. */
function StopAt({ percent }: { percent: number }) {
  const queries = useQueryClient();
  const id = useId();
  const [typed, setTyped] = useState<string | null>(null);
  const value = Number(typed);
  const valid = typed !== null && Number.isInteger(value) && value >= 1 && value <= 100;
  const save = useMutation({
    mutationFn: (stop_percent: number) => api.put("/assistant/credits", { stop_percent }),
    onSuccess: async () => { await queries.invalidateQueries({ queryKey: ["sarvam-credits"] }); toast.success("Limit updated"); setTyped(null); },
    onError: (err) => toast.error(err instanceof Error ? err.message : "The limit could not be saved."),
  });
  return (
    <form className="mt-3 border-t border-line pt-3" onSubmit={(e) => { e.preventDefault(); if (valid) save.mutate(value); }}>
      <div className="flex items-center gap-2">
        <label htmlFor={id} className="flex-1 text-[12.5px] font-medium text-ink">Stop at % spent</label>
        <Input id={id} type="number" inputMode="numeric" min={1} max={100} step={1} className="num w-20" value={typed ?? percent} onChange={(e) => setTyped(e.target.value)} />
        {typed !== null && typed !== String(percent) && <Button type="submit" variant="primary" disabled={!valid} loading={save.isPending}>Save</Button>}
      </div>
      {typed !== null && !valid && <p className="mt-1.5 text-[12px] text-neg">Enter a whole number from 1 to 100.</p>}
      {valid && value > 95 && <p className="mt-1.5 text-[12px] text-ink-3">Our count is an estimate, so credits may run out before this.</p>}
    </form>
  );
}

/** Which model writes this workspace's answers. */
export function ModelChoice() {
  const queries = useQueryClient();
  const { data } = useQuery({ queryKey: ["sarvam-credits"], queryFn: () => api.get<Pick<Credits, "model" | "models">>("/assistant/credits"), retry: false });
  const choose = useMutation({
    mutationFn: (model: string) => api.put("/assistant/model", { model }),
    onSuccess: () => queries.invalidateQueries({ queryKey: ["sarvam-credits"] }),
    onError: (err) => toast.error(err instanceof Error ? err.message : "The model could not be changed."),
  });
  if (!data) return null;
  const model = data.models.find((m) => m.id === (choose.isPending ? choose.variables : data.model));
  return (
    <div className="mt-3 border-t border-line pt-3">
      <label htmlFor="chat-model" className="text-[12.5px] font-medium text-ink">Model for written answers</label>
      <Select id="chat-model" className="mt-1.5" value={model?.id} disabled={choose.isPending} onChange={(e) => choose.mutate(e.target.value)}>
        {data.models.map((m) => <option key={m.id} value={m.id}>{m.name}</option>)}
      </Select>
      {model && <p className="mt-1.5 text-[12px] leading-relaxed text-ink-3">{model.note} ₹{model.input_inr} in, ₹{model.output_inr} out per 10 lakh tokens. Used by this workspace only; speech is separate.</p>}
    </div>
  );
}

/** Everyone is paid from the one balance; this shows it. */
const Who = ({ who }: { who: Credits["who"] }) => who && (
  <p className="mt-2 text-[12.5px] text-ink-3">Everyone’s use comes off this: accounts <span className="num text-ink-2">{rupees(who.account_micro)}</span>, demo visitors <span className="num text-ink-2">{rupees(who.demo_micro)}</span> so far.</p>
);

/** The same balance and limit, on the admin page. */
export function SarvamBalance() {
  const { data } = useQuery({ queryKey: ["sarvam-credits"], queryFn: () => api.get<Credits>("/assistant/credits"), refetchInterval: 15_000, retry: false });
  if (!data?.editable || data.credit_micro === null) return null;
  return (
    <Card>
      <CardHeader title="Sarvam balance" description="What everyone’s credits are paid from. Sarvam cannot be asked for it, so type it here after a top-up." />
      <CardBody>
        <p className="text-[13.5px] text-ink-2"><span className="num font-medium text-ink">About {rupees(Math.max(0, data.credit_micro - data.spent_micro))}</span> left of {rupees(data.credit_micro)}</p>
        <Who who={data.who} />
        <p className="mt-1 text-[12.5px] text-ink-3">A copy of KoshAI on your own computer uses the same key but counts for itself, so type the balance again after testing there.</p>
        <div className="max-w-sm"><TypeBalance /><StopAt percent={data.stop_percent} /></div>
      </CardBody>
    </Card>
  );
}

/** For whoever runs the server: estimated Sarvam credits left for everyone. Sarvam has no way to ask for the real balance, so this says "about". */
export function SarvamCredits() {
  const { session, can } = useSession();
  const on = session?.ai_provider === "sarvam" && session.is_operator && can("org.manage");
  const { data } = useQuery({ queryKey: ["sarvam-credits"], queryFn: () => api.get<Credits>("/assistant/credits"), enabled: on, refetchInterval: 15_000, retry: false });
  if (!on || !data || data.credit_micro === null || data.credit_micro === undefined) return null;
  const left = Math.max(0, data.credit_micro - data.spent_micro);
  const used = data.credit_micro ? Math.min(100, (data.spent_micro / data.credit_micro) * 100) : 100;
  const tone = data.paused ? "neg" : used >= 60 ? "warn" : "neutral";
  return (
    <Popover>
      <PopoverTrigger asChild>
        <button type="button" className="shrink-0 rounded-full sm:mr-1" aria-label={`Sarvam credits: about ${rupees(left)} left`}>
          <Badge tone={tone} className="num"><span className="max-sm:hidden">{data.paused ? "Sarvam paused" : `Sarvam ${rupees(left)}`}</span><span className="sm:hidden">{data.paused ? "Paused" : `₹${Math.round(left / 1_000_000).toLocaleString("en-IN")}`}</span></Badge>
        </button>
      </PopoverTrigger>
      <PopoverContent className="max-h-[calc(100dvh-5rem)] w-[min(320px,calc(100vw-1rem))] overflow-y-auto p-4">
        <p className="text-[13px] font-semibold text-ink">Sarvam credits</p>
        <p className="mt-1 text-[13px] text-ink-2"><span className="num font-medium text-ink">About {rupees(left)}</span> left of {rupees(data.credit_micro)}</p>
        <div className="mt-2.5 h-1.5 overflow-hidden rounded-full bg-surface-3" role="img" aria-label={`${Math.round(used)}% used`}>
          <div className={cn("h-full rounded-full transition-[width] duration-500", data.paused ? "bg-neg" : used >= 60 ? "bg-warn" : "bg-pos")} style={{ width: `${Math.max(used, 1)}%` }} />
        </div>
        <Who who={data.who} />
        {data.editable && <TypeBalance />}
        <ul className="mt-3 space-y-1.5 border-t border-line pt-3 text-[12.5px]">
          {data.balance_set_at && data.items.length > 0 && <li className="text-ink-3">Everything counted so far</li>}
          {data.items.map((i) => (
            <li key={i.capability} className="flex justify-between gap-3 text-ink-2"><span>{SPENT_ON[i.capability] ?? i.capability} <span className="text-ink-3">× {i.calls}</span></span><span className="num text-ink">{rupees(i.cost_micro)}</span></li>
          ))}
          {data.spent_before_micro > 0 && <li className="flex justify-between gap-3 text-ink-2"><span>Used before</span><span className="num text-ink">{rupees(data.spent_before_micro)}</span></li>}
          {data.items.length === 0 && data.spent_before_micro === 0 && <li className="text-ink-3">Nothing spent yet.</li>}
        </ul>
        {can("org.manage") && <ModelChoice />}
        {data.editable && <StopAt percent={data.stop_percent} />}
        <p className="mt-3 border-t border-line pt-3 text-[12px] leading-relaxed text-ink-3">
          {data.paused ? "The spending limit is reached, so KoshAI has gone back to typed entry and built-in rules."
            : data.stop_at_micro !== null && `KoshAI stops using Sarvam at ${data.stop_percent}% (${rupees(data.stop_at_micro)}) spent.`} This is our estimate from Sarvam’s prices. The exact balance is on{" "}
          <a href={PAGE} target="_blank" rel="noreferrer" className="inline-flex items-center gap-0.5 font-medium text-accent hover:underline">Sarvam’s billing page <ExternalLink className="h-3 w-3" /></a>.
        </p>
      </PopoverContent>
    </Popover>
  );
}
