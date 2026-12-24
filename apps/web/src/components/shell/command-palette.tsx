"use client";

import { Command } from "cmdk";
import { Bot, Info, Keyboard, LogOut, Mic, Moon, PenLine, Search, Sun } from "lucide-react";
import { useRouter } from "next/navigation";
import { Dialog as RDialog } from "radix-ui";
import { useState } from "react";
import { Kbd } from "@/components/ui/card";
import { useTheme } from "@/components/theme";
import { useSession } from "@/lib/session";
import { useKosh } from "@/components/kosh/kosh-context";
import { SECONDARY, visibleNav } from "./nav";

const itemClass =
  "flex cursor-pointer select-none items-center gap-3 rounded-[9px] px-3 py-2.5 text-sm text-ink-2 data-[selected=true]:bg-surface-2 data-[selected=true]:text-ink";

/** ⌘K: jump anywhere, start a capture, or hand a question to the CA Copilot. */
export function CommandPalette({ open, onOpenChange, onCapture, onShortcuts }: { open: boolean; onOpenChange: (open: boolean) => void; onCapture: () => void; onShortcuts?: () => void }) {
  const router = useRouter();
  const { can, signOut } = useSession();
  const kosh = useKosh();
  const { resolved, setTheme } = useTheme();
  const [query, setQuery] = useState("");

  const setOpen = (next: boolean) => {
    if (!next) setQuery(""); // start clean next time
    onOpenChange(next);
  };
  const go = (href: string) => {
    setOpen(false);
    router.push(href);
  };
  const groups = visibleNav(can);

  return (
    <RDialog.Root open={open} onOpenChange={setOpen}>
      <RDialog.Portal>
        <RDialog.Overlay className="fixed inset-0 z-50 bg-black/40 backdrop-blur-[2px] data-[state=closed]:animate-fade-out data-[state=open]:animate-fade" />
        <RDialog.Content className="fixed left-1/2 top-[14vh] z-50 w-[calc(100vw-2rem)] max-w-xl -translate-x-1/2 overflow-hidden rounded-[16px] border border-line bg-surface shadow-lg outline-none data-[state=closed]:animate-pop-out data-[state=open]:animate-pop">
          <RDialog.Title className="sr-only">Command palette</RDialog.Title>
          <RDialog.Description className="sr-only">Search pages and actions</RDialog.Description>
          <Command label="Command palette" loop>
            <div className="flex items-center gap-3 border-b border-line px-4">
              <Search className="h-4 w-4 shrink-0 text-ink-3" />
              <Command.Input value={query} onValueChange={setQuery} placeholder="Jump to, or ask the copilot…" className="h-12 w-full bg-transparent text-[15px] text-ink outline-none placeholder:text-ink-3" />
              <Kbd>Esc</Kbd>
            </div>
            <Command.List className="max-h-[52vh] overflow-y-auto p-2">
              <Command.Empty className="px-3 py-8 text-center text-sm text-ink-3">Nothing matches. Press Enter to ask the copilot.</Command.Empty>

              <Command.Group heading="Actions" className="[&_[cmdk-group-heading]]:eyebrow [&_[cmdk-group-heading]]:px-3 [&_[cmdk-group-heading]]:py-1.5">
                {can("capture.create") && (
                  <Command.Item className={itemClass} keywords={["voice", "speak", "expense", "log", "capture", "ask", "assistant"]} onSelect={() => { setOpen(false); setTimeout(onCapture, 0); }}>
                    <Mic className="h-4 w-4 text-accent" /> Talk to Mira <span className="ml-auto"><Kbd>Space</Kbd></span>
                  </Command.Item>
                )}
                {can("ledger.journal.create") && (
                  <Command.Item className={itemClass} keywords={["journal", "entry", "voucher"]} onSelect={() => go("/ledger?new=1")}>
                    <PenLine className="h-4 w-4" /> New journal entry
                  </Command.Item>
                )}
                {can("copilot.ask") && query.trim().length > 3 && (
                  <Command.Item className={itemClass} value={`ask ${query}`} onSelect={() => { kosh.send(query); go("/copilot"); }}>
                    <Bot className="h-4 w-4 text-accent" /> Ask the CA Copilot: <span className="truncate text-ink">“{query.trim()}”</span>
                  </Command.Item>
                )}
              </Command.Group>

              {groups.map((group) => (
                <Command.Group key={group.label ?? "main"} heading={group.label ?? "Go to"} className="[&_[cmdk-group-heading]]:eyebrow [&_[cmdk-group-heading]]:px-3 [&_[cmdk-group-heading]]:py-1.5">
                  {group.items.map((item) => (
                    <Command.Item key={item.href} className={itemClass} keywords={item.keywords?.split(" ")} onSelect={() => go(item.href)}>
                      <item.icon className="h-4 w-4" /> {item.label}
                    </Command.Item>
                  ))}
                </Command.Group>
              ))}

              <Command.Group heading="Account" className="[&_[cmdk-group-heading]]:eyebrow [&_[cmdk-group-heading]]:px-3 [&_[cmdk-group-heading]]:py-1.5">
                {SECONDARY.map((item) => (
                  <Command.Item key={item.href} className={itemClass} keywords={item.keywords?.split(" ")} onSelect={() => go(item.href)}>
                    <item.icon className="h-4 w-4" /> {item.label}
                  </Command.Item>
                ))}
                <Command.Item className={itemClass} keywords={["theme", "dark", "light"]} onSelect={() => { setTheme(resolved === "dark" ? "light" : "dark"); setOpen(false); }}>
                  {resolved === "dark" ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />} Switch to {resolved === "dark" ? "light" : "dark"} theme
                </Command.Item>
                <Command.Item className={itemClass} keywords={["about", "team", "developer", "mira", "contact"]} onSelect={() => go("/settings?tab=about")}>
                  <Info className="h-4 w-4" /> About KoshAI
                </Command.Item>
                {onShortcuts && (
                  <Command.Item className={itemClass} keywords={["shortcuts", "hotkeys", "keys", "help"]} onSelect={() => { setOpen(false); setTimeout(onShortcuts, 0); }}>
                    <Keyboard className="h-4 w-4" /> Keyboard shortcuts <span className="ml-auto"><Kbd>?</Kbd></span>
                  </Command.Item>
                )}
                <Command.Item className={itemClass} keywords={["logout", "sign out", "lock"]} onSelect={() => void signOut()}>
                  <LogOut className="h-4 w-4" /> Sign out
                </Command.Item>
              </Command.Group>
            </Command.List>
          </Command>
        </RDialog.Content>
      </RDialog.Portal>
    </RDialog.Root>
  );
}
