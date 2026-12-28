"use client";

import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/card";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/overlay";
import { cn } from "@/lib/cn";
import { credits, NO_CREDITS, spent, useAskForCredits, useMyCredits } from "@/lib/credits";
import { useSession } from "@/lib/session";
import { ModelChoice, SPENT_ON } from "./sarvam-credits";

export function AskForCredits({ className }: { className?: string }) {
  const { mine } = useMyCredits();
  const ask = useAskForCredits();
  if (!mine) return null;
  return mine.asked_at
    ? <p role="status" className={cn("text-[12.5px] text-ink-2", className)}>The admin has your request. Your credits show here as soon as they are added.</p>
    : <Button size="sm" variant="accent" className={className} loading={ask.isPending} onClick={() => ask.mutate()}>Ask for more credits</Button>;
}

/** Above the message box, once there is nothing left. */
export function OutOfCredits() {
  const { out } = useMyCredits();
  if (!out) return null;
  return (
    <div role="status" className="mb-2 rounded-[10px] border border-warn/30 bg-warn-soft px-3 py-2.5 text-[12.5px] text-ink-2">
      <p>{NO_CREDITS}</p>
      <AskForCredits className="mt-2" />
    </div>
  );
}

/** A person's own AI credits, in the top bar. */
export function MyCreditsChip() {
  const { can } = useSession();
  const { mine, out } = useMyCredits();
  if (!mine || mine.unlimited) return null;
  const share = mine.granted_micro ? Math.min(100, (mine.used_micro / mine.granted_micro) * 100) : 100;
  const low = !out && share >= 80;
  return (
    <Popover>
      <PopoverTrigger asChild>
        <button type="button" className="shrink-0 rounded-full sm:mr-1" aria-label={out ? "No AI credits left" : `AI credits: ${credits(mine.left_micro)} left`}>
          <Badge tone={out ? "neg" : low ? "warn" : "neutral"} className="num">{out ? "No credits" : <>{credits(mine.left_micro)}<span className="max-sm:hidden"> credits</span></>}</Badge>
        </button>
      </PopoverTrigger>
      <PopoverContent className="max-h-[calc(100dvh-5rem)] w-[min(320px,calc(100vw-1rem))] overflow-y-auto p-4">
        <p className="text-[13px] font-semibold text-ink">Your AI credits</p>
        <p className="mt-1 text-[13px] text-ink-2"><span className="num font-medium text-ink">{credits(mine.left_micro)}</span> left of {credits(mine.granted_micro)}</p>
        <div className="mt-2.5 h-1.5 overflow-hidden rounded-full bg-surface-3" role="img" aria-label={`${Math.round(share)}% used`}>
          <div className={cn("h-full rounded-full transition-[width] duration-500", out ? "bg-neg" : low ? "bg-warn" : "bg-pos")} style={{ width: `${Math.max(share, 1)}%` }} />
        </div>
        {out && <p className="mt-3 text-[13px] text-ink-2">{NO_CREDITS}</p>}
        {(out || low || mine.asked_at) && <AskForCredits className="mt-3" />}
        <ul className="mt-3 space-y-1.5 border-t border-line pt-3 text-[12.5px]">
          {mine.items.length === 0 && <li className="text-ink-3">Nothing used yet.</li>}
          {mine.items.map((i) => (
            <li key={i.capability} className="flex justify-between gap-3 text-ink-2"><span>{SPENT_ON[i.capability] ?? i.capability} <span className="text-ink-3">× {i.calls}</span></span><span className="num text-ink">{spent(i.cost_micro)}</span></li>
          ))}
        </ul>
        {can("org.manage") && <ModelChoice />}
        <p className="mt-3 border-t border-line pt-3 text-[12px] leading-relaxed text-ink-3">Credits go down only when AI works for you: speech, answers and reading bills. Opening pages is free. While “Hey Mira” is on, talk near your device is checked for her name and uses a little too.</p>
      </PopoverContent>
    </Popover>
  );
}
