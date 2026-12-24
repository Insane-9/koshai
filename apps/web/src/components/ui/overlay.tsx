"use client";

import { X } from "lucide-react";
import { Dialog as RDialog, DropdownMenu as RMenu, Popover as RPopover, Tabs as RTabs } from "radix-ui";
import type { ComponentProps, ReactNode } from "react";
import { VoiceForm } from "@/components/voice/voice-form";
import { cn } from "@/lib/cn";
import { Leaving } from "./leaving";

/* ---------------------------------- Dialog ---------------------------------- */

interface DialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: ReactNode;
  description?: ReactNode;
  children: ReactNode;
  footer?: ReactNode;
  size?: "sm" | "md" | "lg" | "xl";
  /** Block closing by overlay click / Escape (e.g. while a recovery-code list is shown once). */
  dismissible?: boolean;
}

const dialogSizes = { sm: "max-w-sm", md: "max-w-lg", lg: "max-w-2xl", xl: "max-w-4xl" };

export function Dialog({ open, onOpenChange, title, description, children, footer, size = "md", dismissible = true }: DialogProps) {
  return (
    <RDialog.Root open={open} onOpenChange={(next) => (dismissible || next ? onOpenChange(next) : undefined)}>
      <RDialog.Portal>
        <RDialog.Overlay className="fixed inset-0 z-50 bg-black/45 backdrop-blur-[2px] data-[state=closed]:animate-fade-out data-[state=open]:animate-fade"><Leaving /></RDialog.Overlay>
        <RDialog.Content
          onInteractOutside={(e) => !dismissible && e.preventDefault()}
          onEscapeKeyDown={(e) => !dismissible && e.preventDefault()}
          className={cn(
            "fixed left-1/2 top-1/2 z-50 flex max-h-[88dvh] w-[calc(100vw-2rem)] -translate-x-1/2 -translate-y-1/2 flex-col rounded-[16px] border border-line bg-surface shadow-lg outline-none data-[state=closed]:animate-pop-out data-[state=open]:animate-pop",
            dialogSizes[size],
          )}
        >
          <Leaving />
          <div className="flex items-start justify-between gap-4 border-b border-line px-5 py-4">
            <div className="min-w-0">
              <RDialog.Title className="text-base font-semibold tracking-tight text-ink">{title}</RDialog.Title>
              {description ? (
                <RDialog.Description className="mt-1 text-[13px] leading-relaxed text-ink-3">{description}</RDialog.Description>
              ) : (
                <RDialog.Description className="sr-only">Dialog</RDialog.Description>
              )}
            </div>
            {dismissible && (
              <RDialog.Close className="-mr-1 -mt-1 rounded-[8px] p-1.5 text-ink-3 hover:bg-surface-2 hover:text-ink" aria-label="Close">
                <X className="h-4 w-4" />
              </RDialog.Close>
            )}
          </div>
          <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4"><VoiceForm title={typeof title === "string" ? title : ""}>{children}</VoiceForm></div>
          {footer && <div className="flex items-center justify-end gap-2 border-t border-line bg-surface-2/50 px-5 py-3 rounded-b-[16px]">{footer}</div>}
        </RDialog.Content>
      </RDialog.Portal>
    </RDialog.Root>
  );
}

/* ----------------------------------- Sheet ---------------------------------- */

interface SheetProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: ReactNode;
  description?: ReactNode;
  children: ReactNode;
  footer?: ReactNode;
  width?: "md" | "lg" | "xl";
}

const sheetWidths = { md: "sm:max-w-md", lg: "sm:max-w-xl", xl: "sm:max-w-3xl" };

/** Right-hand drawer for detail views and drill-downs: keeps the list in view behind it. */
export function Sheet({ open, onOpenChange, title, description, children, footer, width = "lg" }: SheetProps) {
  return (
    <RDialog.Root open={open} onOpenChange={onOpenChange}>
      <RDialog.Portal>
        <RDialog.Overlay className="fixed inset-0 z-50 bg-black/35 data-[state=closed]:animate-fade-out data-[state=open]:animate-fade"><Leaving /></RDialog.Overlay>
        <RDialog.Content
          className={cn(
            "fixed inset-y-0 right-0 z-50 flex w-full flex-col border-l border-line bg-surface shadow-lg outline-none data-[state=closed]:animate-[sheet-out_0.22s_ease-in_both] data-[state=open]:animate-[sheet-in_0.35s_var(--ease-out-expo)]",
            sheetWidths[width],
          )}
        >
          <Leaving />
          <div className="flex items-start justify-between gap-4 border-b border-line px-5 py-4">
            <div className="min-w-0">
              <RDialog.Title className="truncate text-base font-semibold tracking-tight text-ink">{title}</RDialog.Title>
              {description ? (
                <RDialog.Description className="mt-0.5 text-[13px] text-ink-3">{description}</RDialog.Description>
              ) : (
                <RDialog.Description className="sr-only">Details</RDialog.Description>
              )}
            </div>
            <RDialog.Close className="-mr-1 rounded-[8px] p-1.5 text-ink-3 hover:bg-surface-2 hover:text-ink" aria-label="Close">
              <X className="h-4 w-4" />
            </RDialog.Close>
          </div>
          <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4"><VoiceForm title={typeof title === "string" ? title : ""}>{children}</VoiceForm></div>
          {footer && <div className="flex items-center justify-end gap-2 border-t border-line bg-surface-2/50 px-5 py-3">{footer}</div>}
        </RDialog.Content>
      </RDialog.Portal>
    </RDialog.Root>
  );
}

/* ------------------------------- Dropdown menu ------------------------------ */

export const Menu = RMenu.Root;
export const MenuTrigger = RMenu.Trigger;

export function MenuContent({ className, align = "end", sideOffset = 6, ...props }: ComponentProps<typeof RMenu.Content>) {
  return (
    <RMenu.Portal>
      <RMenu.Content
        align={align}
        sideOffset={sideOffset}
        className={cn("z-50 min-w-48 rounded-[12px] border border-line bg-surface p-1 shadow-lg data-[state=closed]:animate-pop-out data-[state=open]:animate-pop", className)}
        {...props}
      />
    </RMenu.Portal>
  );
}

export function MenuItem({ className, tone, ...props }: ComponentProps<typeof RMenu.Item> & { tone?: "danger" }) {
  return (
    <RMenu.Item
      className={cn(
        "flex cursor-pointer select-none items-center gap-2.5 rounded-[8px] px-2.5 py-1.5 text-[13.5px] outline-none data-[disabled]:cursor-not-allowed data-[disabled]:opacity-45 data-[highlighted]:bg-surface-2",
        tone === "danger" ? "text-neg" : "text-ink",
        className,
      )}
      {...props}
    />
  );
}

export function MenuLabel({ className, ...props }: ComponentProps<typeof RMenu.Label>) {
  return <RMenu.Label className={cn("px-2.5 pb-1 pt-1.5 text-[11px] font-semibold uppercase tracking-wider text-ink-3", className)} {...props} />;
}

export function MenuSeparator() {
  return <RMenu.Separator className="my-1 h-px bg-line" />;
}

/* ---------------------------------- Popover --------------------------------- */

export const Popover = RPopover.Root;
export const PopoverTrigger = RPopover.Trigger;

export function PopoverContent({ className, align = "end", sideOffset = 8, ...props }: ComponentProps<typeof RPopover.Content>) {
  return (
    <RPopover.Portal>
      <RPopover.Content
        align={align}
        sideOffset={sideOffset}
        className={cn("z-50 rounded-[14px] border border-line bg-surface shadow-lg outline-none data-[state=closed]:animate-pop-out data-[state=open]:animate-pop", className)}
        {...props}
      />
    </RPopover.Portal>
  );
}

/* ----------------------------------- Tabs ----------------------------------- */

export const Tabs = RTabs.Root;

/**
 * A strip of tabs or tab-like links. It scrolls sideways on a phone without showing a scrollbar, and the
 * hairline is drawn inside the strip so the marker can sit on it without being cut off.
 */
export const tabStrip = "flex gap-1 overflow-x-auto overflow-y-hidden shadow-[inset_0_-1px_0_var(--line)] [scrollbar-width:none] [&::-webkit-scrollbar]:hidden";

const TAB = "group/tab relative flex h-10 shrink-0 items-center whitespace-nowrap px-3 text-sm font-medium outline-none transition-colors "
  // The marker: a short rounded bar in the accent colour.
  + "after:absolute after:inset-x-3 after:bottom-0 after:h-[2.5px] after:rounded-t-full after:bg-accent after:transition-[opacity,scale] after:duration-200 "
  // Hover and keyboard focus share one soft pill behind the label, instead of an outline around it.
  + "before:absolute before:inset-x-0.5 before:bottom-2 before:top-1 before:-z-10 before:rounded-[8px] before:transition-colors isolate focus-visible:outline-none "
  + "hover:before:bg-surface-2 focus-visible:before:bg-accent-soft ";
/** For links that look like tabs (the report strip). */
export const tabLink = (active: boolean) => cn(TAB, active ? "text-ink after:scale-x-100 after:opacity-100" : "text-ink-3 after:scale-x-50 after:opacity-0 hover:text-ink");

export function TabsList({ className, ...props }: ComponentProps<typeof RTabs.List>) {
  return <RTabs.List className={cn(tabStrip, className)} {...props} />;
}

export function TabsTrigger({ className, ...props }: ComponentProps<typeof RTabs.Trigger>) {
  return (
    <RTabs.Trigger
      className={cn(
        TAB,
        "text-ink-3 after:scale-x-50 after:opacity-0 hover:text-ink data-[state=active]:text-ink data-[state=active]:after:scale-x-100 data-[state=active]:after:opacity-100",
        className,
      )}
      {...props}
    />
  );
}

export function TabsContent({ className, ...props }: ComponentProps<typeof RTabs.Content>) {
  return <RTabs.Content className={cn("animate-rise outline-none", className)} {...props} />;
}

/* -------------------------------- Segmented --------------------------------- */

export function Segmented<T extends string>({
  value, onChange, options, className, size = "md",
}: { value: T; onChange: (value: T) => void; options: { value: T; label: ReactNode }[]; className?: string; size?: "sm" | "md" }) {
  return (
    <div role="radiogroup" className={cn("inline-flex max-w-full overflow-x-auto overflow-y-hidden rounded-[9px] border border-line bg-surface-2 p-0.5 [scrollbar-width:none]", className)}>
      {options.map((option) => (
        <button
          key={option.value}
          type="button"
          role="radio"
          aria-checked={value === option.value}
          onClick={() => onChange(option.value)}
          className={cn(
            "shrink-0 whitespace-nowrap rounded-[7px] px-3 font-medium transition-colors",
            size === "sm" ? "h-7 text-[12.5px]" : "h-8 text-[13px]",
            value === option.value ? "bg-surface text-ink shadow-sm" : "text-ink-3 hover:text-ink",
          )}
        >
          {option.label}
        </button>
      ))}
    </div>
  );
}
