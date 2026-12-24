"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ExternalLink } from "lucide-react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/card";
import { Select } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/overlay";
import { api } from "@/lib/api";
import { cn } from "@/lib/cn";
import { useSession } from "@/lib/session";

interface Credits {
  credit_micro: number | null; spent_micro: number; stop_at_micro: number | null; stop_percent: number; spent_before_micro: number; paused: boolean;
  model: string; models: { id: string; name: string; note: string; input_inr: string; output_inr: string }[];
  items: { capability: string; calls: number; cost_micro: number }[];
}
const NAMES: Record<string, string> = {
  speak: "Speaking replies", transcribe: "Understanding speech", transcribe_stream: "Live speech", chat: "Answers and layouts", decide: "Quick decisions",
  embed: "Searching the law library", parse_document: "Reading documents", extract_document: "Extracting bills",
};
/** Micro-rupees as rupees. Small amounts keep more digits, so a call that costs a paisa still shows. */
const rupees = (micro: number) => {
  const value = micro / 1_000_000;
  return `₹${value.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: value > 0 && value < 0.1 ? 4 : 2 })}`;
};

/** Estimated Sarvam credits left. Sarvam has no way to ask for the real balance, so this says "about". */
export function SarvamCredits() {
  const { session, can } = useSession();
  const queries = useQueryClient();
  const on = session?.ai_provider === "sarvam" && can("org.manage");
  const { data } = useQuery({ queryKey: ["sarvam-credits"], queryFn: () => api.get<Credits>("/assistant/credits"), enabled: on, refetchInterval: 30_000, retry: false });
  const choose = useMutation({
    mutationFn: (model: string) => api.put("/assistant/model", { model }),
    onSuccess: () => queries.invalidateQueries({ queryKey: ["sarvam-credits"] }),
    onError: (err) => toast.error(err instanceof Error ? err.message : "The model could not be changed."),
  });
  if (!on || !data || data.credit_micro === null) return null;
  const model = data.models.find((m) => m.id === (choose.isPending ? choose.variables : data.model));
  const left = Math.max(0, data.credit_micro - data.spent_micro);
  const used = data.credit_micro ? Math.min(100, (data.spent_micro / data.credit_micro) * 100) : 100;
  const tone = data.paused ? "neg" : used >= 60 ? "warn" : "neutral";
  return (
    <Popover>
      <PopoverTrigger asChild>
        <button type="button" className="mr-1 hidden rounded-full sm:block" aria-label={`Sarvam credits: about ${rupees(left)} left`}>
          <Badge tone={tone} className="num">{data.paused ? "Sarvam paused" : `Sarvam ${rupees(left)}`}</Badge>
        </button>
      </PopoverTrigger>
      <PopoverContent className="w-80 p-4">
        <p className="text-[13px] font-semibold text-ink">Sarvam credits</p>
        <p className="mt-1 text-[13px] text-ink-2"><span className="num font-medium text-ink">About {rupees(left)}</span> left of {rupees(data.credit_micro)}</p>
        <div className="mt-2.5 h-1.5 overflow-hidden rounded-full bg-surface-3" role="img" aria-label={`${Math.round(used)}% used`}>
          <div className={cn("h-full rounded-full transition-[width] duration-500", data.paused ? "bg-neg" : used >= 60 ? "bg-warn" : "bg-pos")} style={{ width: `${Math.max(used, 1)}%` }} />
        </div>
        <ul className="mt-3 space-y-1.5 border-t border-line pt-3 text-[12.5px]">
          {data.items.map((i) => (
            <li key={i.capability} className="flex justify-between gap-3 text-ink-2"><span>{NAMES[i.capability] ?? i.capability} <span className="text-ink-3">× {i.calls}</span></span><span className="num text-ink">{rupees(i.cost_micro)}</span></li>
          ))}
          {data.spent_before_micro > 0 && <li className="flex justify-between gap-3 text-ink-2"><span>Used before</span><span className="num text-ink">{rupees(data.spent_before_micro)}</span></li>}
          {data.items.length === 0 && data.spent_before_micro === 0 && <li className="text-ink-3">Nothing spent yet.</li>}
        </ul>
        <div className="mt-3 border-t border-line pt-3">
          <label htmlFor="chat-model" className="text-[12.5px] font-medium text-ink">Model for written answers</label>
          <Select id="chat-model" className="mt-1.5" value={model?.id} disabled={choose.isPending} onChange={(e) => choose.mutate(e.target.value)}>
            {data.models.map((m) => <option key={m.id} value={m.id}>{m.name}</option>)}
          </Select>
          {model && <p className="mt-1.5 text-[12px] leading-relaxed text-ink-3">{model.note} ₹{model.input_inr} in, ₹{model.output_inr} out per 10 lakh tokens. Used by this workspace only; speech is separate.</p>}
        </div>
        <p className="mt-3 border-t border-line pt-3 text-[12px] leading-relaxed text-ink-3">
          {data.paused ? "The spending limit is reached, so KoshAI has gone back to typed entry and built-in rules."
            : data.stop_at_micro !== null && `KoshAI stops using Sarvam at ${data.stop_percent}% (${rupees(data.stop_at_micro)}) spent.`} This is our estimate from Sarvam’s prices. The exact balance is on{" "}
          <a href="https://indus.sarvam.ai" target="_blank" rel="noreferrer" className="inline-flex items-center gap-0.5 font-medium text-accent hover:underline">Sarvam’s billing page <ExternalLink className="h-3 w-3" /></a>.
        </p>
      </PopoverContent>
    </Popover>
  );
}
