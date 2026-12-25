"use client";

import { useLayoutEffect, useRef, type CSSProperties, type ReactNode } from "react";
import { cn } from "@/lib/cn";
import { fillRows } from "@/lib/dashboard/rows";
import type { DashboardSpec, WidgetInfo, WidgetSize, WidgetSpec } from "@/lib/dashboard/spec";

export interface DashboardWidget extends WidgetInfo {
  /** Draw the widget with the chosen title, view and row count. Return null when there is nothing to show. */
  render: (choice: { title: string; view: string | undefined; count: number; size: WidgetSize }) => ReactNode;
}

const SPAN: Record<WidgetSize, string> = {
  quarter: "col-span-12 sm:col-span-6", third: "col-span-12 lg:col-span-6", half: "col-span-12 lg:col-span-6", wide: "col-span-12", full: "col-span-12",
};

/** Slide widgets to their new places when the layout changes, so it is clear what moved. */
function useGlide(layout: string) {
  const grid = useRef<HTMLDivElement>(null);
  const places = useRef(new Map<string, { x: number; y: number }>());
  useLayoutEffect(() => {
    const still = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const next = new Map<string, { x: number; y: number }>();
    for (const el of grid.current?.children ?? []) {
      if (!(el instanceof HTMLElement) || !el.dataset.widget) continue;
      const now = { x: el.offsetLeft, y: el.offsetTop };
      const was = places.current.get(el.dataset.widget);
      next.set(el.dataset.widget, now);
      if (still || places.current.size === 0) continue;
      const timing = { duration: 420, easing: "cubic-bezier(0.16, 1, 0.3, 1)" };
      if (!was) el.animate([{ opacity: 0, transform: "scale(0.97)" }, { opacity: 1, transform: "none" }], timing);
      else if (was.x !== now.x || was.y !== now.y) el.animate([{ transform: `translate(${was.x - now.x}px, ${was.y - now.y}px)` }, { transform: "none" }], timing);
    }
    places.current = next;
  }, [layout]);
  return grid;
}

export function DashboardGrid({ spec, widgets }: { spec: DashboardSpec; widgets: DashboardWidget[] }) {
  const grid = useGlide(JSON.stringify(spec));
  const draw = (w: WidgetSpec): { w: WidgetSpec; node: ReactNode }[] => {
    const def = widgets.find((d) => d.id === w.id);
    const node = w.visible && def ? def.render({ title: w.title ?? def.title, view: w.view, count: w.count ?? def.count?.initial ?? 0, size: w.size }) : null;
    return node ? [{ w, node }] : [];
  };
  const cells = spec.widgets.flatMap(draw);
  const spans = fillRows(cells.map((c) => c.w.size));
  return (
    <div ref={grid} className={cn("relative grid grid-cols-12", spec.density === "compact" ? "gap-2.5" : "gap-4 xl:gap-5")}>
      {cells.map(({ w, node }, i) => (
        <div key={w.id} data-widget={w.id} data-tone={w.tone} style={{ "--span": spans[i] } as CSSProperties} className={cn("min-w-0 *:h-full xl:[grid-column:span_var(--span)]", SPAN[w.size])}>{node}</div>
      ))}
    </div>
  );
}
