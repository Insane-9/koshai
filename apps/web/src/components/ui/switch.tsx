"use client";

import type { ButtonHTMLAttributes } from "react";
import { cn } from "@/lib/cn";

/** On/off control for a setting that takes effect immediately. Always pass an `aria-label` or label it. */
export function Switch({
  checked, onCheckedChange, busy = false, className, disabled, ...props
}: Omit<ButtonHTMLAttributes<HTMLButtonElement>, "onChange" | "role"> & { checked: boolean; onCheckedChange: (checked: boolean) => void; busy?: boolean }) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-busy={busy || undefined}
      disabled={disabled || busy}
      onClick={() => onCheckedChange(!checked)}
      className={cn(
        "relative inline-flex h-5 w-9 shrink-0 items-center rounded-full border transition-colors disabled:opacity-50",
        checked ? "border-pos bg-pos" : "border-line-strong bg-surface-3",
        className,
      )}
      {...props}
    >
      <span
        aria-hidden="true"
        className={cn("h-3.5 w-3.5 rounded-full shadow-sm transition-transform", checked ? "translate-x-[18px] bg-ink-inverse" : "translate-x-[3px] bg-ink-3")}
      />
    </button>
  );
}
