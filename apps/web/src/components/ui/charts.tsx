"use client";

import { useId, useMemo, useState } from "react";
import { cn } from "@/lib/cn";
import { inr, inrCompact } from "@/lib/format";

/**
 * Small, dependency-free SVG charts. They take paise, never floats-as-money, and expose an
 * accessible summary; hover reveals exact Indian-grouped figures.
 */

export function Sparkline({
  values, className, tone = "accent", width = 120, height = 36,
}: { values: number[]; className?: string; tone?: "accent" | "pos" | "neg" | "ink"; width?: number; height?: number }) {
  const id = useId();
  const path = useMemo(() => {
    if (values.length < 2) return null;
    const min = Math.min(...values);
    const max = Math.max(...values);
    const span = max - min || 1;
    const step = width / (values.length - 1);
    const pts = values.map((v, i) => [i * step, height - 3 - ((v - min) / span) * (height - 6)] as const);
    const line = pts.map(([x, y], i) => `${i ? "L" : "M"}${x.toFixed(1)},${y.toFixed(1)}`).join(" ");
    return { line, area: `${line} L${width},${height} L0,${height} Z`, last: pts[pts.length - 1]! };
  }, [values, width, height]);
  const color = { accent: "var(--accent)", pos: "var(--pos)", neg: "var(--neg)", ink: "var(--ink-2)" }[tone];
  if (!path) return <div className={cn("h-9", className)} />;
  return (
    <svg viewBox={`0 0 ${width} ${height}`} className={cn("overflow-visible", className)} width={width} height={height} aria-hidden="true">
      <defs>
        <linearGradient id={id} x1="0" x2="0" y1="0" y2="1">
          <stop offset="0%" stopColor={color} stopOpacity="0.22" />
          <stop offset="100%" stopColor={color} stopOpacity="0" />
        </linearGradient>
      </defs>
      <path d={path.area} fill={`url(#${id})`} />
      <path d={path.line} fill="none" stroke={color} strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
      <circle cx={path.last[0]} cy={path.last[1]} r="2.6" fill={color} />
    </svg>
  );
}

export interface SeriesPoint {
  label: string;
  values: Record<string, number>;
}

interface TrendChartProps {
  data: SeriesPoint[];
  series: { key: string; label: string; color: string; kind?: "bar" | "line" }[];
  height?: number;
  className?: string;
}

/** Grouped bars with optional line overlay (e.g. revenue vs expenses with net as a line). */
export function TrendChart({ data, series, height = 220, className }: TrendChartProps) {
  const [hover, setHover] = useState<number | null>(null);
  const W = 720;
  const padL = 56, padR = 12, padT = 12, padB = 28;
  const innerW = W - padL - padR;
  const innerH = height - padT - padB;
  const all = data.flatMap((d) => series.map((s) => d.values[s.key] ?? 0));
  const max = Math.max(1, ...all);
  const min = Math.min(0, ...all);
  const span = max - min || 1;
  const y = (v: number) => padT + innerH - ((v - min) / span) * innerH;
  const band = innerW / Math.max(1, data.length);
  const bars = series.filter((s) => (s.kind ?? "bar") === "bar");
  const lines = series.filter((s) => s.kind === "line");
  const barW = Math.min(18, (band * 0.62) / Math.max(1, bars.length));
  const ticks = [0, 0.25, 0.5, 0.75, 1].map((t) => min + t * span);

  if (data.length === 0) return <div className={cn("flex items-center justify-center text-sm text-ink-3", className)} style={{ height }}>No activity yet</div>;

  return (
    <div className={cn("relative", className)}>
      <svg viewBox={`0 0 ${W} ${height}`} className="w-full" role="img" aria-label={`${series.map((s) => s.label).join(", ")} over ${data.length} periods`} onMouseLeave={() => setHover(null)}>
        {ticks.map((t, i) => (
          <g key={i}>
            <line x1={padL} x2={W - padR} y1={y(t)} y2={y(t)} stroke="var(--line)" strokeDasharray={t === 0 ? undefined : "2 4"} />
            <text x={padL - 8} y={y(t) + 3.5} textAnchor="end" fontSize="10.5" fill="var(--ink-3)" className="num">{inrCompact(t)}</text>
          </g>
        ))}
        {data.map((d, i) => {
          const cx = padL + band * i + band / 2;
          return (
            <g key={d.label + i} onMouseEnter={() => setHover(i)}>
              <rect x={padL + band * i} y={padT} width={band} height={innerH} fill={hover === i ? "var(--surface-2)" : "transparent"} />
              {bars.map((s, bi) => {
                const v = d.values[s.key] ?? 0;
                const top = Math.min(y(v), y(0));
                const h = Math.max(1.5, Math.abs(y(v) - y(0)));
                const x = cx - (bars.length * barW + (bars.length - 1) * 3) / 2 + bi * (barW + 3);
                return <rect key={s.key} x={x} y={top} width={barW} height={h} rx="3" fill={s.color} opacity={hover === null || hover === i ? 1 : 0.45} />;
              })}
              <text x={cx} y={height - 8} textAnchor="middle" fontSize="10.5" fill="var(--ink-3)">{d.label}</text>
            </g>
          );
        })}
        {lines.map((s) => (
          <g key={s.key}>
            <path
              d={data.map((d, i) => `${i ? "L" : "M"}${(padL + band * i + band / 2).toFixed(1)},${y(d.values[s.key] ?? 0).toFixed(1)}`).join(" ")}
              fill="none" stroke={s.color} strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"
            />
            {data.map((d, i) => (
              <circle key={i} cx={padL + band * i + band / 2} cy={y(d.values[s.key] ?? 0)} r={hover === i ? 4 : 2.5} fill="var(--surface)" stroke={s.color} strokeWidth="2" />
            ))}
          </g>
        ))}
      </svg>
      {hover !== null && data[hover] && (
        <div className="pointer-events-none absolute top-2 z-10 rounded-[10px] border border-line bg-surface px-3 py-2 text-xs shadow-md"
          style={{ left: `clamp(0px, calc(${((padL + band * hover + band / 2) / W) * 100}% - 80px), calc(100% - 170px))` }}>
          <div className="mb-1 font-semibold text-ink">{data[hover]!.label}</div>
          {series.map((s) => (
            <div key={s.key} className="flex items-center justify-between gap-5 py-0.5">
              <span className="flex items-center gap-1.5 text-ink-2"><span className="h-2 w-2 rounded-[2px]" style={{ background: s.color }} />{s.label}</span>
              <span className="num text-ink">{inr(data[hover]!.values[s.key] ?? 0, { paise: false })}</span>
            </div>
          ))}
        </div>
      )}
      <div className="mt-1 flex flex-wrap gap-x-4 gap-y-1 pl-14 text-xs text-ink-3">
        {series.map((s) => (
          <span key={s.key} className="flex items-center gap-1.5">
            <span className={cn("h-2 w-2", s.kind === "line" ? "rounded-full" : "rounded-[2px]")} style={{ background: s.color }} />{s.label}
          </span>
        ))}
      </div>
    </div>
  );
}

/** Horizontal share bars for "top N" breakdowns. */
export function BarList({
  items, className, color = "var(--accent)",
}: { items: { label: string; value: number; hint?: string }[]; className?: string; color?: string }) {
  const max = Math.max(1, ...items.map((i) => Math.abs(i.value)));
  return (
    <ul className={cn("space-y-2.5", className)}>
      {items.map((item) => (
        <li key={item.label}>
          <div className="mb-1 flex items-baseline justify-between gap-3 text-[13px]">
            <span className="truncate text-ink-2">{item.label}</span>
            <span className="num shrink-0 text-ink">{inr(item.value, { paise: false })}</span>
          </div>
          <div className="h-1.5 overflow-hidden rounded-full bg-surface-2">
            <div className="h-full rounded-full transition-[width] duration-700 ease-[var(--ease-out-expo)]" style={{ width: `${(Math.abs(item.value) / max) * 100}%`, background: color }} />
          </div>
        </li>
      ))}
    </ul>
  );
}

/** A single progress / utilisation meter (budget used, card limit, runway). */
export function Meter({ value, max, tone = "accent", className }: { value: number; max: number; tone?: "accent" | "pos" | "neg" | "warn"; className?: string }) {
  const ratio = max > 0 ? Math.min(1, Math.max(0, value / max)) : 0;
  const color = { accent: "var(--accent)", pos: "var(--pos)", neg: "var(--neg)", warn: "var(--warn)" }[tone];
  return (
    <div className={cn("h-1.5 overflow-hidden rounded-full bg-surface-2", className)} role="meter" aria-valuemin={0} aria-valuemax={max} aria-valuenow={value}>
      <div className="h-full rounded-full transition-[width] duration-700 ease-[var(--ease-out-expo)]" style={{ width: `${ratio * 100}%`, background: color }} />
    </div>
  );
}

export function Donut({
  segments, size = 132, thickness = 16, center,
}: { segments: { label: string; value: number; color: string }[]; size?: number; thickness?: number; center?: React.ReactNode }) {
  const total = segments.reduce((sum, s) => sum + Math.max(0, s.value), 0) || 1;
  const r = (size - thickness) / 2;
  const c = 2 * Math.PI * r;
  // Arc start positions: each segment begins where the previous ones end.
  const arcs = segments.map((s, i) => ({
    ...s,
    length: (Math.max(0, s.value) / total) * c,
    start: segments.slice(0, i).reduce((sum, p) => sum + (Math.max(0, p.value) / total) * c, 0),
  }));
  return (
    <div className="relative" style={{ width: size, height: size }}>
      <svg width={size} height={size} viewBox={`0 0 ${size} ${size}`} className="-rotate-90" role="img" aria-label={segments.map((s) => `${s.label} ${Math.round((s.value / total) * 100)}%`).join(", ")}>
        <circle cx={size / 2} cy={size / 2} r={r} fill="none" stroke="var(--surface-2)" strokeWidth={thickness} />
        {arcs.map((arc) => (
          <circle key={arc.label} cx={size / 2} cy={size / 2} r={r} fill="none" stroke={arc.color} strokeWidth={thickness}
            strokeDasharray={`${Math.max(0, arc.length - 2)} ${c}`} strokeDashoffset={-arc.start} strokeLinecap="butt" />
        ))}
      </svg>
      {center && <div className="absolute inset-0 flex flex-col items-center justify-center text-center">{center}</div>}
    </div>
  );
}
