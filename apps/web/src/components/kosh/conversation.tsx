"use client";

import { useQuery } from "@tanstack/react-query";
import { ArrowRight, ArrowUp, Check, ChevronDown, CloudOff, History, Mic, Paperclip, ShieldCheck, Square, Volume2, VolumeX } from "lucide-react";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { Spinner } from "@/components/ui/button";
import { Badge, Kbd } from "@/components/ui/card";
import { Tooltip } from "@/components/ui/tooltip";
import { DraftCard } from "@/components/voice/draft-card";
import { cn } from "@/lib/cn";
import { joinText } from "@/lib/microphone";
import { fmtDate, titleCase } from "@/lib/format";
import { koshApi, type KoshAnswer, type KoshCard } from "@/lib/kosh";
import { useSession } from "@/lib/session";
import { ReportLink } from "@/components/report/problem";
import { OutOfCredits } from "@/components/shell/my-credits";
import { chatText, SWITCHED_OFF } from "@/lib/report";
import { useKosh, useKoshLevel, type Message } from "./kosh-context";
import { MiraGem, useMood } from "./mira-gem";
import { MiraOrb } from "./mira-orb";

const STARTERS = ["Paid 2,000 cash for petrol", "Rohan Traders owes me 12,000", "What is my cash balance?", "Create an invoice", "Which bills are due?", "Run payroll for this month", "Do you know the TDS rule for rent?"];
const GROUNDING: Record<string, string> = {
  verified_corpus: "Verified corpus", unverified_or_stale: "Unverified / stale law", general_principle: "General principle", no_grounding: "No legal grounding",
};

function AnswerNotes({ answer }: { answer: KoshAnswer }) {
  if (answer.refused) return null;
  return (
    <div className="mt-2.5 border-t border-line pt-2.5">
      <div className="flex flex-wrap gap-1.5">
        <Badge tone={answer.grounding_verified ? "pos" : "warn"}><ShieldCheck className="h-3 w-3" /> {answer.grounding_verified ? "Figures checked" : "Template fallback"}</Badge>
        {answer.grounding !== "no_grounding" && <Badge tone={answer.grounding === "verified_corpus" ? "pos" : "warn"}>{GROUNDING[answer.grounding] ?? titleCase(answer.grounding)}</Badge>}
        {answer.needs_professional_judgement && <Badge tone="warn">Needs professional judgement</Badge>}
        {answer.citations.map((c) => <Badge key={c.act_or_rule + c.section_ref} tone="neutral" className="max-w-full whitespace-normal">{c.act_or_rule} · {c.section_ref}</Badge>)}
      </div>
      {answer.ca_checklist.length > 0 && (
        <details className="mt-2 text-[12.5px]">
          <summary className="font-medium text-ink-2 hover:text-ink">Confirm with your CA ({answer.ca_checklist.length})</summary>
          <ul className="mt-1 list-disc space-y-0.5 pl-4 text-ink-2">{answer.ca_checklist.map((item) => <li key={item}>{item}</li>)}</ul>
        </details>
      )}
      <p className="mt-2 text-[11.5px] leading-snug text-ink-3">{answer.disclaimer}</p>
    </div>
  );
}

/** The rows behind a reply: what is being filled in, or what was found. */
function TaskCard({ card, open }: { card: KoshCard; open: boolean }) {
  const kosh = useKosh();
  if (card.rows.length === 0 && !card.href) return null;
  return (
    <div className="mt-2 overflow-hidden rounded-[12px] border border-line bg-surface text-[13px]" role="group" aria-label={card.title}>
      {card.rows.length > 0 && (
        <ul className="max-h-72 divide-y divide-line/70 overflow-y-auto">
          {card.rows.map((row, i) => (
            <li key={`${row.label}-${i}`} className="flex items-baseline justify-between gap-4 px-3 py-1.5">
              <span className={cn("min-w-0 break-words", open ? "text-ink-3" : "text-ink")}>{row.label}{row.note && row.value && <span className="block text-[12px] text-ink-3">{row.note}</span>}</span>
              {row.value ? <span className="num shrink-0 max-w-[60%] break-words text-right font-medium text-ink">{row.value}</span>
                : row.note === "needed" ? <span className="rounded-full border border-dashed border-line-strong px-2 text-[11.5px] text-warn">needed</span>
                : row.note ? <span className="max-w-[60%] text-right text-ink-3">{row.note}</span> : null}
            </li>
          ))}
        </ul>
      )}
      {card.href && (
        <Link href={card.href} onClick={() => kosh.close()} className="flex items-center justify-between border-t border-line bg-surface-2/50 px-3 py-2 font-medium text-accent first:border-t-0 hover:bg-surface-2">
          {card.link ?? "Open"} <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
        </Link>
      )}
    </div>
  );
}

function Bubble({ message, before }: { message: Message; before?: string }) {
  const mine = message.role === "user";
  const { messages } = useKosh();
  return (
    <li className={cn("flex animate-rise flex-col", mine ? "items-end" : "items-start")}>
      <div className={cn("max-w-[88%] rounded-[16px] border px-3.5 py-2.5 text-[14px] leading-relaxed text-ink",
        mine ? "rounded-br-[6px] border-accent-line bg-accent-soft"
          : message.kind === "flagged" ? "rounded-bl-[6px] border-neg/30 bg-neg-soft"
          : message.kind === "error" ? "rounded-bl-[6px] border-warn/30 bg-warn-soft"
          : "rounded-bl-[6px] border-line bg-surface")}>
        <p className="whitespace-pre-wrap break-words">
          {mine && message.spoken && <Mic className="mr-1.5 inline h-3 w-3 text-accent" aria-label="Spoken" />}{message.text}
        </p>
        {message.answer && <AnswerNotes answer={message.answer} />}
        {message.card && <TaskCard card={message.card} open={message.kind === "ask" || message.kind === "confirm"} />}
      </div>
      {!mine && <ReportLink report={{ source: message.kind === "error" ? "error" : "mira", shown: message.text, said: before, chat: chatText(messages) }} label="Report this reply" className="ml-2 mt-0.5" />}
    </li>
  );
}

/** What Mira already knows about the open entry and what it still needs. */
function Checklist() {
  const { progress } = useKosh();
  if (progress.length === 0) return null;
  return (
    <ul aria-label="Details for this entry" className="flex animate-rise flex-wrap gap-1.5">
      {progress.map((item) => (
        <li key={item.field} className={cn("inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[12px] transition-colors duration-300",
          item.done ? "border-pos/30 bg-pos-soft text-ink" : "border-dashed border-line-strong text-ink-3")}>
          {item.done ? <Check className="h-3 w-3 text-pos" strokeWidth={3} aria-hidden="true" /> : <span className="h-1.5 w-1.5 rounded-full bg-warn" aria-hidden="true" />}
          <span className="text-ink-3">{item.label}</span>
          <span className="font-medium">{item.value ? (item.field === "entry_date" ? fmtDate(item.value) : item.value) : "needed"}</span>
        </li>
      ))}
    </ul>
  );
}

const FILE_TYPES = "image/png,image/jpeg,image/webp,application/pdf";

/** Shown while Mira waits for an invoice: the file is filed with that entry, not logged as a new one. */
function InvoiceButton() {
  const kosh = useKosh();
  const file = useRef<HTMLInputElement>(null);
  return (
    <>
      <input ref={file} type="file" accept={FILE_TYPES} className="sr-only" tabIndex={-1} aria-label="Invoice file"
        onChange={(e) => { const chosen = e.target.files?.[0]; e.target.value = ""; if (chosen) kosh.upload(chosen); }} />
      <button type="button" onClick={() => file.current?.click()}
        className="flex w-full animate-rise items-center gap-3 rounded-[14px] border border-dashed border-accent-line bg-accent-soft/50 px-4 py-3 text-left hover:border-accent hover:bg-accent-soft">
        <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-surface text-accent shadow-sm"><Paperclip className="h-4 w-4" aria-hidden="true" /></span>
        <span><span className="block text-[13.5px] font-medium text-ink">Attach the invoice</span><span className="block text-[12px] text-ink-3">PDF or photo. It is filed with this entry.</span></span>
      </button>
    </>
  );
}

/** What she is doing in a conversation, above the message box. */
function Talking() {
  const kosh = useKosh();
  const mood = useMood();
  const level = useKoshLevel();
  const [now, more] = mood === "hearing" ? ["I hear you…", ""] : mood === "thinking" ? ["One moment…", "You can add something"] : mood === "speaking" ? ["Speaking…", "Just talk to stop me"] : ["Listening…", "Talk when you like, or say “I’m done”"];
  return (
    <div className="mb-2 flex items-center gap-2 px-1 text-[13px]" role="status">
      <span className="flex h-4 items-center gap-[3px]" aria-hidden="true">{[0.6, 1, 0.75].map((h, i) => <span key={i} className="w-[3px] rounded-full bg-accent transition-[height] duration-100" style={{ height: 4 + (mood === "hearing" || mood === "listening" ? level * 12 * h : 0) }} />)}</span>
      <span className="font-medium text-ink">{now}</span><span className="min-w-0 truncate text-ink-3">{more}</span>
      <button type="button" onClick={kosh.endTalk} className="ml-auto shrink-0 rounded-full px-2.5 py-1 font-medium text-ink-2 hover:bg-surface-2 hover:text-ink">End</button>
    </div>
  );
}

function Composer({ autoFocus }: { autoFocus: boolean }) {
  const kosh = useKosh();
  const { can } = useSession();
  const [text, setText] = useState("");
  const [seen, setSeen] = useState(0);
  const box = useRef<HTMLTextAreaElement>(null);
  const file = useRef<HTMLInputElement>(null);
  if (kosh.seed.at !== seen) {
    setSeen(kosh.seed.at);
    if (kosh.seed.text) setText(kosh.seed.append ? joinText(text, kosh.seed.text, 1000) : kosh.seed.text);
  }
  const ready = kosh.phase === "idle";
  // Not on a phone, where it would bring up the keyboard over what she has just said, and not while they are talking.
  const { talking } = kosh;
  useEffect(() => {
    if (autoFocus && ready && !talking && window.matchMedia("(hover: hover) and (pointer: fine)").matches) box.current?.focus({ preventScroll: true });
  }, [autoFocus, ready, talking, kosh.seed.at]);

  const submit = () => {
    if (!text.trim() || !ready) return;
    kosh.send(text);
    setText("");
  };

  if (kosh.phase === "recording") {
    return (
      <div className="flex animate-fade flex-col items-center pb-1" role="status" aria-live="polite">
        <MiraGem mood="hearing" size={76} className="my-5" />
        <p className="display text-[21px] leading-tight text-ink">Listening…</p>
        <p className="num mt-0.5 text-xs text-ink-3">0:{String(kosh.seconds).padStart(2, "0")} / 0:{kosh.maxSeconds}</p>
        <div className="mt-2.5 flex items-center gap-2">
          <button type="button" onClick={kosh.cancelListening} className="h-9 rounded-full px-4 text-[13px] text-ink-3 hover:bg-surface-2 hover:text-ink">Cancel</button>
          <button type="button" onClick={kosh.finishListening} className="inline-flex h-9 items-center gap-2 rounded-full bg-ink px-4 text-[13px] font-medium text-ink-inverse">
            <Square className="h-3 w-3 fill-current" /> {kosh.holding ? (kosh.checkFirst ? "Release Space to finish" : "Release Space to send") : "Done"}
          </button>
        </div>
      </div>
    );
  }

  return (
    <div>
      {talking && <Talking />}
      <div className="flex items-end gap-2">
      <div className="flex min-w-0 flex-1 items-end gap-1 rounded-[16px] border border-line-strong bg-surface p-1.5 shadow-sm transition-[border-color,box-shadow] focus-within:border-accent focus-within:ring-2 focus-within:ring-accent/20">
        {can("capture.create") && (
          <>
            <input ref={file} type="file" accept={FILE_TYPES} className="sr-only" tabIndex={-1} aria-label="Bill or receipt file"
              onChange={(e) => { const chosen = e.target.files?.[0]; e.target.value = ""; if (chosen) kosh.upload(chosen); }} />
            <Tooltip content="Attach a bill or receipt">
              <button type="button" disabled={!ready} onClick={() => file.current?.click()} aria-label="Attach a bill or receipt" className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full text-ink-2 hover:bg-surface-2 disabled:opacity-40"><Paperclip className="h-4 w-4" /></button>
            </Tooltip>
          </>
        )}
        <textarea ref={box} value={text} onChange={(e) => setText(e.target.value)} rows={1} maxLength={1000} aria-label="Message Mira"
          onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); submit(); } }}
          placeholder="Tell me what happened, or ask anything about your business"
          className="field-sizing-content max-h-32 min-h-9 min-w-0 flex-1 resize-none bg-transparent px-2 py-1.5 text-[15px] leading-6 text-ink outline-none placeholder:text-ink-3" />
        <button type="button" onClick={submit} disabled={!text.trim() || !ready} aria-label="Send" className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-ink text-ink-inverse disabled:opacity-30"><ArrowUp className="h-4 w-4" /></button>
      </div>
      <MiraOrb inChat />
      </div>
      {kosh.micProblem && <p className="mt-2 text-[13px] text-neg" role="alert">{kosh.micProblem}</p>}
      <p className="mt-2 hidden flex-wrap items-center gap-x-1.5 px-1 text-[11.5px] text-ink-3 sm:flex">
        <Kbd>Space</Kbd> hold to talk <span aria-hidden="true">·</span> English, हिन्दी, বাংলা, தமிழ், తెలుగు, मराठी <span aria-hidden="true">·</span> nothing is recorded until you say yes
      </p>
    </div>
  );
}

/** Everything Mira can do for this person, each with a sentence to try. */
function CanDo() {
  const kosh = useKosh();
  const [open, setOpen] = useState(false);
  const tools = useQuery({ queryKey: ["mira-tools"], queryFn: () => koshApi.tools(), enabled: open, staleTime: 10 * 60_000 });
  const parts = [...new Set((tools.data?.items ?? []).map((t) => t.part))];
  return (
    <div className="mt-4 w-full max-w-xl">
      <button type="button" aria-expanded={open} onClick={() => setOpen(!open)} className="inline-flex items-center gap-1 text-[13px] font-medium text-accent hover:underline">
        {open ? "Hide the list" : "See everything I can do"} <ChevronDown className={cn("h-3.5 w-3.5 transition-transform", open && "rotate-180")} aria-hidden="true" />
      </button>
      {open && tools.isPending && <p className="mt-3 text-[13px] text-ink-3" role="status">One moment…</p>}
      {open && parts.map((part) => (
        <section key={part} className="mt-3 animate-rise text-left">
          <h3 className="eyebrow mb-1.5">{part}</h3>
          <ul className="grid gap-1.5 sm:grid-cols-2">
            {tools.data!.items.filter((t) => t.part === part).map((t) => (
              <li key={t.name}>
                <button type="button" onClick={() => kosh.open({ text: t.example })} title={t.about} className="h-full w-full rounded-[10px] border border-line bg-surface px-3 py-2 text-left hover:border-line-strong hover:bg-surface-2/60">
                  <span className="block text-[13px] font-medium text-ink">{t.title}</span><span className="block text-[12px] leading-snug text-ink-3">“{t.example}”</span>
                </button>
              </li>
            ))}
          </ul>
        </section>
      ))}
    </div>
  );
}

/** A new conversation is empty, but an entry left half done should not be forgotten. */
function CarryOn() {
  const kosh = useKosh();
  const past = useQuery({ queryKey: ["mira-past", "unfinished"], queryFn: () => koshApi.past("") });
  const left = past.data?.items.find((item) => item.unfinished);
  if (!left) return null;
  return (
    <button type="button" onClick={() => void kosh.openPast(left.id)} disabled={kosh.phase !== "idle"}
      className="mt-5 flex w-full max-w-md animate-rise items-center gap-3 rounded-[14px] border border-accent-line bg-accent-soft/50 px-4 py-3 text-left hover:border-accent hover:bg-accent-soft">
      <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-surface text-accent shadow-sm"><History className="h-4 w-4" aria-hidden="true" /></span>
      <span className="min-w-0"><span className="block text-[13.5px] font-medium text-ink">Carry on with an unfinished entry</span><span className="block truncate text-[12.5px] text-ink-3">{left.title}</span></span>
    </button>
  );
}

/** The conversation itself. Shown in the floating window and on the Copilot page. */
export function KoshConversation({ className, autoFocus = false }: { className?: string; autoFocus?: boolean }) {
  const kosh = useKosh();
  const { session } = useSession();
  const end = useRef<HTMLDivElement>(null);
  const { draft, phase } = kosh;
  const mood = useMood();
  const list = useRef<HTMLUListElement>(null);
  const asked = kosh.messages.findLastIndex((m) => m.role === "user");
  const entry = draft !== null || kosh.options.length > 0;
  useEffect(() => {
    if (kosh.messages.length === 0 || !end.current) return;
    const question = list.current?.children[asked], log = end.current.parentElement;
    // An answer taller than the window is read from its first line; an entry is answered at its last one.
    const tall = question && log && end.current.getBoundingClientRect().bottom - question.getBoundingClientRect().top > log.clientHeight;
    if (tall && !entry && phase !== "working") question.scrollIntoView({ block: "start", behavior: "smooth" });
    else end.current.scrollIntoView({ block: "end", behavior: "smooth" });
  }, [kosh.messages.length, asked, entry, phase, draft?.status, kosh.options.length]);
  // The keyboard opened and there is less room: keep the last lines in sight.
  useEffect(() => {
    const log = end.current?.parentElement;
    if (!log) return;
    let before = log.clientHeight;
    const watch = new ResizeObserver(() => { const less = before - log.clientHeight; before = log.clientHeight; if (less > 0) log.scrollTop += less; });
    watch.observe(log);
    return () => watch.disconnect();
  }, []);
  const showCard = draft !== null && draft.status !== "needs_clarification" && draft.status !== "discarded" && draft.status !== "rejected";

  return (
    <div className={cn("flex min-h-0 flex-1 flex-col", className)}>
      <div className="min-h-0 flex-1 overflow-y-auto px-4 pb-3 sm:px-5" role="log" aria-label="Conversation with Mira" aria-live="polite">
        {kosh.messages.length === 0 ? (
          <div className="flex flex-col items-center py-7 text-center animate-rise">
            <MiraGem mood={mood} size={68} className="mb-5 mt-2" />
            <p className="display text-[26px] leading-tight text-ink">How may I help you?</p>
            <p className="mt-1 max-w-sm text-[13.5px] text-ink-3">Tell me what to do and I’ll do it: log money, raise invoices, run payroll, check the books. Or ask me anything about your business.</p>
            <div className="mt-4 flex flex-wrap justify-center gap-2">
              {STARTERS.map((s) => (
                <button key={s} type="button" disabled={phase !== "idle"} onClick={() => kosh.send(s)} className="rounded-full border border-line bg-surface px-3 py-1.5 text-[12.5px] text-ink-2 hover:border-line-strong hover:text-ink">{s}</button>
              ))}
            </div>
            <CarryOn />
            <CanDo />
          </div>
        ) : (
          <ul ref={list} className="space-y-2.5 pt-1">{kosh.messages.map((m, i) => <Bubble key={m.id} message={m} before={kosh.messages.slice(0, i).findLast((x) => x.role === "user")?.text} />)}</ul>
        )}

        <div className="mt-2.5 space-y-2.5">
          {draft?.status === "needs_clarification" && <Checklist />}
          {phase !== "working" && kosh.options.length > 0 && ( // also while she listens: tapping one is as good as saying it
            <div className="flex animate-rise flex-wrap gap-2" role="group" aria-label="Options">
              {kosh.options.map((o) => (
                <button key={o.value} type="button" onClick={() => kosh.send(o.label, o.value)}
                  className="rounded-[10px] border border-line-strong bg-surface px-3 py-1.5 text-left text-[13px] font-medium text-ink shadow-sm hover:border-accent">
                  {o.label}{o.hint && <span className="ml-1.5 font-normal text-ink-3">{o.hint}</span>}
                </button>
              ))}
            </div>
          )}
          {showCard && (
            <div className="animate-rise"><DraftCard draft={draft} inChat onChange={kosh.setDraft} onDone={kosh.draftFinished} /></div>
          )}
          {phase === "idle" && kosh.wantsFile && <InvoiceButton />}
          {phase !== "working" && kosh.quick.length > 0 && (
            <div className="flex animate-rise flex-wrap gap-1.5" role="group" aria-label="Quick replies">
              {kosh.quick.map((q) => (
                <button key={q.text} type="button" onClick={() => kosh.send(q.text, undefined, q.label)} className="rounded-full border border-line bg-surface-2/60 px-3 py-1 text-[12.5px] text-ink-2 hover:border-line-strong hover:text-ink">{q.label}</button>
              ))}
            </div>
          )}
          {phase === "working" && <p className="flex animate-fade items-center gap-2 text-[13px] text-ink-3" role="status"><Spinner className="h-3.5 w-3.5 text-accent" /> {kosh.workingLabel}</p>}
          {phase === "idle" && kosh.canSpeakBack && kosh.messages.length > 0 && (
            <button type="button" onClick={kosh.speaking ? kosh.hush : kosh.speakLast} className="inline-flex items-center gap-1.5 rounded-full px-1.5 py-0.5 text-[12px] text-ink-3 hover:text-ink">
              {kosh.speaking ? <><VolumeX className="h-3.5 w-3.5" /> Stop speaking</> : <><Volume2 className="h-3.5 w-3.5" /> Read aloud</>}
            </button>
          )}
        </div>
        <div ref={end} />
      </div>
      <div className="border-t border-line px-4 pb-3.5 pt-3 sm:px-5">
        {session?.ai_off && <p role="status" className="mb-2 rounded-[10px] border border-warn/30 bg-warn-soft px-3 py-2 text-[12.5px] text-ink-2">{SWITCHED_OFF} You can still type simple entries.</p>}
        <OutOfCredits />
        {kosh.queued > 0 && <p className="mb-2 flex items-center gap-1.5 text-[12px] font-medium text-warn"><CloudOff className="h-3 w-3" /> {kosh.queued} waiting to sync</p>}
        <Composer autoFocus={autoFocus} />
      </div>
    </div>
  );
}
