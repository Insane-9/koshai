"use client";

import { ArrowUp, Check, Sparkles } from "lucide-react";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { Spinner } from "@/components/ui/button";
import { errorMessage } from "@/lib/api";
import { cn } from "@/lib/cn";
import { inr } from "@/lib/format";
import { useOptionalSession } from "@/lib/session";
import { fillForm, hintFor, openBoxes, put, scan, type Box } from "@/lib/voice-form";
import { DictateButton } from "./dictate-button";

const FLASH_MS = 2200;
const ROUNDS = 3;
const REDRAW_MS = 350;

/**
 * "Say it" for any form. It reads the boxes that are on screen, so every form in the app has it without extra work.
 * Say or type one sentence; the values land in their boxes for the person to check. Nothing is ever saved from here.
 */
export function VoiceForm({ title = "", children }: { title?: string; children: ReactNode }) {
  const session = useOptionalSession();
  const root = useRef<HTMLDivElement>(null);
  const [hint, setHint] = useState<string | null>(null); // null = there is nothing here to fill
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<{ tone: "ok" | "warn"; filled: string[]; text: string } | null>(null);
  const allowed = Boolean(session?.workspace);

  useEffect(() => {
    const el = root.current;
    if (!el || !allowed) return;
    let frame = 0;
    const look = () => {
      const boxes = scan(el);
      setHint(boxes.some((b) => b.named || b.line > 0) ? hintFor(openBoxes(boxes)) : null);
    };
    const later = () => { cancelAnimationFrame(frame); frame = requestAnimationFrame(look); };
    later();
    const watcher = new MutationObserver(later);
    watcher.observe(el, { childList: true, subtree: true });
    return () => { cancelAnimationFrame(frame); watcher.disconnect(); };
  }, [allowed]);

  const fill = useCallback(async (said: string) => {
    const words = said.trim();
    const el = root.current;
    if (!words || !el) return;
    setBusy(true);
    setNote(null);
    try {
      const seen = new Set<string>();
      const got: Box[] = [];
      let spare: number[] = []; // amounts that were said but have no box here
      // Choosing a customer can bring up their unpaid invoices: look again for boxes that were not there before.
      for (let round = 0; round < ROUNDS; round += 1) {
        const boxes = openBoxes(scan(el)).filter((b) => !seen.has(b.label));
        if (boxes.length === 0) break;
        for (const b of boxes) seen.add(b.label);
        const { values, unplaced } = await fillForm(words, title, boxes, round > 0);
        if (round === 0) spare = unplaced;
        else spare = spare.filter((minor) => unplaced.includes(minor));
        const now = boxes.filter((b) => values[b.name] !== undefined && put(b, values[b.name]!));
        flash(now);
        got.push(...now);
        if (now.length === 0) break;
        await new Promise((r) => setTimeout(r, REDRAW_MS));
      }
      const left = openBoxes(scan(el)).filter((b) => b.required && b.empty).map((b) => b.label);
      setNote(got.length === 0
        ? { tone: "warn", filled: [], text: "I couldn't match that to a box. Try the box's name first, for example “amount 5,000”." }
        : { tone: "ok", filled: got.map((b) => b.label), text: spare.length ? `I heard ${inr(spare[0])} but found no empty box for it.` : left.length ? `Still empty: ${left.slice(0, 4).join(", ")}.` : "Check it, then save." });
      if (got.length) setText("");
    } catch (err) {
      setNote({ tone: "warn", filled: [], text: errorMessage(err) });
    }
    setBusy(false);
  }, [title]);

  return (
    <>
      {allowed && hint !== null && (
        <div className="mb-4" data-no-voice role="group" aria-label="Fill this form by voice">
          <div className="flex items-center gap-1 rounded-[12px] border border-accent-line bg-accent-soft/40 p-1 pl-2.5 focus-within:border-accent focus-within:ring-2 focus-within:ring-accent/20">
            <Sparkles className="h-3.5 w-3.5 shrink-0 text-accent" aria-hidden="true" />
            <input value={text} onChange={(e) => setText(e.target.value)} maxLength={1000} disabled={busy} aria-label="Say or type what to fill in" autoComplete="off"
              onKeyDown={(e) => { if (e.key === "Enter" && !e.nativeEvent.isComposing) { e.preventDefault(); e.stopPropagation(); void fill(text); } }}
              placeholder={hint ? `Say it: ${hint}…` : "Say what to fill in…"} className="h-8 min-w-0 flex-1 bg-transparent px-1 text-[13.5px] text-ink outline-none placeholder:text-ink-3" />
            {busy ? <Spinner className="mx-2 h-4 w-4 text-accent" /> : (
              <>
                {text.trim() && <button type="button" onClick={() => void fill(text)} aria-label="Fill the form" className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-ink text-ink-inverse"><ArrowUp className="h-3.5 w-3.5" /></button>}
                <DictateButton value={text} onChange={setText} onDone={(said) => void fill(said)} maxLength={1000} label="Speak to fill this form" className="h-8 w-8" />
              </>
            )}
          </div>
          <div role="status" aria-live="polite">
            {note && (
              <p className={cn("mt-1.5 flex animate-fade flex-wrap items-center gap-1.5 px-1 text-[12.5px]", note.tone === "ok" ? "text-ink-2" : "text-warn")}>
                {note.filled.length > 0 && <span className="inline-flex items-center gap-1 font-medium text-pos"><Check className="h-3.5 w-3.5" strokeWidth={2.5} aria-hidden="true" /> Filled {note.filled.join(", ")}.</span>}
                {note.text}
              </p>
            )}
          </div>
        </div>
      )}
      <div ref={root} className="contents">{children}</div>
    </>
  );
}

/** Show which boxes just changed. */
function flash(boxes: Box[]) {
  for (const { control } of boxes) {
    control.setAttribute("data-filled", "");
    window.setTimeout(() => control.removeAttribute("data-filled"), FLASH_MS);
  }
  boxes[0]?.control.scrollIntoView({ block: "nearest", behavior: "smooth" });
}
