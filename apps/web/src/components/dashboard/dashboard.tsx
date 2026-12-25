"use client";

import { LayoutDashboard } from "lucide-react";
import { useCallback, useMemo, useState } from "react";
import { activeVersion, layoutKey, readStore, type VersionStore } from "@/lib/dashboard/versions";
import { useSession } from "@/lib/session";
import { useStored } from "@/lib/use-stored";
import { DashboardGrid, type DashboardWidget } from "./grid";
import { DashboardStudio } from "./studio";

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
