"use client";

import { Keyboard } from "lucide-react";
import { Kbd } from "@/components/ui/card";
import { Dialog } from "@/components/ui/overlay";

export const SHORTCUT_CHORDS: { chord: string; href: string; label: string }[] = [
  { chord: "h", href: "/home", label: "Home" },
  { chord: "c", href: "/capture", label: "Capture" },
  { chord: "a", href: "/approvals", label: "Approvals" },
  { chord: "m", href: "/reminders", label: "Reminders" },
  { chord: "j", href: "/ledger", label: "Journal" },
  { chord: "l", href: "/ledger/accounts", label: "Chart of accounts" },
  { chord: "r", href: "/reports", label: "Reports" },
  { chord: "p", href: "/payables", label: "Payables" },
  { chord: "i", href: "/receivables", label: "Receivables" },
  { chord: "o", href: "/copilot", label: "CA Copilot" },
  { chord: "g", href: "/org", label: "Organisation" },
  { chord: "s", href: "/settings", label: "Settings" },
];

const GLOBAL_SHORTCUTS: { label: string; keys: string[] }[] = [
  { label: "Open command palette", keys: ["⌘ / Ctrl", "K"] },
  { label: "Open voice or text capture", keys: ["Space"] },
  { label: "Show keyboard shortcuts", keys: ["?"] },
  { label: "Close modal, sheet, or menu", keys: ["Esc"] },
];

export function ShortcutsDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) {
  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      title={
        <span className="inline-flex items-center gap-2">
          <Keyboard className="h-4 w-4 text-accent" /> Keyboard shortcuts
        </span>
      }
      description="Navigate and capture without leaving the keyboard."
    >
      <div className="space-y-5">
        <div>
          <div className="eyebrow mb-2">Global</div>
          <ul className="divide-y divide-line rounded-[10px] border border-line bg-surface-2/40">
            {GLOBAL_SHORTCUTS.map((item) => (
              <li key={item.label} className="flex items-center justify-between gap-3 px-3 py-2 text-[13px]">
                <span className="text-ink-2">{item.label}</span>
                <span className="flex items-center gap-1">
                  {item.keys.map((k) => (
                    <Kbd key={k}>{k}</Kbd>
                  ))}
                </span>
              </li>
            ))}
          </ul>
        </div>

        <div>
          <div className="eyebrow mb-2">Go to page (press G then key)</div>
          <ul className="grid gap-1.5 sm:grid-cols-2">
            {SHORTCUT_CHORDS.map((item) => (
              <li key={item.href} className="flex items-center justify-between gap-2 rounded-[8px] border border-line px-2.5 py-1.5 text-[13px]">
                <span className="truncate text-ink-2">{item.label}</span>
                <span className="flex shrink-0 items-center gap-1 text-ink-3">
                  <Kbd>G</Kbd>
                  <span className="text-[11px]">then</span>
                  <Kbd>{item.chord.toUpperCase()}</Kbd>
                </span>
              </li>
            ))}
          </ul>
        </div>
      </div>
    </Dialog>
  );
}
