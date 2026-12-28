"use client";

import { Keyboard, Mic, Square } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/overlay";
import { Switch } from "@/components/ui/switch";
import { cn } from "@/lib/cn";
import { useSession } from "@/lib/session";
import { useDrag } from "@/lib/use-drag";
import { useStored } from "@/lib/use-stored";
import { EXAMPLES, readWelcome, WAKE_TOLD } from "@/lib/welcome";
import { useKosh } from "./kosh-context";
import { MiraGem, useMood, type Mood } from "./mira-gem";

const SAYS: Record<Mood, string> = {
  still: "Mira is not listening",
  waiting: "Listening for “Hey Mira”",
  listening: "Mira is listening",
  hearing: "Mira hears you",
  thinking: "Mira is thinking",
  speaking: "Mira is speaking",
};

/**
 * The one button for Mira. On every page it floats in the corner and opens her panel: talk, type, examples and "Hey Mira". In the
 * chat it sits after the message box and starts or ends a conversation. It can be moved anywhere.
 */
export function MiraOrb({ inChat = false }: { inChat?: boolean }) {
  const kosh = useKosh();
  const { can } = useSession();
  const mood = useMood();
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const { style, handlers, wasMoved } = useDrag(inChat ? "koshai.orb.chat" : "koshai.orb.page", box);
  const voice = kosh.wake !== "unsupported";
  const asks = kosh.talking || !inChat;
  const size = inChat ? 48 : 60;
  const label = kosh.talking ? SAYS[mood] : inChat ? "Speak" : "Talk to Mira";
  const then = (act: () => void) => () => { setOpen(false); act(); };

  // Once per device, if the welcome has not said it: what listening for her name means, and how to say no.
  const [told, setTold] = useStored(WAKE_TOLD, "0");
  const tell = !inChat && kosh.wake === "listening" && told !== "1";
  useEffect(() => {
    if (!tell) return;
    const t = setTimeout(() => { if (readWelcome() !== "big") { setOpen(true); setTold("1"); } }, 400);
    return () => clearTimeout(t);
  }, [tell, setTold]);

  return (
    <div ref={box} className={cn(inChat ? "relative z-10 shrink-0" : "fixed bottom-5 right-5 z-30")} style={{ ...style, width: size, height: size }}>
      <Popover open={open && asks} onOpenChange={(next) => { if (!next) setOpen(false); }}>
        <PopoverTrigger asChild>
          <button type="button" aria-label={label} title={`${kosh.talking || !inChat ? SAYS[mood] : "Speak"}. Drag to move.`} data-mood={mood}
            disabled={inChat && !kosh.talking && kosh.phase !== "idle"} {...handlers}
            onClick={(e) => { e.preventDefault(); if (wasMoved()) return; if (asks) setOpen((v) => !v); else kosh.listen(); }}
            className="flex h-full w-full cursor-grab select-none items-center justify-center rounded-full outline-offset-4 active:cursor-grabbing disabled:opacity-50">
            <MiraGem mood={mood} size={size} mic={!kosh.talking && (inChat || mood === "still")} />
          </button>
        </PopoverTrigger>
        <PopoverContent side="top" collisionPadding={12} aria-label="Mira" className="max-h-[var(--radix-popover-content-available-height)] w-[300px] max-w-[calc(100vw-24px)] overflow-y-auto p-4" onOpenAutoFocus={(e) => e.preventDefault()}>
          <p role="status" className="text-[14px] font-medium text-ink">{!kosh.talking && kosh.wake === "blocked" ? "The browser blocked the microphone" : SAYS[mood]}</p>
          {kosh.talking ? (
            <>
              <p className="mt-1 text-[12.5px] text-ink-3">Talk any time, also while she speaks. Or say “I’m done”.</p>
              <Button variant="primary" className="mt-3 w-full" icon={<Square className="h-3 w-3 fill-current" />} onClick={then(kosh.endTalk)}>End conversation</Button>
            </>
          ) : (
            <>
              <div className="mt-3 flex gap-2">
                {voice && <Button variant="accent" className="flex-1" icon={<Mic className="h-4 w-4" />} onClick={then(() => kosh.open({ listen: true }))}>Talk now</Button>}
                <Button className="flex-1" icon={<Keyboard className="h-4 w-4" />} onClick={then(() => kosh.open())}>Type</Button>
              </div>
              <ul className="-mx-2 mt-3" aria-label="Things to say">
                {EXAMPLES.filter((e) => can(e.writes ? "capture.create" : "copilot.ask")).map((e) => (
                  <li key={e.said}><button type="button" disabled={kosh.phase !== "idle"} onClick={then(() => { kosh.open(); kosh.send(e.said); })}
                    className="w-full rounded-[9px] px-2 py-2 text-left text-[13.5px] text-ink-2 hover:bg-surface-2 hover:text-ink disabled:opacity-60">“{e.said}”</button></li>
                ))}
              </ul>
              {voice && (
                <div className="mt-2 border-t border-line pt-3">
                  <label className="flex items-center justify-between gap-3 text-[13.5px] font-medium text-ink">Answer to “Hey Mira”
                    <Switch aria-label="Listen for Hey Mira" checked={kosh.wakeEnabled} onCheckedChange={kosh.setWakeEnabled} /></label>
                  <p className="mt-1.5 text-[12px] leading-relaxed text-ink-3">{kosh.wakeEnabled ? "While the app is open, short clips of talk near this device go to Sarvam to check for her name, then are dropped." : "Off, so she cannot hear her name. Switch it on, or press Talk now."}</p>
                </div>
              )}
            </>
          )}
        </PopoverContent>
      </Popover>
    </div>
  );
}
