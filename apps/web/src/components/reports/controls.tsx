"use client";

import Link from "next/link";
import { useId, type ReactNode } from "react";
import { Input, Select } from "@/components/ui/input";
import { Segmented } from "@/components/ui/overlay";
import { cn } from "@/lib/cn";
import type { AsOfState, EntityState, PeriodState } from "./params";
import { AS_OF_PRESETS, isIsoDate, matchAsOf, PERIOD_PRESETS, resolveAsOf, type AsOfPreset, type PeriodPreset } from "./periods";

/** One labelled control in a report's filter bar. */
export function Control({ label, className, children }: { label: string; className?: string; children: (id: string) => ReactNode }) {
  const id = useId();
  return (
    <div className={cn("min-w-0", className)}>
      <label htmlFor={id} className="mb-1 block text-[11px] font-semibold uppercase tracking-wider text-ink-3">{label}</label>
      {children(id)}
    </div>
  );
}

/** A labelled set of buttons (a segmented choice) in the filter bar. */
export function ControlGroup({ label, className, children }: { label: string; className?: string; children: ReactNode }) {
  const id = useId();
  return (
    <div role="group" aria-labelledby={id} className={cn("min-w-0", className)}>
      <div id={id} className="mb-1 text-[11px] font-semibold uppercase tracking-wider text-ink-3">{label}</div>
      {children}
    </div>
  );
}

/** A navigation link that looks like a secondary button (drill-downs and empty-state actions). */
export function ButtonLink({ href, icon, children, className }: { href: string; icon?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <Link href={href} className={cn("inline-flex h-9 items-center gap-2 whitespace-nowrap rounded-[8px] border border-line-strong bg-surface px-3.5 text-sm font-medium text-ink shadow-sm transition-colors hover:bg-surface-2", className)}>
      {icon}{children}
    </Link>
  );
}

/** Preset periods plus an editable range. Editing either date turns the selection into "Custom". */
export function PeriodControl({ state }: { state: PeriodState }) {
  const { preset, period, error, setPreset, setRange } = state;
  return (
    <>
      <Control label="Period">
        {(id) => (
          <>
            {/* Buttons where there is room for six of them; a native picker on small screens. */}
            <div role="group" aria-label="Period" className="hidden xl:block">
              <Segmented<PeriodPreset> value={preset} onChange={setPreset} options={PERIOD_PRESETS.map((p) => ({ value: p.key, label: p.label }))} />
            </div>
            <Select id={id} value={preset} onChange={(e) => setPreset(e.target.value as PeriodPreset)} className="w-40 xl:hidden">
              {PERIOD_PRESETS.map((p) => <option key={p.key} value={p.key}>{p.label}</option>)}
            </Select>
          </>
        )}
      </Control>
      <Control label="From">
        {(id) => (
          <Input id={id} type="date" value={period.from} max={period.to} aria-invalid={Boolean(error)} className="num w-[9.5rem]"
            onChange={(e) => { if (isIsoDate(e.target.value)) setRange({ from: e.target.value }); }} />
        )}
      </Control>
      <Control label="To">
        {(id) => (
          <Input id={id} type="date" value={period.to} min={period.from} aria-invalid={Boolean(error)} className="num w-[9.5rem]"
            onChange={(e) => { if (isIsoDate(e.target.value)) setRange({ to: e.target.value }); }} />
        )}
      </Control>
    </>
  );
}

/** A single reporting date, with the dates accountants actually ask for one click away. */
export function AsOfControl({ state }: { state: AsOfState }) {
  const { asOf, setAsOf } = state;
  const preset = matchAsOf(asOf);
  return (
    <>
      <Control label="As of">
        {(id) => (
          <Select id={id} value={preset} className="w-48"
            onChange={(e) => { const next = e.target.value as AsOfPreset; if (next !== "custom") setAsOf(resolveAsOf(next)); }}>
            {AS_OF_PRESETS.map((p) => <option key={p.key} value={p.key} disabled={p.key === "custom" && preset !== "custom"}>{p.label}</option>)}
          </Select>
        )}
      </Control>
      <Control label="Date">
        {(id) => (
          <Input id={id} type="date" value={asOf} className="num w-[9.5rem]"
            onChange={(e) => { if (isIsoDate(e.target.value)) setAsOf(e.target.value); }} />
        )}
      </Control>
    </>
  );
}

/** Rendered only when the workspace has more than one legal entity (and the reader may list them). */
export function EntityControl({ state }: { state: EntityState }) {
  if (state.options.length === 0) return null;
  return (
    <Control label="Entity">
      {(id) => (
        <Select id={id} value={state.entityId} onChange={(e) => state.setEntity(e.target.value)} className="w-56 max-w-full">
          <option value="">All entities (consolidated)</option>
          {state.options.map((entity) => <option key={entity.id} value={entity.id}>{entity.name}</option>)}
        </Select>
      )}
    </Control>
  );
}
