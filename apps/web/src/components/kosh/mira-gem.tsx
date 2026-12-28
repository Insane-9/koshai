"use client";

import { Mic } from "lucide-react";
import type { CSSProperties } from "react";
import { cn } from "@/lib/cn";
import { useKosh, useKoshLevel } from "./kosh-context";

export type Mood = "still" | "waiting" | "listening" | "hearing" | "thinking" | "speaking";

export function useMood(): Mood {
  const kosh = useKosh();
  if (kosh.phase === "recording") return "hearing";
  if (kosh.talking) return kosh.hearing ? "hearing" : kosh.phase === "working" ? "thinking" : kosh.speaking ? "speaking" : "listening";
  return kosh.wake === "listening" ? "waiting" : "still";
}

/** A brilliant-cut diamond seen from above: eight sides, three rings of facets. Each facet: its corners and how light it is. */
const point = (r: number, step: number) => `${(50 + r * Math.cos((step * Math.PI) / 8)).toFixed(1)},${(50 + r * Math.sin((step * Math.PI) / 8)).toFixed(1)}`;
const FACETS = Array.from({ length: 8 }, (_, i) => {
  const a = i * 2;
  return [
    [point(20, a), point(20, a + 2), point(35, a + 1)],
    [point(35, a - 1), point(20, a), point(35, a + 1), point(52, a)],
    [point(35, a + 1), point(52, a), point(52, a + 2)],
  ];
}).flat().map((corners, i) => ({ corners: corners.join(" "), light: [((i * 7) % 11) / 11, ((i * 5 + 4) % 11) / 11] as const }));

/** The same facets lit from two sides; fading one into the other looks like the stone turning in the light. */
const Cut = ({ side }: { side: 0 | 1 }) => (
  <svg viewBox="0 0 100 100" className={side ? "mira-gem-cut mira-gem-turn" : "mira-gem-cut"}>
    {FACETS.map((f) => <polygon key={f.corners} points={f.corners} fill="#fff" fillOpacity={f.light[side] ** 2 * 0.62} stroke="#fff" strokeOpacity={0.28} strokeWidth={0.6} />)}
  </svg>
);

/** Mira herself, everywhere she appears: a living diamond that moves with the voice it hears. Grey and at rest when she is not listening. */
export function MiraGem({ mood, size, mic = false, className }: { mood: Mood; size: number; mic?: boolean; className?: string }) {
  const level = useKoshLevel();
  const heard = mood === "still" || mood === "thinking" ? 0 : Math.min(1, level * 2.4);
  return (
    <span aria-hidden="true" data-gem={mood} className={cn("mira-gem", className)} style={{ width: size, height: size, "--heard": heard.toFixed(2) } as CSSProperties}>
      <span className="mira-gem-glow" />
      <span className="mira-gem-stone">
        <span className="mira-gem-flow" />
        <span className="mira-gem-flow mira-gem-back" />
        <Cut side={0} />
        <Cut side={1} />
        <span className="mira-gem-gloss" />
      </span>
      {[0, 1, 2].map((n) => <svg key={n} viewBox="0 0 20 20" className="mira-gem-spark"><path d="M10 0 11.6 8.4 20 10 11.6 11.6 10 20 8.4 11.6 0 10 8.4 8.4Z" fill="#fff" /></svg>)}
      {mic && <Mic className="absolute text-white drop-shadow-[0_1px_3px_rgba(0,0,0,0.65)]" style={{ width: size * 0.4, height: size * 0.4 }} strokeWidth={2.1} />}
    </span>
  );
}
