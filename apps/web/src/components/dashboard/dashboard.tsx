"use client";

import { LayoutDashboard } from "lucide-react";
import { useCallback, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode } from "react";
import { cn } from "@/lib/cn";
import { fillRows } from "@/lib/dashboard/rows";
import type { DashboardSpec, WidgetInfo, WidgetSize, WidgetSpec } from "@/lib/dashboard/spec";
import { activeVersion, layoutKey, readStore, type VersionStore } from "@/lib/dashboard/versions";
import { useSession } from "@/lib/session";
import { useStored } from "@/lib/use-stored";
import { DashboardStudio } from "./studio";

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

/** A dashboard its owner can rearrange by chatting. The layout is a browser preference: no API is involved. */
export function Dashboard({ id, name, widgets, className }: { id: string; name: string; widgets: DashboardWidget[]; className?: string }) {
  const { session } = useSession();
  const [open, setOpen] = useState(false);
  const [raw, setRaw] = useStored(layoutKey(session?.workspace?.id ?? "none", session?.user.id ?? "none", id), "");
  const store = useMemo(() => readStore(raw, widgets), [raw, widgets]);
  const save = useCallback((next: VersionStore) => setRaw(JSON.stringify(next)), [setRaw]);
  const active = activeVersion(store);
  return (
    <section aria-label={`${name} dashboard`} className={className}>
      <div className="mb-2.5 flex justify-end print:hidden">
        <button type="button" onClick={() => setOpen(true)} className="inline-flex h-7 items-center gap-1.5 rounded-full px-2.5 text-[12.5px] font-medium text-ink-3 hover:bg-surface-2 hover:text-ink">
          <LayoutDashboard className="h-3.5 w-3.5" /> Customise
          {store.versions.length > 1 && <span className="num rounded-full bg-surface-2 px-1.5 text-[11px]">v{active.number}</span>}
        </button>
      </div>
      <DashboardGrid spec={active.spec} widgets={widgets} />
      {open && <DashboardStudio name={name} widgets={widgets} store={store} onStore={save} onClose={() => setOpen(false)} />}
    </section>
  );
}
