"use client";

import { ChevronsUp, X } from "lucide-react";
import { usePathname } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { useKosh } from "@/components/kosh/kosh-context";
import { MiraGem, useMood } from "@/components/kosh/mira-gem";
import { useSession } from "@/lib/session";
import { useMediaQuery, useStored } from "@/lib/use-stored";
import { EXAMPLES, firstWelcome, frameAt, keepWelcome, onShowWelcome, TICK_MS, WAKE_TOLD, WELCOME_OFF, type Example, type Welcome as State } from "@/lib/welcome";

const EASE = "cubic-bezier(0.22, 1, 0.36, 1)";
const MOVE_MS = 300;
const LINE_WIDTH = 320;

const Caret = () => <span className="welcome-caret" aria-hidden="true" />;

/** After signing in: what to say to Mira, typed out in the middle of the screen. Then it folds up to a line at the top. */
export function Welcome() {
  const { session, can } = useSession();
  const kosh = useKosh();
  const pathname = usePathname();
  const still = useMediaQuery("(prefers-reduced-motion: reduce)");
  const [state, setState] = useState<State>(() => typeof window === "undefined" ? null : firstWelcome(pathname));
  useEffect(() => { keepWelcome(state); }, [state]);
  const card = useRef<HTMLDivElement>(null);
  const place = useRef<HTMLDivElement>(null);
  const moving = useRef(false);
  const [, setWakeTold] = useStored(WAKE_TOLD, "0");
  const [round, setRound] = useState(0); // opened again by hand: all of it at once, and it stays until pressed away

  const big = useCallback(() => { setRound((n) => n + 1); setState("big"); }, []);
  useEffect(() => onShowWelcome(big), [big]);

  const allowed = can("capture.create") || can("copilot.ask");
  const examples = EXAMPLES.filter((e) => can(e.writes ? "capture.create" : "copilot.ask"));
  const callable = kosh.wakeEnabled && kosh.wake !== "unsupported" && kosh.wake !== "blocked";

  /** The card closes in around "Hello Mira" while it rises to the top, where the line takes over. */
  const small = useCallback((atOnce = false) => {
    if (moving.current) return;
    if (callable) setWakeTold("1"); // the card has said what listening for her name means
    keepWelcome("small");
    const box = card.current, to = place.current?.getBoundingClientRect(), title = box?.querySelector("h2")?.getBoundingClientRect();
    if (atOnce || still || !box || !to || !title) { setState("small"); return; }
    moving.current = true;
    const from = box.getBoundingClientRect();
    const middle = title.top + title.height / 2 - from.top;
    const side = Math.max(0, (from.width - Math.min(LINE_WIDTH, to.width - 24)) / 2);
    const end = `inset(${middle - 21}px ${side}px ${from.height - middle - 21}px ${side}px round 21px)`;
    box.style.pointerEvents = "none";
    box.previousElementSibling?.animate([{ opacity: 1 }, { opacity: 0 }], { duration: MOVE_MS * 0.7, fill: "forwards" });
    const move = box.animate([
      { transform: "none", clipPath: "inset(0px 0px 0px 0px round 24px)", opacity: 1 },
      { opacity: 1, offset: 0.8 },
      { transform: `translate(${to.left + to.width / 2 - from.left - from.width / 2}px, ${to.top + to.height / 2 - from.top - middle}px)`, clipPath: end, opacity: 0.2 },
    ], { duration: MOVE_MS, easing: EASE, fill: "forwards" });
    const arrive = () => { moving.current = false; setState("small"); };
    move.onfinish = arrive;
    move.oncancel = arrive;
  }, [callable, still, setWakeTold]);

  // Mira was opened: she is what they came for.
  const open = kosh.isOpen;
  useEffect(() => { if (open && state === "big") { const t = setTimeout(() => small(true), 0); return () => clearTimeout(t); } }, [open, state, small]);

  if (!session || !allowed || !state) return null;
  const tryIt = (example: Example) => { small(true); kosh.open(); kosh.send(example.said); };
  return (
    <>
      {/* Its place under the top bar is kept from the start, so the page does not jump when it arrives. */}
      <div ref={place} className="relative z-20 flex h-12 shrink-0 items-center justify-center px-3">
        {state === "small" && (
          <section aria-label="What to say to Mira" className="max-w-full animate-fade rounded-full border border-accent-line bg-surface shadow-md">
            <div className="flex min-w-0 items-center gap-1 p-1">
              <Line callable={callable} examples={examples} still={still} onOpen={big} />
              <button type="button" onClick={() => setState(null)} aria-label="Close the welcome" title="Close" className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full text-ink-3 hover:bg-surface-2 hover:text-ink"><X className="h-4 w-4" /></button>
            </div>
          </section>
        )}
      </div>
      {state === "big" && !open && (
        <Card key={round} box={card} callable={callable} examples={examples} still={still || round > 0} name={session.is_demo ? null : session.user.full_name.split(" ")[0] ?? null}
          onSmall={() => small()} onTry={tryIt} onDeaf={() => kosh.setWakeEnabled(false)}
          onNever={() => { if (callable) setWakeTold("1"); try { window.localStorage.setItem(WELCOME_OFF, "1"); } catch { /* it shows next time */ } setState(null); }} />
      )}
    </>
  );
}

/** The small version: one example at a time. */
function Line({ callable, examples, still, onOpen }: { callable: boolean; examples: Example[]; still: boolean; onOpen: () => void }) {
  const [at, setAt] = useState(0);
  useEffect(() => {
    if (still || examples.length < 2) return;
    const t = setInterval(() => setAt((n) => n + 1), 6000);
    return () => clearInterval(t);
  }, [still, examples.length]);
  const example = examples[at % examples.length];
  return (
    <button type="button" onClick={onOpen} aria-label="Show what to say to Mira" className="flex h-8 min-w-0 items-center gap-2 rounded-full pl-1 pr-2.5 text-[13px] hover:bg-surface-2">
      <MiraGem mood={useMood()} size={22} className="mx-0.5" />
      <span className="shrink-0 font-medium text-ink">{callable ? "Say “Hey Mira”" : "Tell Mira"}</span>
      {example && <span key={at} className="animate-rise truncate text-ink-2">“{example.said}”</span>}
    </button>
  );
}

/** A quick guide: it types itself out in about two seconds and moves up on its own, whatever the pointer does. */
function Card({ box, callable, examples, still, name, onSmall, onTry, onDeaf, onNever }: {
  box: React.RefObject<HTMLDivElement | null>; callable: boolean; examples: Example[]; still: boolean; name: string | null;
  onSmall: () => void; onTry: (example: Example) => void; onDeaf: () => void; onNever: () => void;
}) {
  const [tick, setTick] = useState(0);
  const frame = frameAt(still ? 1e6 : tick, callable ? ["Hey Mira", "Hello Mira"] : ["Talk to Mira"], examples.map((e) => e.said));

  useEffect(() => {
    if (still) return;
    const began = performance.now();
    let next = requestAnimationFrame(function draw(now) { setTick(Math.max(0, Math.floor((now - began) / TICK_MS))); next = requestAnimationFrame(draw); });
    return () => cancelAnimationFrame(next);
  }, [still]);
  const over = frame.done && !still;
  useEffect(() => { if (over) onSmall(); }, [over, onSmall]);

  // It never blocks the page: a press anywhere else goes through, and the card gets out of the way.
  useEffect(() => {
    const press = (e: PointerEvent) => { if (!box.current?.contains(e.target as Node)) onSmall(); };
    const key = (e: KeyboardEvent) => { if (e.key === "Escape") onSmall(); };
    window.addEventListener("pointerdown", press);
    window.addEventListener("keydown", key);
    return () => { window.removeEventListener("pointerdown", press); window.removeEventListener("keydown", key); };
  }, [box, onSmall]);

  return (
    <div className="pointer-events-none fixed inset-0 z-40 grid place-items-center p-4">
      <div className="absolute inset-0 animate-fade bg-black/35 backdrop-blur-[3px]" aria-hidden="true" />
      <section ref={box} aria-label="Welcome" className="welcome-card pointer-events-auto relative max-h-[calc(100dvh-2rem)] w-full max-w-[400px] overflow-y-auto overflow-x-hidden rounded-[24px] border border-accent-line bg-surface p-6 shadow-lg">
        <div className="welcome-glow" aria-hidden="true" />
        <button type="button" onClick={onSmall} aria-label="Move the welcome to the top" title="Move to the top" className="absolute right-3 top-3 z-10 flex h-9 w-9 items-center justify-center rounded-full text-ink-3 hover:bg-surface-2 hover:text-ink"><ChevronsUp className="h-[18px] w-[18px]" /></button>
        <div className="relative flex flex-col items-center text-center">
          <MiraGem mood={frame.typing < examples.length ? "speaking" : "listening"} size={64} className="mt-1" />
          <p className="mt-4 text-[14px] text-ink-2">{name ? `Welcome, ${name}` : "Welcome to KoshAI"}</p>
          <h2 className="min-h-[40px] text-[28px] font-semibold leading-[40px] tracking-tight text-ink">
            <span className="sr-only">{callable ? "Say “Hey Mira” or “Hello Mira”" : "Talk to Mira"}</span>
            <span aria-hidden="true">{callable && <span className="text-ink-3">“</span>}{frame.name}{frame.typing === -1 && <Caret />}{callable && <span className="text-ink-3">”</span>}</span>
          </h2>
        </div>
        <ul className="relative mt-3">
          {examples.map((example, i) => (
            <li key={example.said}>
              <button type="button" onClick={() => onTry(example)} aria-label={`Try it: ${example.said}`} className="min-h-10 w-full rounded-[10px] px-2 py-2 text-center text-[15px] text-ink hover:bg-surface-2">
                <span aria-hidden="true">{frame.lines[i]}{frame.typing === i && <Caret />}</span>
              </button>
            </li>
          ))}
        </ul>
        <p className="relative mt-3 text-center text-[12px] leading-relaxed text-ink-3">
          {callable && <>While the app is open, short clips of talk near this device go to Sarvam to check for her name, then are dropped.{" "}
            <button type="button" onClick={onDeaf} className="font-medium text-ink-2 underline underline-offset-2 hover:text-ink">Turn off “Hey Mira”</button> · </>}
          <button type="button" onClick={onNever} className="font-medium underline-offset-2 hover:text-ink hover:underline">Don’t show this again</button>
        </p>
      </section>
    </div>
  );
}
