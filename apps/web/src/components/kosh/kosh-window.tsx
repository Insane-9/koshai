"use client";

import { Ear, History, SlidersHorizontal, SquarePen, X } from "lucide-react";
import { Dialog as RDialog } from "radix-ui";
import { useState } from "react";
import { Select } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { MiraMark } from "@/components/brand";
import { cn } from "@/lib/cn";
import { useKeyboard } from "@/lib/use-keyboard";
import { MIRA_LANGUAGES, MIRA_VOICES } from "@/lib/kosh";
import { KoshConversation } from "./conversation";
import { KoshHistory } from "./history";
import { useKosh } from "./kosh-context";
import { MiraOrb } from "./mira-orb";

const WAKE_TEXT = {
  off: "Say “Hey Mira” with this tab open and I'll start listening.",
  listening: "Listening for “Hey Mira” while this tab is in front.",
  paused: "On. I listen for “Hey Mira” whenever we are not already talking.",
  resting: "I heard a lot of talk without my name, so I stopped listening to save credit. Touch the screen to start again.",
  blocked: "The browser blocked the microphone. Allow it in site settings, then switch this off and on.",
  unsupported: "This needs a Sarvam API key.",
} as const;

export function KoshSettings() {
  const kosh = useKosh();
  return (
    <div className="space-y-3 rounded-[14px] border border-line bg-surface p-3.5 text-[13px]">
      <div className="flex items-center justify-between gap-4 border-b border-line pb-3">
        <label htmlFor="mira-language"><span className="block font-medium text-ink">Answer me in</span><span className="block text-ink-3">Speak or type any of these; I understand them all.</span></label>
        <div className="w-44 shrink-0"><Select id="mira-language" value={kosh.language} onChange={(e) => kosh.setLanguage(e.target.value)}>
          {MIRA_LANGUAGES.map(([code, name]) => <option key={code} value={code}>{name}</option>)}
        </Select></div>
      </div>
      <label className="flex items-center justify-between gap-4">
        <span><span className="block font-medium text-ink">Answer me aloud</span><span className="block text-ink-3">When you speak, I speak back.</span></span>
        <Switch aria-label="Answer me aloud" checked={kosh.voiceReplies} onCheckedChange={kosh.setVoiceReplies} />
      </label>
      <div className="flex items-center justify-between gap-4">
        <label htmlFor="mira-voice"><span className="block font-medium text-ink">Mira’s voice</span><span className="block text-ink-3">In English and Hinglish. Other languages have a voice of their own.</span></label>
        <div className="w-44 shrink-0"><Select id="mira-voice" value={kosh.speaker} onChange={(e) => kosh.setSpeaker(e.target.value)}>
          {MIRA_VOICES.map(([id, name]) => <option key={id} value={id}>{name}</option>)}
        </Select></div>
      </div>
      <label className="flex items-center justify-between gap-4 border-t border-line pt-3">
        <span><span className="block font-medium text-ink">Let me check my words first</span><span className="block text-ink-3">The microphone writes in the message box and you press send.</span></span>
        <Switch aria-label="Let me check my words first" checked={kosh.checkFirst} onCheckedChange={kosh.setCheckFirst} />
      </label>
      <label className="flex items-center justify-between gap-4 border-t border-line pt-3">
        <span>
          <span className="flex items-center gap-1.5 font-medium text-ink"><Ear className="h-3.5 w-3.5" /> “Hey Mira”</span>
          <span className="block text-ink-3">{WAKE_TEXT[kosh.wake]}</span>
          {kosh.wake !== "unsupported" && (
            <span className="mt-1 block text-[12px] text-ink-3">
              When someone near the microphone talks, that short clip goes to Sarvam to check for the phrase, then it is dropped. It uses about ₹0.49 of credit per minute of talking; silence is free.
            </span>
          )}
        </span>
        <Switch aria-label="Listen for Hey Mira" checked={kosh.wakeEnabled} disabled={kosh.wake === "unsupported"} onCheckedChange={kosh.setWakeEnabled} />
      </label>
    </div>
  );
}

export type KoshPanel = "settings" | "history" | null;

/** What sits under the header: past conversations take the whole space, settings sit above the conversation. */
export function KoshBody({ panel, onPanel, autoFocus = false }: { panel: KoshPanel; onPanel: (panel: KoshPanel) => void; autoFocus?: boolean }) {
  if (panel === "history") return <KoshHistory onDone={() => onPanel(null)} />;
  return (
    <>
      {panel === "settings" && <div className="animate-rise px-5 pb-3"><KoshSettings /></div>}
      <KoshConversation autoFocus={autoFocus} />
    </>
  );
}

export function KoshHeaderActions({ panel, onPanel }: { panel: KoshPanel; onPanel: (panel: KoshPanel) => void }) {
  const kosh = useKosh();
  const action = "rounded-[8px] p-1.5 text-ink-3 hover:bg-surface-2 hover:text-ink";
  return (
    <>
      {kosh.messages.length > 0 && <button type="button" onClick={() => { kosh.reset(); onPanel(null); }} className={action} aria-label="New conversation" title="New conversation"><SquarePen className="h-4 w-4" /></button>}
      <button type="button" onClick={() => onPanel(panel === "history" ? null : "history")} aria-expanded={panel === "history"} className={cn(action, panel === "history" && "bg-surface-2 text-ink")} aria-label="Past conversations" title="Past conversations"><History className="h-4 w-4" /></button>
      <button type="button" onClick={() => onPanel(panel === "settings" ? null : "settings")} aria-expanded={panel === "settings"} className={cn(action, panel === "settings" && "bg-surface-2 text-ink")} aria-label="Voice settings" title="Voice settings"><SlidersHorizontal className="h-4 w-4" /></button>
    </>
  );
}

export function KoshWindow() {
  const kosh = useKosh();
  const [panel, setPanel] = useState<KoshPanel>(null);
  const keyboard = useKeyboard();
  return (
    <>
      {!kosh.isOpen && (
        <MiraOrb />
      )}
      <RDialog.Root open={kosh.isOpen} onOpenChange={(next) => { if (next) kosh.open(); else { setPanel(null); kosh.close(); } }}>
        <RDialog.Portal>
          <RDialog.Overlay className="fixed inset-0 z-50 bg-black/40 backdrop-blur-[3px] data-[state=closed]:animate-fade-out data-[state=open]:animate-fade" />
          <RDialog.Content onOpenAutoFocus={(e) => e.preventDefault()}
            // On an iPhone the keyboard lies over the page: stand on top of it, in the height that is left.
            style={keyboard.covers ? { bottom: keyboard.covers, height: keyboard.left - 8 } : undefined}
            className="fixed inset-x-0 bottom-0 z-50 mx-auto flex h-[min(720px,92dvh)] w-full max-w-[640px] flex-col transition-[bottom,height] duration-200 ease-out rounded-t-[22px] border border-line bg-bg shadow-lg outline-none data-[state=closed]:animate-[dock-out_0.18s_ease-in_both] data-[state=open]:animate-[dock-in_0.4s_var(--ease-out-expo)] sm:bottom-6 sm:rounded-[22px]">
            <div className="flex items-center justify-between px-5 pb-2 pt-4">
              <RDialog.Title className="flex items-center gap-2 text-[15px] font-semibold text-ink">
                <MiraMark size={26} dotClassName={kosh.phase === "recording" ? "fill-accent" : kosh.speaking ? "fill-info" : "fill-pos"} /> Mira
              </RDialog.Title>
              <RDialog.Description className="sr-only">Log a transaction or ask about your business. Nothing is recorded until you confirm it.</RDialog.Description>
              <div className="flex items-center gap-1">
                <KoshHeaderActions panel={panel} onPanel={setPanel} />
                <RDialog.Close className="rounded-[8px] p-1.5 text-ink-3 hover:bg-surface-2 hover:text-ink" aria-label="Close"><X className="h-4 w-4" /></RDialog.Close>
              </div>
            </div>
            <KoshBody panel={panel} onPanel={setPanel} autoFocus />
          </RDialog.Content>
        </RDialog.Portal>
      </RDialog.Root>
    </>
  );
}
