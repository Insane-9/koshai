import { CircleHelp, Monitor, Smartphone, Tablet, Terminal } from "lucide-react";
import { cn } from "@/lib/cn";
import type { DeviceKind } from "@/lib/user-agent";

const ICONS = { desktop: Monitor, mobile: Smartphone, tablet: Tablet, machine: Terminal, unknown: CircleHelp } as const;

/** A small tile showing what kind of device a session or sign-in came from. */
export function DeviceIcon({ kind, className }: { kind: DeviceKind; className?: string }) {
  const Icon = ICONS[kind];
  return (
    <span className={cn("flex h-9 w-9 shrink-0 items-center justify-center rounded-[9px] border border-line bg-surface-2 text-ink-2", className)} aria-hidden="true">
      <Icon className="h-[18px] w-[18px]" strokeWidth={1.8} />
    </span>
  );
}
