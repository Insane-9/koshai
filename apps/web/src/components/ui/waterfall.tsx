"use client";

import { useEffect, useRef, useState } from "react";
import { cn } from "@/lib/cn";
import { inr, inrCompact } from "@/lib/format";

export interface WaterfallStep {
  label: string;
  /** Paise. For a `total` the level itself; for a `delta` the movement from the running level. */
  value: number;
  kind: "total" | "delta";
}

interface Bar extends WaterfallStep { start: number; end: number }

/** Column with its data end rounded and its origin square, as a path from `y0` (origin) to `y1` (data end). */
function column(x: number, y0: number, y1: number, w: number): string {
  const r = Math.min(4, w / 2, Math.abs(y1 - y0));
  const dir = y1 < y0 ? 1 : -1; // 1: grows upwards on screen
  return `M${x},${y0} V${y1 + dir * r} Q${x},${y1} ${x + r},${y1} H${x + w - r} Q${x + w},${y1} ${x + w},${y1 + dir * r} V${y0} Z`;
}

/** Round gridline values (1, 2, 2.5 or 5 × a power of ten) covering the domain, always including zero. */
function niceTicks(min: number, max: number, target = 3): number[] {
  const span = max - min;
  if (span <= 0) return [0];
  const raw = span / target;
  const magnitude = 10 ** Math.floor(Math.log10(raw));
  const step = ([1, 2, 2.5, 5, 10].find((m) => m * magnitude >= raw) ?? 10) * magnitude;
  const ticks: number[] = [];
  for (let tick = Math.ceil(min / step) * step; tick <= max + step * 1e-6; tick += step) ticks.push(Math.abs(tick) < step * 1e-6 ? 0 : tick);
  return ticks.includes(0) ? ticks : [...ticks, 0];
}

/**
 * A bridge from an opening level to a closing level: totals stand on the zero line, movements
 * float between them. Dependency-free SVG drawn at the container's real width (so labels stay
 * legible on a phone), paise in, exact Indian-grouped figures on hover or keyboard focus.
 * Rises and falls are signed in their labels as well as coloured.
 */
export function Waterfall({
  steps, height = 240, className, label, runningLabel = "Running total",
}: { steps: WaterfallStep[]; height?: number; className?: string; label: string; /** Names the level after a movement in the hover card. */ runningLabel?: string }) {
  const frame = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(640);
  const [active, setActive] = useState<number | null>(null);

  useEffect(() => {
    const element = frame.current;
    if (!element) return;
    const observer = new ResizeObserver(([entry]) => {
      if (entry) setWidth(Math.max(260, Math.round(entry.contentRect.width)));
    });
    observer.observe(element);
    return () => observer.disconnect();
  }, []);

  const bars: Bar[] = [];
  let level = 0;
  for (const step of steps) {
    if (step.kind === "total") {
      bars.push({ ...step, start: 0, end: step.value });
      level = step.value;
    } else {
      bars.push({ ...step, start: level, end: level + step.value });
      level += step.value;
    }
  }

  const compact = width < 440;
  const padL = compact ? 50 : 62, padR = 8, padT = 24, padB = 28;
  const innerW = width - padL - padR;
  const innerH = height - padT - padB;
  const levels = bars.flatMap((b) => [b.start, b.end]);
  const max = Math.max(0, ...levels);
  const min = Math.min(0, ...levels);
  const span = max - min || 1;
  const y = (value: number) => padT + innerH - ((value - min) / span) * innerH;
  const band = innerW / Math.max(1, bars.length);
  const barW = Math.min(28, band * 0.5);
  const ticks = niceTicks(min, max, compact ? 2 : 3);
  const signed = (bar: Bar) => (bar.kind === "delta" ? inr(bar.value, { sign: "always" }) : inr(bar.value));

  return (
    <div ref={frame} className={cn("relative", className)}>
      <svg viewBox={`0 0 ${width} ${height}`} width="100%" height={height} role="group" aria-label={label} onMouseLeave={() => setActive(null)}>
        {ticks.map((tick, i) => (
          <g key={i}>
            <line x1={padL} x2={width - padR} y1={y(tick)} y2={y(tick)} stroke={tick === 0 ? "var(--line-strong)" : "var(--line)"} strokeDasharray={tick === 0 ? undefined : "2 4"} />
            <text x={padL - 8} y={y(tick) + 3.5} textAnchor="end" fontSize="10.5" fill="var(--ink-3)" className="num">{inrCompact(tick)}</text>
          </g>
        ))}
        {bars.map((bar, i) => {
          const x = padL + band * i + (band - barW) / 2;
          const top = Math.min(y(bar.start), y(bar.end));
          const next = bars[i + 1];
          const fill = bar.kind === "total" ? "var(--ink-2)" : bar.value >= 0 ? "var(--pos)" : "var(--neg)";
          const flat = Math.abs(y(bar.end) - y(bar.start)) < 1.5;
          return (
            <g key={bar.label + i} role="img" aria-label={`${bar.label}: ${signed(bar)}`} tabIndex={0} className="outline-none"
              onMouseEnter={() => setActive(i)} onFocus={() => setActive(i)} onBlur={() => setActive(null)}>
              <rect x={padL + band * i} y={0} width={band} height={height - padB} fill={active === i ? "var(--surface-2)" : "transparent"} opacity={0.7} />
              {/* Carry this bar's closing level across to the next one. */}
              {next && <line x1={x + barW} x2={x + band} y1={y(bar.end)} y2={y(bar.end)} stroke="var(--line-strong)" strokeDasharray="3 3" />}
              {flat
                ? <rect x={x} y={y(bar.end) - 1} width={barW} height={2} fill={fill} />
                : <path d={column(x, y(bar.start), y(bar.end), barW)} fill={fill} opacity={active === null || active === i ? 1 : 0.55} />}
              <text x={x + barW / 2} y={top - 7} textAnchor="middle" fontSize={compact ? 10 : 11} fontWeight="600" fill="var(--ink)" className="num">
                {bar.kind === "delta" && bar.value > 0 ? "+" : ""}{inrCompact(bar.value)}
              </text>
              <text x={x + barW / 2} y={height - 9} textAnchor="middle" fontSize={compact ? 10 : 11} fill={active === i ? "var(--ink)" : "var(--ink-3)"}>{bar.label}</text>
            </g>
          );
        })}
      </svg>
      {active !== null && bars[active] && (
        <div className="pointer-events-none absolute top-0 z-10 rounded-[10px] border border-line bg-surface px-3 py-2 text-xs shadow-md print:hidden"
          style={{ left: `clamp(0px, ${padL + band * active + band / 2 - 80}px, calc(100% - 168px))` }}>
          <div className="font-semibold text-ink">{bars[active]!.label}</div>
          <div className="num mt-0.5 whitespace-nowrap text-ink-2">{signed(bars[active]!)}</div>
          {bars[active]!.kind === "delta" && <div className="num mt-0.5 whitespace-nowrap text-ink-3">{runningLabel}: {inr(bars[active]!.end)}</div>}
        </div>
      )}
    </div>
  );
}
