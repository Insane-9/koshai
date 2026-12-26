"use client";

import { Tooltip as RTooltip } from "radix-ui";
import type { ReactNode } from "react";

export function TooltipProvider({ children }: { children: ReactNode }) {
  return <RTooltip.Provider delayDuration={250} skipDelayDuration={150}>{children}</RTooltip.Provider>;
}

export function Tooltip({ content, children, side = "top", off = false }: { content: ReactNode; children: ReactNode; side?: "top" | "bottom" | "left" | "right"; off?: boolean }) {
  if (!content) return <>{children}</>;
  return (
    <RTooltip.Root {...(off ? { open: false } : {})}>
      <RTooltip.Trigger asChild>{children}</RTooltip.Trigger>
      <RTooltip.Portal>
        <RTooltip.Content
          side={side}
          sideOffset={6}
          className="z-[60] max-w-xs rounded-[8px] bg-ink px-2.5 py-1.5 text-xs leading-relaxed text-ink-inverse shadow-md data-[state=closed]:animate-fade-out data-[state=delayed-open]:animate-pop"
        >
          {content}
        </RTooltip.Content>
      </RTooltip.Portal>
    </RTooltip.Root>
  );
}
