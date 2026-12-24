"use client";

import { ArrowUp, Check, RotateCcw, ShieldCheck, Trash2, Undo2, X } from "lucide-react";
import { Dialog as RDialog } from "radix-ui";
import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/card";
import { ConfirmDialog } from "@/components/ui/confirm";
import { Leaving } from "@/components/ui/leaving";
import { Segmented } from "@/components/ui/overlay";
import { DictateButton } from "@/components/voice/dictate-button";
import { api } from "@/lib/api";
import { cn } from "@/lib/cn";
import { interpretLayout } from "@/lib/dashboard/agent";
import { applyCommands } from "@/lib/dashboard/assist";
import { sameSpec, type DashboardSpec } from "@/lib/dashboard/spec";
import { activeVersion, addVersion, deleteVersion, switchVersion, type VersionStore } from "@/lib/dashboard/versions";
import { fmtDateTime } from "@/lib/format";
import { useSession } from "@/lib/session";
import { DashboardGrid, type DashboardWidget } from "./dashboard";

interface Line { id: number; who: "you" | "agent"; text: string; refused?: boolean }

export function DashboardStudio({ name, widgets, store, onStore, onClose }: {
  name: string; widgets: DashboardWidget[]; store: VersionStore; onStore: (next: VersionStore) => void; onClose: () => void;
}) {
  const { session } = useSession();
  const sarvam = session?.ai_provider === "sarvam";
  const [thinking, setThinking] = useState(false);
  const active = activeVersion(store);
  const [viewing, setViewing] = useState(active.id);
  const [draft, setDraft] = useState<DashboardSpec | null>(null);
  const [past, setPast] = useState<{ spec: DashboardSpec | null; changes: string[] }[]>([]);
  const [changes, setChanges] = useState<string[]>([]);
  const [lines, setLines] = useState<Line[]>([{ id: 0, who: "agent", text: `Tell me how you'd like ${name} to look. I'll show a preview, and nothing changes until you keep it.` }]);
  const [text, setText] = useState("");
  const [removing, setRemoving] = useState<string | null>(null);
  const [pane, setPane] = useState<"chat" | "preview">("chat");
  const end = useRef<HTMLDivElement>(null);
  useEffect(() => { end.current?.scrollIntoView({ block: "end", behavior: "smooth" }); }, [lines.length]);

  const viewed = store.versions.find((v) => v.id === viewing) ?? active;
  const shown = draft ?? viewed.spec;
  const target = store.versions.find((v) => v.id === removing);
  const say = (...items: Omit<Line, "id">[]) => setLines((all) => [...all, ...items.map((item, i) => ({ ...item, id: all.length + i }))].slice(-80));
  const clearDraft = () => { setDraft(null); setPast([]); setChanges([]); };

  const keep = (): string => {
    if (!draft || sameSpec(draft, viewed.spec)) return "There's nothing new to keep yet. Ask me for a change first.";
    try {
      const next = addVersion(store, draft, changes.join("; "), crypto.randomUUID(), new Date().toISOString());
      onStore(next);
      setViewing(next.active);
      clearDraft();
      return `Saved as version ${activeVersion(next).number}, and it's in use now.`;
    } catch (err) {
      return err instanceof Error ? err.message : "That could not be saved.";
    }
  };
  const undo = (): string => {
    const last = past.at(-1);
    if (!last) return "There's nothing to undo.";
    setDraft(last.spec);
    setChanges(last.changes);
    setPast(past.slice(0, -1));
    return "I've undone the last change.";
  };

  const preview = (spec: DashboardSpec, made: string[]) => {
    setPast([...past, { spec: draft, changes }]);
    setDraft(spec);
    setChanges([...changes, ...made]);
  };
  /** The built-in rules did not follow. Sarvam may rephrase the request; the same rules then decide. */
  const askSarvam = async (request: string, fallback: string) => {
    say({ who: "you", text: request });
    setThinking(true);
    let answer = fallback;
    try {
      const names = widgets.map((w) => `${shown.widgets.find((s) => s.id === w.id)?.title ?? w.title} (${w.aliases.slice(0, 6).join(", ")})`.slice(0, 160));
      const { commands } = await api.post<{ commands: string[] }>("/assistant/layout", { request, widgets: names });
      const made = applyCommands(commands, shown, widgets);
      if (made.changes.length) {
        preview(made.spec, made.changes);
        answer = `Here's the preview. I ${made.changes.join(", ")}. Keep it, or tell me what else to change.`;
      }
    } catch { /* the built-in answer still helps */ }
    setThinking(false);
    say({ who: "agent", text: answer });
  };

  const send = (raw: string) => {
    const request = raw.trim();
    if (!request || thinking) return;
    setText("");
    const result = interpretLayout(request, shown, widgets);
    if (result.outcome === "unclear" && sarvam) { void askSarvam(request, result.message); return; }
    let answer = result.message;
    if (result.outcome === "changed") {
      preview(result.spec, result.changes);
      answer += " Keep it, or tell me what else to change.";
    } else if (result.outcome === "undo") answer = undo();
    else if (result.outcome === "save") answer = keep();
    else if (result.outcome === "discard") clearDraft();
    say({ who: "you", text: request }, { who: "agent", text: answer, refused: result.outcome === "refused" });
  };

  const look = (id: string) => {
    if (thinking) return;
    if (draft) { say({ who: "agent", text: "Keep or discard this preview first, then open another version." }); return; }
    setViewing(id);
  };
  const use = () => {
    onStore(switchVersion(store, viewed.id));
    say({ who: "agent", text: `${name} now uses version ${viewed.number}.` });
  };
  const remove = () => {
    if (!target) return;
    try {
      onStore(deleteVersion(store, target.id));
      setViewing(store.active);
      say({ who: "agent", text: `Version ${target.number} is deleted. The versions after it have moved up a number.` });
    } catch (err) {
      say({ who: "agent", text: err instanceof Error ? err.message : "That could not be deleted.", refused: true });
    }
    setRemoving(null);
  };

  const example = widgets.filter((w) => w.id !== widgets[0]?.id);
  const starters = [`Move ${example.at(-1)?.title} to the top`, `Hide ${example[0]?.title}`, `Highlight ${example[1]?.title ?? example[0]?.title}`, "Make it compact"];

  return (
    <RDialog.Root open onOpenChange={(next) => { if (!next) onClose(); }}>
      <RDialog.Portal>
        <RDialog.Overlay className="fixed inset-0 z-50 bg-black/45 backdrop-blur-[2px] data-[state=closed]:animate-fade-out data-[state=open]:animate-fade"><Leaving /></RDialog.Overlay>
        <RDialog.Content onOpenAutoFocus={(e) => { e.preventDefault(); document.getElementById("layout-request")?.focus(); }}
          className="fixed inset-2 z-50 flex flex-col overflow-hidden rounded-[18px] border border-line bg-bg shadow-lg outline-none data-[state=closed]:animate-[dock-out_0.2s_ease-in_both] data-[state=open]:animate-[dock-in_0.4s_var(--ease-out-expo)] sm:inset-4">
          <Leaving />
          <header className="flex flex-wrap items-center gap-x-4 gap-y-2 border-b border-line px-4 py-3 sm:px-5">
            <div className="min-w-0">
              <RDialog.Title className="text-[15px] font-semibold tracking-tight text-ink">Customise {name}</RDialog.Title>
              <RDialog.Description className="text-[12.5px] text-ink-3">Only the layout changes. Your data and settings are never touched.</RDialog.Description>
            </div>
            <Segmented className="md:hidden" size="sm" value={pane} onChange={setPane} options={[{ value: "chat", label: "Chat" }, { value: "preview", label: "Preview" }]} />
            <div className="ml-auto flex items-center gap-2">
              {draft ? (
                <>
                  <Button size="sm" variant="ghost" icon={<Undo2 className="h-3.5 w-3.5" />} disabled={past.length === 0 || thinking} onClick={() => say({ who: "agent", text: undo() })}>Undo</Button>
                  <Button size="sm" disabled={thinking} onClick={() => { clearDraft(); say({ who: "agent", text: "Okay, I've dropped the preview. Your dashboard is unchanged." }); }}>Discard</Button>
                  <Button size="sm" variant="accent" disabled={thinking} icon={<Check className="h-3.5 w-3.5" />} onClick={() => say({ who: "agent", text: keep() })}>Keep as new version</Button>
                </>
              ) : (
                <>
                  <Button size="sm" variant="ghost" icon={<Trash2 className="h-3.5 w-3.5" />} disabled={viewed.id === active.id} title={viewed.id === active.id ? "Switch to another version first" : undefined} onClick={() => setRemoving(viewed.id)}>Delete version {viewed.number}</Button>
                  {viewed.id !== active.id && <Button size="sm" variant="accent" icon={<RotateCcw className="h-3.5 w-3.5" />} onClick={use}>Use version {viewed.number}</Button>}
                </>
              )}
              <RDialog.Close className="rounded-[8px] p-1.5 text-ink-3 hover:bg-surface-2 hover:text-ink" aria-label="Close"><X className="h-4 w-4" /></RDialog.Close>
            </div>
          </header>

          <div className="flex min-h-0 flex-1">
            <div className={cn("w-full shrink-0 flex-col border-r border-line md:flex md:w-[340px]", pane === "chat" ? "flex" : "hidden")}>
              <ul className="min-h-0 flex-1 space-y-2.5 overflow-y-auto p-4" role="log" aria-label="Layout conversation" aria-live="polite">
                {lines.map((line) => (
                  <li key={line.id} className={cn("flex animate-rise", line.who === "you" ? "justify-end" : "justify-start")}>
                    <p className={cn("max-w-[90%] whitespace-pre-wrap break-words rounded-[14px] border px-3 py-2 text-[13.5px] leading-relaxed text-ink",
                      line.who === "you" ? "rounded-br-[5px] border-accent-line bg-accent-soft" : line.refused ? "rounded-bl-[5px] border-warn/30 bg-warn-soft" : "rounded-bl-[5px] border-line bg-surface")}>{line.text}</p>
                  </li>
                ))}
                {lines.length === 1 && (
                  <li className="flex animate-rise flex-wrap gap-2 pt-1">
                    {starters.map((s) => <button key={s} type="button" onClick={() => send(s)} className="rounded-full border border-line bg-surface px-3 py-1.5 text-left text-[12.5px] text-ink-2 hover:border-line-strong hover:text-ink">{s}</button>)}
                  </li>
                )}
                {thinking && <li role="status" className="animate-fade text-[13px] text-ink-3">Working out the layout…</li>}
                <div ref={end} />
              </ul>
              <form className="border-t border-line p-3" onSubmit={(e) => { e.preventDefault(); send(text); }}>
                <div className="flex items-end gap-1 rounded-[14px] border border-line-strong bg-surface p-1.5 shadow-sm focus-within:border-accent focus-within:ring-2 focus-within:ring-accent/20">
                  <textarea id="layout-request" aria-label="What should change?" rows={1} maxLength={500} value={text} onChange={(e) => setText(e.target.value)}
                    onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); send(text); } }}
                    placeholder="Move the chart to the top" className="field-sizing-content max-h-28 min-h-8 min-w-0 flex-1 resize-none bg-transparent px-2 py-1 text-[14px] leading-6 text-ink outline-none placeholder:text-ink-3" />
                  <DictateButton value={text} onChange={setText} maxLength={500} disabled={thinking} className="h-8 w-8" />
                  <button type="submit" disabled={!text.trim() || thinking} aria-label="Send" className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-ink text-ink-inverse disabled:opacity-30"><ArrowUp className="h-4 w-4" /></button>
                </div>
                <p className="mt-2 flex items-start gap-1.5 px-1 text-[11.5px] leading-snug text-ink-3"><ShieldCheck className="mt-px h-3 w-3 shrink-0" /> {sarvam ? "Saved in this browser only. What you speak goes to Sarvam to be written down. If I need help reading a request, your words and the card names go too, never your figures." : "Saved in this browser only. Works out layouts on your device."}</p>
              </form>
            </div>

            <div className={cn("min-w-0 flex-1 flex-col md:flex", pane === "preview" ? "flex" : "hidden")}>
              <div className="flex items-center gap-2 border-b border-line px-4 py-2.5">
                <div className="flex min-w-0 flex-1 gap-1.5 overflow-x-auto" role="group" aria-label="Versions">
                  {store.versions.map((v) => (
                    <button key={v.id} type="button" aria-pressed={!draft && v.id === viewed.id} onClick={() => look(v.id)} title={[v.summary, v.created_at && fmtDateTime(v.created_at)].filter(Boolean).join(" · ")}
                      className={cn("inline-flex h-7 shrink-0 items-center gap-1.5 rounded-full border px-3 text-[12.5px] font-medium", !draft && v.id === viewed.id ? "border-ink bg-ink text-ink-inverse" : "border-line bg-surface text-ink-2 hover:border-line-strong hover:text-ink")}>
                      Version {v.number}{v.id === active.id && <Check className="h-3 w-3" aria-label="in use" />}
                    </button>
                  ))}
                </div>
                {draft ? <Badge tone="accent" dot className="animate-fade">Unsaved preview</Badge> : <span className="hidden max-w-[45%] truncate text-[12px] text-ink-3 lg:block">{viewed.summary}</span>}
              </div>
              {/* The real widgets with real figures, but nothing in the preview can be clicked. */}
              <div className="min-h-0 flex-1 overflow-y-auto p-4 sm:p-6" data-preview>
                <div inert style={{ zoom: 0.8 }}><DashboardGrid spec={shown} widgets={widgets} /></div>
              </div>
            </div>
          </div>
          <ConfirmDialog open={target !== undefined} onOpenChange={() => setRemoving(null)} title={`Delete version ${target?.number}?`} description="This can't be undone. Later versions move up a number." confirmLabel="Delete version" onConfirm={remove}>
            <p className="text-[13.5px] text-ink-2">{target?.summary}</p>
          </ConfirmDialog>
        </RDialog.Content>
      </RDialog.Portal>
    </RDialog.Root>
  );
}
