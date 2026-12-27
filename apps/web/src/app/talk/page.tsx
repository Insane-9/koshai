"use client";

import { Problem } from "@/components/report/problem";
import { useMutation, useQuery } from "@tanstack/react-query";
import { CheckCircle2, Mic, PhoneOff, XCircle } from "lucide-react";
import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { Wordmark } from "@/components/brand";
import { ThemeMenu } from "@/components/theme-menu";
import { Button } from "@/components/ui/button";
import { Callout, Skeleton } from "@/components/ui/card";
import { Field, Input, MoneyInput, Select, Textarea } from "@/components/ui/input";
import { Sound } from "@/components/ui/sound";
import { api, ApiError, errorMessage } from "@/lib/api";
import { cn } from "@/lib/cn";
import { inr } from "@/lib/format";
import { VoiceCall, type CallStart, type CallState } from "@/lib/voice-call";
import { addDays, fill, longDay, SAFETY, TALK_LANGUAGES, VOICE_NOTE, WORDS, type TalkLanguage } from "./words";

/*
 * A customer says when they will pay. No account: the link carries a token in the URL fragment (#t=…), which browsers
 * never send to a server. Mira only listens and suggests a day. What counts is what the customer confirms here.
 */

interface TalkSession {
  seller: string; customer: string; invoice_number: string; due_date: string; open_minor: number; language: TalkLanguage;
  paid: boolean; today: string; latest_date: string; voice: boolean; call_seconds: number;
  voice_note: { seconds: number; spoken: TalkLanguage; language: TalkLanguage; words: string | null } | null;
}
interface Answer { answer: "promise" | "paid" | "question" | "stop"; promised_on?: string; promised_minor?: number; note?: string }

let captured: string | null | undefined;
function readToken(): string | null {
  if (captured === undefined) captured = /(?:^#|&)t=([A-Za-z0-9_-]{32,128})/.exec(window.location.hash)?.[1] ?? null;
  return captured;
}
const noSubscribe = () => () => undefined;

const LINK_PROBLEMS: Record<string, { title: string; body: string }> = {
  link_used: { title: "You have already answered", body: "Thank you. If something changed, contact the business that sent you this link." },
  link_expired: { title: "This link has expired", body: "Ask the business that sent it for a new one." },
  link_withdrawn: { title: "This link is no longer in use", body: "The business may have sent you a newer one." },
  link_invalid: { title: "This link is not valid", body: "Open it again from the message, exactly as it was sent." },
};

export default function TalkPage() {
  const token = useSyncExternalStore(noSubscribe, readToken, () => null);
  const headers = token ? { "X-Talk-Token": token } : undefined;
  const [chosen, setChosen] = useState<TalkLanguage | null>(null);
  const [day, setDay] = useState("");
  const [amount, setAmount] = useState<number | null>(null);
  const [asking, setAsking] = useState(false);
  const [sure, setSure] = useState<"paid" | "stop" | null>(null); // these close the link, so one stray tap must not send them
  const [question, setQuestion] = useState("");
  const [original, setOriginal] = useState(false);
  const [heard, setHeard] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [linkProblem, setLinkProblem] = useState<string | null>(null);
  const [call, setCall] = useState<CallState | null>(null);
  const [callProblem, setCallProblem] = useState<"micOff" | "noCall" | null>(null);
  const [words, setWords] = useState<{ who: "mira" | "you"; text: string }[]>([]);
  const line = useRef<VoiceCall | null>(null);
  const said = useRef("");

  useEffect(() => {
    if (token && window.location.hash) window.history.replaceState(null, "", window.location.pathname);
  }, [token]);
  useEffect(() => () => line.current?.end(), []);

  const session = useQuery({
    queryKey: ["talk", token],
    queryFn: () => api.get<TalkSession>("/talk/session", undefined, { headers, quiet401: true }),
    enabled: Boolean(token), retry: false, refetchOnWindowFocus: false,
  });
  const s = session.data;
  const language = chosen ?? s?.language ?? "en-IN";
  const t = WORDS[language];
  const pay = amount ?? s?.open_minor ?? 0;

  const reply = useMutation({
    mutationFn: (body: Answer) => { line.current?.end(); return api.post("/talk/answer", body, { headers, quiet401: true }); },
    onSuccess: () => setError(null),
    onError: (e) => {
      if (e instanceof ApiError && LINK_PROBLEMS[e.code]) setLinkProblem(e.code);
      else if (e instanceof ApiError && e.code === "already_settled") void session.refetch();
      else setError(errorMessage(e));
    },
  });

  const suggestDay = async () => {
    if (!said.current.trim()) return;
    const r = await api.post<{ promised_on: string | null }>("/talk/read-date", { text: said.current.slice(-4000) }, { headers, quiet401: true }).catch(() => null);
    if (r?.promised_on) { setDay(r.promised_on); setHeard(true); }
  };

  const talk = async () => {
    setCallProblem(null); setWords([]); setHeard(false); said.current = "";
    let asked = false;
    const next = new VoiceCall({
      onState: (state) => { setCall(state === "ended" ? null : state); if (state === "ended") void suggestDay(); },
      onWords: (who, text) => {
        if (who === "you") said.current += ` ${text}.`;
        setWords((before) => [...before.slice(-5), { who, text }]);
      },
    });
    line.current = next;
    try {
      await next.start(() => { asked = true; return api.post<CallStart>("/talk/call", { language }, { headers, quiet401: true }); });
    } catch {
      setCallProblem(asked ? "noCall" : "micOff");
    }
  };

  const problem = !token ? LINK_PROBLEMS.link_invalid : linkProblem ? LINK_PROBLEMS[linkProblem]
    : session.error ? (session.error instanceof ApiError && LINK_PROBLEMS[session.error.code]) || { title: "This page could not be opened", body: errorMessage(session.error) } : null;
  const days = s ? [0, 1, 7, 15].map((n) => addDays(s.today, n)) : [];
  const validDay = Boolean(s && day >= s.today && day <= s.latest_date);
  const validAmount = Boolean(s && pay > 0 && pay <= s.open_minor);

  return (
    <div className="min-h-dvh bg-bg" lang={language}>
      <header className="border-b border-line bg-surface/80 px-5 py-3">
        <div className="mx-auto flex max-w-lg items-center justify-between gap-3">
          <Wordmark size={22} />
          <div className="flex items-center gap-2">
            <Select aria-label="Language" value={language} onChange={(e) => setChosen(e.target.value as TalkLanguage)} disabled={call !== null} className="w-auto">
              {TALK_LANGUAGES.map(([code, name]) => <option key={code} value={code} lang={code}>{name}</option>)}
            </Select>
            <ThemeMenu />
          </div>
        </div>
      </header>

      <main id="main" className="mx-auto max-w-lg px-5 py-7">
        {problem ? <Notice icon={<XCircle className="h-6 w-6" />} title={problem.title}>{problem.body}</Notice>
        : reply.isSuccess ? <Notice good icon={<CheckCircle2 className="h-6 w-6" />} title={t.thanks}>{fill(t.told, { seller: s?.seller ?? "" })}</Notice>
        : !s ? <div className="space-y-4"><Skeleton className="h-8 w-2/3" /><Skeleton className="h-56 w-full" /></div>
        : s.paid ? <Notice good icon={<CheckCircle2 className="h-6 w-6" />} title={t.thanks}>{t.settled}</Notice>
        : (
          <div className="space-y-6">
            <div>
              <p className="text-sm text-ink-3">{s.seller} · {s.invoice_number}</p>
              <h1 className="display mt-1 text-[30px] leading-tight text-ink">{t.when}</h1>
              <p className="mt-2 text-[15px] text-ink-2"><strong className="num text-ink">{inr(s.open_minor)}</strong> · {t.due} {longDay(s.due_date, language)}</p>
            </div>

            {s.voice_note && (
              <section aria-label={fill(VOICE_NOTE[language].title, { seller: s.seller })} className="space-y-3 rounded-[16px] border border-line bg-surface p-5">
                <h2 className="text-[15px] font-medium text-ink">{fill(VOICE_NOTE[language].title, { seller: s.seller })}</h2>
                <Sound key={String(original)} path={original ? "/talk/voice?original=true" : "/talk/voice"} label={fill(VOICE_NOTE[language].title, { seller: s.seller })} headers={headers} />
                {s.voice_note.spoken !== s.voice_note.language && !original && <>
                  {s.voice_note.words && <p lang={s.voice_note.language} className="text-[15px] leading-relaxed text-ink-2">{s.voice_note.words}</p>}
                  <p className="text-[13px] text-ink-3">{VOICE_NOTE[language].ai}{" "}
                    <button type="button" className="min-h-6 font-medium text-accent hover:underline" onClick={() => { line.current?.end(); setOriginal(true); }}>{VOICE_NOTE[language].original}</button></p>
                </>}
              </section>
            )}

            {(s.voice || call) && (
              <section className="space-y-3">
                {call ? (
                  <div className="rounded-[16px] border border-line bg-surface p-5">
                    <div className="flex items-center justify-between gap-3">
                      <p role="status" className="flex items-center gap-2.5 text-[15px] font-medium text-ink">
                        <span className={cn("h-2.5 w-2.5 rounded-full", call === "connecting" ? "bg-ink-3" : "bg-accent motion-safe:animate-pulse")} />{t[call as "connecting" | "listening" | "speaking"]}
                      </p>
                      <Button variant="danger" icon={<PhoneOff className="h-4 w-4" />} onClick={() => line.current?.end()}>{t.end}</Button>
                    </div>
                    {words.length > 0 && <div className="mt-4 space-y-2 text-[14.5px] leading-relaxed">{words.map((w, i) => <p key={i} className={w.who === "you" ? "text-right text-ink" : "text-ink-2"}>{w.text}</p>)}</div>}
                  </div>
                ) : (
                  <Button variant="primary" size="lg" className="h-14 w-full text-base" icon={<Mic className="h-5 w-5" />} onClick={() => void talk()}>{t.talk}</Button>
                )}
                <p className="text-center text-[13px] text-ink-3">{t.ai}</p>
                <p className="text-center text-sm text-ink-3">{t.or}</p>
              </section>
            )}
            {callProblem && <Callout tone="warn">{t[callProblem]}</Callout>}

            {asking ? (
              <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); if (question.trim()) reply.mutate({ answer: "question", note: question.trim() }); }}>
                <Field label={t.write} error={error}>{(p) => <Textarea {...p} rows={4} maxLength={500} autoFocus value={question} onChange={(e) => setQuestion(e.target.value)} className="text-base" />}</Field>
                <div className="flex justify-between gap-2">
                  <Button variant="ghost" onClick={() => { setAsking(false); setError(null); }}>{t.back}</Button>
                  <Button type="submit" variant="primary" disabled={!question.trim()} loading={reply.isPending}>{t.send}</Button>
                </div>
              </form>
            ) : (
              <>
                <form className="space-y-4 rounded-[16px] border border-line bg-surface p-5"
                  onSubmit={(e) => { e.preventDefault(); if (validDay && validAmount) reply.mutate({ answer: "promise", promised_on: day, promised_minor: pay }); }}>
                  {heard && <Callout tone="info">{t.heard}</Callout>}
                  <div className="grid grid-cols-2 gap-2">
                    {days.map((d) => (
                      <button key={d} type="button" aria-pressed={day === d} onClick={() => { setDay(d); setHeard(false); }}
                        className={cn("min-h-11 rounded-[10px] border px-3 text-[15px] transition-colors", day === d ? "border-accent bg-accent-soft font-medium text-ink" : "border-line-strong text-ink-2 hover:border-ink-3")}>{longDay(d, language)}</button>
                    ))}
                  </div>
                  <div className="grid gap-4 sm:grid-cols-2">
                    <Field label={t.day}>{(p) => <Input {...p} type="date" min={s.today} max={s.latest_date} value={day} onChange={(e) => { setDay(e.target.value); setHeard(false); }} className="h-11 text-base" />}</Field>
                    <Field label={t.amount}>{(p) => <MoneyInput {...p} value={pay} onValueChange={(v) => setAmount(v ?? 0)} aria-invalid={!validAmount} className="h-11 text-base" />}</Field>
                  </div>
                  {error && <Problem className="text-sm text-neg">{error}</Problem>}
                  <Button type="submit" variant="primary" size="lg" className="h-auto min-h-12 w-full whitespace-normal py-2.5" disabled={!validDay || !validAmount} loading={reply.isPending}>
                    {validDay && validAmount ? fill(t.confirm, { amount: inr(pay), day: longDay(day, language) }) : t.when}
                  </Button>
                </form>
                {sure ? (
                  <div className="space-y-3 rounded-[16px] border border-line bg-surface p-5">
                    <p className="text-[15px] font-medium text-ink">{t[sure]}</p>
                    <div className="flex justify-between gap-2">
                      <Button variant="ghost" onClick={() => setSure(null)}>{t.back}</Button>
                      <Button variant="primary" loading={reply.isPending} onClick={() => reply.mutate({ answer: sure })}>{t.send}</Button>
                    </div>
                  </div>
                ) : <div className="flex flex-wrap justify-center gap-x-2 gap-y-1">
                  <Button variant="ghost" onClick={() => setSure("paid")}>{t.paid}</Button>
                  <Button variant="ghost" onClick={() => { setAsking(true); setError(null); }}>{t.question}</Button>
                  <Button variant="ghost" onClick={() => setSure("stop")}>{t.stop}</Button>
                </div>}
              </>
            )}
          </div>
        )}
        <p className="mt-10 text-center text-xs text-ink-3">{SAFETY[language]}</p>
      </main>
    </div>
  );
}

function Notice({ good, icon, title, children }: { good?: boolean; icon: React.ReactNode; title: string; children: React.ReactNode }) {
  return (
    <section className="rounded-[18px] border border-line bg-surface p-8 text-center">
      <span className={cn("mx-auto flex h-12 w-12 items-center justify-center rounded-full", good ? "bg-pos-soft text-pos" : "bg-surface-2 text-ink-3")}>{icon}</span>
      <h1 className="display mt-4 text-[28px] leading-tight text-ink">{title}</h1>
      <p className="mt-2 text-[15px] leading-relaxed text-ink-2">{children}</p>
    </section>
  );
}
