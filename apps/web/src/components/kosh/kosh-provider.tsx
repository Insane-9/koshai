"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { isHerself } from "@/lib/ear";
import { TalkMic } from "@/lib/talk-mic";
import { WAKE_TOLD } from "@/lib/welcome";
import { toast } from "sonner";
import { CaptureContext, type CaptureController } from "@/components/voice/capture-context";
import { useRecorder } from "@/components/voice/use-recorder";
import { ApiError, errorMessage } from "@/lib/api";
import { captureApi, isOfflineError, offlineQueue, type Draft } from "@/lib/capture";
import { koshApi, MIRA_LANGUAGES, MIRA_VOICES, type KoshCurrent, type KoshTurn } from "@/lib/kosh";
import { useSession } from "@/lib/session";
import { speakAloud, stopSpeaking } from "@/lib/speech";
import { useMicTaken } from "@/lib/microphone";
import { useStored } from "@/lib/use-stored";
import { MY_CREDITS, NO_CREDITS, useMyCredits } from "@/lib/credits";
import { chatText, openReport, SWITCHED_OFF } from "@/lib/report";
import { KoshContext, KoshLevelContext, type KoshController, type Message } from "./kosh-context";
import { KoshWindow } from "./kosh-window";
import { WakeFlash } from "./wake-flash";
import { useWakeWord } from "./use-wake-word";

type Said = "typed" | "spoken";
type TurnState = Pick<KoshController, "options" | "quick" | "draft" | "progress" | "wantsFile">;
const NO_TURN: TurnState = { options: [], quick: [], draft: null, progress: [], wantsFile: false };

let counter = 0;
const nextId = () => `m${(counter += 1)}`;

function isTypingTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  return target.isContentEditable || ["INPUT", "TEXTAREA", "SELECT", "BUTTON", "A"].includes(target.tagName) || target.getAttribute("role") === "button";
}

const SILENCE_MS = 3 * 60_000; // an open microphone nobody talks to is closed; she still answers to her name

/** One conversation for the whole app: the floating window and the Copilot page show the same one. */
export function KoshProvider({ children }: { children: ReactNode }) {
  const { session, can } = useSession();
  const queryClient = useQueryClient();
  const router = useRouter();
  const allowed = can("capture.create") || can("copilot.ask");
  const canLog = can("capture.create");
  const { out: noCredits } = useMyCredits();
  const switchedOff = session?.ai_off ?? false;
  const sarvamVoice = session?.ai_provider !== "offline" && !switchedOff && !noCredits;

  const [isOpen, setOpen] = useState(false);
  const [inline, setInline] = useState(false);
  const [messages, setMessages] = useState<Message[]>([]);
  const latest = useRef<Message[]>([]);
  useEffect(() => { latest.current = messages; }, [messages]);
  const [turn, setTurn] = useState<TurnState>(NO_TURN);
  const [phase, setPhase] = useState<KoshController["phase"]>("idle");
  const [workingLabel, setWorkingLabel] = useState("Thinking…");
  const [holding, setHolding] = useState(false);
  const [speaking, setSpeaking] = useState(false);
  const [queued, setQueued] = useState(0);
  const [seed, setSeed] = useState<KoshController["seed"]>({ text: "", at: 0 });
  const [voicePref, setVoicePref] = useStored("koshai.kosh.voice", "1");
  const [speakerPref, setSpeaker] = useStored("koshai.kosh.speaker", MIRA_VOICES[0][0]);
  const speaker = MIRA_VOICES.some(([id]) => id === speakerPref) ? speakerPref : MIRA_VOICES[0][0];
  const chosenSpeaker = useRef(speaker);
  useEffect(() => { chosenSpeaker.current = speaker; }, [speaker]);
  const [wakePref, setWakePref] = useStored("koshai.kosh.wake", "1"); // on unless switched off: the browser asks for the microphone when the app opens
  const [, setWakeTold] = useStored(WAKE_TOLD, "0");
  const [checkPref, setCheckPref] = useStored("koshai.kosh.check", "0");
  const [languagePref, setLanguagePref] = useStored("koshai.kosh.language", "auto");
  const language = MIRA_LANGUAGES.some(([code]) => code === languagePref) ? languagePref : "auto";
  const checkFirst = checkPref === "1";
  const micTaken = useMicTaken();
  const voiceReplies = voicePref === "1";
  const wakeEnabled = wakePref === "1";

  const sessionId = useRef<string | null>(null);
  const [shownSession, setShownSession] = useState<string | null>(null);
  const setSession = useCallback((id: string | null) => { sessionId.current = id; setShownSession(id); }, []);
  const busy = useRef(false);
  const showing = useRef(false);
  const inlineRef = useRef(false);
  const spoken = useRef(0); // counts replies spoken or silenced
  const spaceHeld = useRef(false);
  const [talking, setTalking] = useState(false);
  const [micDenied, setMicDenied] = useState(false);
  const [hearing, setHearing] = useState(false);
  const [talkLevel, setTalkLevel] = useState(0);
  const mic = useRef<TalkMic | null>(null); // open = a conversation is on
  const waiting = useRef<{ wav: Blob; overHer: boolean }[]>([]); // said while she was still thinking
  const lastSaid = useRef(""); // what she spoke last, to know her own voice
  const lastHeardAt = useRef(0);
  const troubles = useRef(0); // failures in a row
  const hearRef = useRef<(wav: Blob, overHer: boolean) => void>(() => undefined);
  const nextRef = useRef<() => void>(() => undefined);
  const typing = useRef(false); // this recording is for the message box
  const cancelRef = useRef<() => void>(() => undefined);
  const listenRef = useRef<(handsFree: boolean, toType?: boolean) => Promise<void>>(async () => undefined);
  useEffect(() => { showing.current = isOpen || inline; inlineRef.current = inline; }, [isOpen, inline]);

  const say = useCallback((message: Omit<Message, "id">) => setMessages((all) => [...all, { ...message, id: nextId() }].slice(-500)), []);

  /** Back to waiting for her name. What was already said is still answered. */
  const endTalk = useCallback(() => {
    if (!mic.current) return;
    mic.current.close();
    mic.current = null;
    waiting.current = [];
    setTalking(false);
    setHearing(false);
    setTalkLevel(0);
  }, []);

  const refresh = useCallback(() => {
    for (const key of [["badge"], ["capture"], ["dashboard"], ["home"], ["reminders"]]) void queryClient.invalidateQueries({ queryKey: key });
  }, [queryClient]);

  /** Stop her voice, and any reply still on its way to being spoken. */
  const hush = useCallback(() => { spoken.current += 1; setSpeaking(false); stopSpeaking(); }, []);

  /** Speak the last reply, then listen again if Mira asked something and the person is talking, not typing. */
  const speakReply = useCallback(async (then: "listen" | "stop") => {
    if (!sessionId.current) return;
    const mine = (spoken.current += 1);
    setSpeaking(true);
    let finished = false;
    try {
      const voice = await koshApi.speak(sessionId.current, chosenSpeaker.current);
      if (mine !== spoken.current) return; // closed, or something else was said meanwhile
      lastSaid.current = voice.text;
      finished = await speakAloud(voice);
    } catch { /* the reply is on screen; a missing voice is not an error */ }
    if (mine !== spoken.current) return;
    setSpeaking(false);
    if (then === "listen" && finished && !mic.current && showing.current && !busy.current) void listenRef.current(true);
  }, []);

  const receive = useCallback((result: KoshTurn, said: Said) => {
    setSession(result.session_id);
    void queryClient.invalidateQueries({ queryKey: ["mira-past"] });
    if (result.transcript) say({ role: "user", text: result.transcript, spoken: true });
    if (result.report) {    // "report this": about the reply before these words
      const at = latest.current.findLastIndex((m) => m.role === "kosh");
      const about = latest.current[at];
      openReport(about ? { source: "mira", shown: about.text, said: latest.current[at - 1]?.text, chat: chatText(latest.current) } : { source: "other", shown: "Reported by asking Mira" });
    }
    say({ role: "kosh", text: result.reply, kind: result.kind, answer: result.answer, card: result.card });
    setTurn({ options: result.options, quick: result.quick_replies, draft: result.draft, progress: result.progress, wantsFile: result.wants_file ?? false });
    if (result.kind === "done") void queryClient.invalidateQueries(); // it may have changed any screen: show the new figures everywhere
    else if (result.kind !== "answer" && result.kind !== "found") refresh();
    if (result.leave) { // they asked to exit: nothing more is spoken, and she waits for her name again
      endTalk();
      if (showing.current && !inlineRef.current) toast.message(result.reply);
      setOpen(false);
      return;
    }
    if (result.card?.go && result.card.href) router.push(result.card.href);
    if (mic.current) {
      // Still talking, or said more meanwhile: do not speak over them. The reply is on the screen.
      if (voiceReplies && showing.current && !mic.current.ear.speaking && waiting.current.length === 0) void speakReply("stop");
    } else if (said === "spoken" && voiceReplies && showing.current) void speakReply(result.expects_reply ? "listen" : "stop");
  }, [say, refresh, voiceReplies, speakReply, setSession, queryClient, router, endTalk]);

  const run = useCallback(async (label: string, said: Said, work: () => Promise<KoshTurn | null>, onError?: (err: unknown) => Promise<boolean>) => {
    if (busy.current) return;
    busy.current = true;
    hush();
    setWorkingLabel(label);
    setPhase("working");
    try {
      const result = await work();
      troubles.current = 0;
      if (result) receive(result, said);
    } catch (err) {
      if (!(await onError?.(err))) say({ role: "kosh", text: errorMessage(err), kind: "error" });
    } finally {
      busy.current = false;
      setPhase("idle");
      void queryClient.invalidateQueries({ queryKey: MY_CREDITS });
      nextRef.current();
    }
  }, [hush, receive, say, queryClient]);

  const send = useCallback((raw: string, choice?: string, said: Said = "typed", shown?: string) => {
    const text = raw.trim();
    if (!text || busy.current) return;
    cancelRef.current(); // an option was tapped while she was listening
    say({ role: "user", text: shown ?? text, spoken: said === "spoken" });
    setTurn((t) => ({ ...t, options: [], quick: [] }));
    void run("Thinking…", said, () => koshApi.turn({ text, session_id: sessionId.current, choice, language }), async (err) => {
      if (!isOfflineError(err)) return false;
      if (!canLog || text.endsWith("?")) {
        say({ role: "kosh", text: "You're offline, so I can't look that up. Ask me again when you're connected.", kind: "error" });
      } else {
        await offlineQueue.add(text);
        setQueued(await offlineQueue.count());
        say({ role: "kosh", text: "You're offline. I've saved that on this device and will add it to Capture when you're connected.", kind: "notice" });
      }
      return true;
    });
  }, [say, run, canLog, language]);

  const upload = useCallback((file: File) => {
    const waiting = turn.wantsFile ? sessionId.current : null;
    say({ role: "user", text: `📎 ${file.name}` });
    if (waiting) {
      setTurn((t) => ({ ...t, options: [], quick: [] }));
      void run("Filing the invoice…", "typed", () => koshApi.attach(file, waiting));
      return;
    }
    setTurn(NO_TURN);
    void run("Reading the document…", "typed", async () => {
      const draft = await captureApi.document(file);
      return koshApi.turn({ session_id: sessionId.current, draft_id: draft.id, language });
    });
  }, [say, run, turn.wantsFile, language]);

  const toBox = useCallback((text: string) => setSeed({ text, at: Date.now(), append: true }), []);

  const sendAudio = useCallback((blob: Blob | null) => {
    if (!blob || blob.size < 1200) { // a tap, not an utterance
      setPhase("idle");
      toast.message("Hold the button (or Space) while you speak.");
      return;
    }
    if (typing.current) {
      if (busy.current) return;
      busy.current = true;
      setWorkingLabel("Writing down what you said…");
      setPhase("working");
      koshApi.transcribe(blob).then((r) => toBox(r.text)).catch((err: unknown) => toast.error(errorMessage(err)))
        .finally(() => { busy.current = false; setPhase("idle"); });
      return;
    }
    setTurn((t) => ({ ...t, options: [], quick: [] }));
    void run("Listening back…", "spoken", () => koshApi.voice(blob, sessionId.current, language));
  }, [run, toBox, language]);

  const recorder = useRecorder((blob) => sendAudio(blob), () => setPhase("idle"));

  /** One thing they said in a conversation. */
  const hear = useCallback((wav: Blob, overHer: boolean) => {
    if (busy.current) { waiting.current.push({ wav, overHer }); return; }
    setTurn((t) => ({ ...t, options: [], quick: [] }));
    void run("Thinking…", "spoken", async () => {
      if (!overHer) return koshApi.voice(wav, sessionId.current, language);
      // It began while she was speaking, so it may be her own voice from the speaker. Read it before answering it.
      const { text } = await koshApi.transcribe(wav);
      if (isHerself(text, lastSaid.current)) { mic.current?.ear.mistaken(); return null; }
      const result = await koshApi.turn({ text, session_id: sessionId.current, language });
      return { ...result, transcript: text };
    }, async (err) => {
      if (err instanceof ApiError && err.code === "empty_transcript") { if (overHer) mic.current?.ear.mistaken(); return true; } // a cough, a door: no words to answer
      troubles.current += 1;
      if (troubles.current >= 2) endTalk(); // do not go on sending into a fault
      return false;
    });
  }, [run, language, endTalk]);
  useEffect(() => {
    hearRef.current = hear;
    nextRef.current = () => { const next = waiting.current.shift(); if (next) hear(next.wav, next.overHer); };
  }, [hear]);

  /** Start a conversation: she listens until it is ended, and stops speaking the moment the person speaks. */
  const startTalk = useCallback(async () => {
    if (mic.current) return;
    if (switchedOff) { toast.error(SWITCHED_OFF); return; }
    if (noCredits) { toast.error(NO_CREDITS); return; }
    if (!sarvamVoice) {
      toast.message("Voice needs a Sarvam API key", { description: "Type instead. Everything else works the same." });
      return;
    }
    cancelRef.current();
    if (!busy.current) hush();
    let shownAt = 0;
    const here = new TalkMic({
      onStart: () => { lastHeardAt.current = Date.now(); setHearing(true); hush(); },
      onWords: (wav, overHer) => {
        lastHeardAt.current = Date.now();
        setHearing(false);
        if (wav) hearRef.current(wav, overHer);
      },
      onLevel: (level) => { const now = performance.now(); if (now - shownAt > 90) { shownAt = now; setTalkLevel(level); } },
      onLost: () => { if (mic.current === here) endTalk(); },
    });
    mic.current = here;
    lastHeardAt.current = Date.now();
    troubles.current = 0;
    setMicDenied(false);
    setTalking(true);
    if (!(await here.open()) && mic.current === here) { endTalk(); setMicDenied(true); }
  }, [switchedOff, noCredits, sarvamVoice, hush, endTalk]);

  // The end of a conversation nobody ended: another tab, a dictated text box, no credits, or a long silence.
  useEffect(() => {
    if (!talking) return;
    const hidden = () => { if (document.visibilityState === "hidden") endTalk(); };
    document.addEventListener("visibilitychange", hidden);
    const t = setInterval(() => {
      if (busy.current || Date.now() - lastHeardAt.current < SILENCE_MS) return;
      endTalk();
      toast.message("Mira stopped listening after 3 quiet minutes", { description: "Say “Hey Mira” or press the diamond to carry on." });
    }, 5000);
    return () => { document.removeEventListener("visibilitychange", hidden); clearInterval(t); };
  }, [talking, endTalk]);
  useEffect(() => { if (talking && (micTaken || noCredits || switchedOff)) { const t = setTimeout(endTalk, 0); return () => clearTimeout(t); } }, [talking, micTaken, noCredits, switchedOff, endTalk]);

  const listen = useCallback(async (handsFree: boolean, toType = false) => {
    if (busy.current || mic.current) return;
    typing.current = toType;
    hush();
    if (switchedOff) {
      toast.error(SWITCHED_OFF);
      return;
    }
    if (noCredits) {
      toast.error(NO_CREDITS);
      return;
    }
    if (!sarvamVoice) {
      toast.message("Voice needs a Sarvam API key", { description: "Type instead. Everything else works the same." });
      return;
    }
    if (await recorder.start({ handsFree })) setPhase("recording");
  }, [hush, sarvamVoice, switchedOff, noCredits, recorder]);
  useEffect(() => { listenRef.current = listen; cancelRef.current = recorder.cancel; });

  const finishListening = useCallback(async () => {
    sendAudio(await recorder.stop());
  }, [recorder, sendAudio]);

  const cancelListening = useCallback(() => {
    recorder.cancel();
    setPhase((p) => (p === "recording" ? "idle" : p));
  }, [recorder]);

  /** Put a conversation from the server on screen, with the entry that was half done in it. */
  const show = useCallback((past: KoshCurrent) => {
    setSession(past.session_id);
    setMessages(past.turns.map((t) => ({ id: nextId(), role: t.role, text: t.text, kind: t.kind ?? undefined, spoken: t.spoken, answer: t.answer })));
    setTurn({ ...NO_TURN, draft: past.draft, options: past.draft?.clarification?.options ?? [], progress: past.progress, wantsFile: past.wants_file ?? false });
  }, [setSession]);

  const openPast = useCallback(async (id: string) => {
    if (busy.current) return false;
    cancelListening();
    hush();
    try {
      const past = await koshApi.openPast(id);
      if (busy.current) return false;
      show(past);
      return true;
    } catch (err) {
      toast.error(errorMessage(err));
      return false;
    }
  }, [hush, cancelListening, show]);

  const reset = useCallback(() => {
    cancelListening();
    waiting.current = [];
    hush();
    setSession(null);
    setMessages([]);
    setTurn(NO_TURN);
  }, [hush, cancelListening, setSession]);

  /** Opening Mira always starts a new conversation; earlier ones are under Past conversations. */
  const openFresh = useCallback(() => {
    if (!isOpen && !busy.current) reset(); // a reply still on its way keeps its conversation
    if (!inline) setOpen(true); // the Copilot page already shows the conversation
  }, [isOpen, inline, reset]);

  const open = useCallback((opts?: { listen?: boolean; text?: string }) => {
    if (!allowed) return;
    openFresh();
    setSeed({ text: opts?.text ?? "", at: Date.now() });
    if (opts?.listen) void (checkFirst ? listenRef.current(true, true) : startTalk());
  }, [allowed, openFresh, checkFirst, startTalk]);

  const answerReminder = useCallback((id: string) => {
    if (!allowed) return;
    openFresh();
    void run("One moment…", "typed", () => koshApi.turn({ session_id: sessionId.current, reminder_id: id, language }));
  }, [allowed, openFresh, run, language]);

  /** The Copilot page hosts the conversation itself, so the floating window steps aside. */

  const close = useCallback(() => { cancelListening(); endTalk(); hush(); setOpen(false); }, [cancelListening, endTalk, hush]);

  // The conversation left the screen (closed, or its page was left): she must not go on listening to it, or she misses her name.
  const onScreen = isOpen || inline;
  useEffect(() => (onScreen ? () => { cancelRef.current(); endTalk(); hush(); setPhase((p) => (p === "recording" ? "idle" : p)); } : undefined), [onScreen, hush, endTalk]);

  const [called, setCalled] = useState<{ times: number; asked: boolean } | null>(null); // she has just heard her name
  const { state: wake, level: wakeLevel, retry: retryWake } = useWakeWord({
    enabled: allowed && wakeEnabled,
    supported: sarvamVoice,
    paused: phase !== "idle" || speaking || micTaken || talking,
    onWake: (rest) => {
      setCalled((c) => ({ times: (c?.times ?? 0) + 1, asked: rest !== "" }));
      if (!showing.current) openFresh(); // with the conversation on screen, her name carries on with it
      if (rest) send(rest, undefined, "spoken");
      void startTalk(); // and the conversation is on, until they end it
    },
  });

  // Too much talk without her name: she stops, to save credit. Say so, or she just seems deaf.
  useEffect(() => {
    if (wake !== "resting") return;
    toast.message("Mira stopped listening for her name", { id: "mira-resting", duration: Infinity, description: "She heard a lot of talk around her. Touch the screen or press a key, then say “Hey Mira”." });
    return () => { toast.dismiss("mira-resting"); };
  }, [wake]);

  // Push-to-talk: hold Space anywhere outside a text field.
  useEffect(() => {
    if (!allowed) return;
    const down = (e: KeyboardEvent) => {
      if (e.code !== "Space" || e.repeat || e.metaKey || e.ctrlKey || e.altKey || isTypingTarget(e.target)) return;
      if (document.querySelector('[role="dialog"]') && !isOpen) return; // another dialog owns the keyboard
      if (phase !== "idle" || mic.current) return;
      e.preventDefault();
      spaceHeld.current = true;
      setHolding(true);
      if (!inline) openFresh();
      void listenRef.current(false, checkFirst);
    };
    const up = (e: KeyboardEvent) => {
      if (e.code !== "Space" || !spaceHeld.current) return;
      spaceHeld.current = false;
      setHolding(false);
      e.preventDefault();
      if (phase === "recording") void finishListening();
      else cancelListening();
    };
    window.addEventListener("keydown", down);
    window.addEventListener("keyup", up);
    return () => { window.removeEventListener("keydown", down); window.removeEventListener("keyup", up); };
  }, [allowed, isOpen, inline, phase, checkFirst, openFresh, finishListening, cancelListening]);

  // Offline queue: count on mount, flush whenever the connection returns.
  useEffect(() => {
    if (!canLog) return;
    const flush = async () => {
      try {
        const { sent, attention } = await offlineQueue.flush();
        if (sent > 0) {
          toast.success(`${sent} offline capture${sent === 1 ? "" : "s"} synced`, attention ? { description: `${attention} need${attention === 1 ? "s" : ""} your attention in Capture.` } : undefined);
          refresh();
        }
      } catch { /* still offline; try again on the next reconnect */ }
      setQueued(await offlineQueue.count());
    };
    void flush();
    window.addEventListener("online", flush);
    return () => window.removeEventListener("online", flush);
  }, [canLog, refresh]);

  const setDraft = useCallback((draft: Draft) => setTurn((t) => ({ ...t, draft })), []);
  const draftFinished = useCallback((draft: Draft, action: "confirmed" | "discarded") => {
    setTurn({ ...NO_TURN, draft: action === "confirmed" ? draft : null });
    say({ role: "kosh", kind: action === "confirmed" ? "done" : "discarded",
      text: action === "discarded" ? "Okay, it's gone. Nothing was recorded." : draft.status === "posted" ? "Done. It's in your books." : "Done. It's waiting for approval." });
  }, [say]);

  const micProblem = recorder.state === "denied" || micDenied ? "Microphone access is blocked. Allow it in your browser's site settings, or type instead."
    : recorder.state === "unsupported" ? "This browser cannot record audio. Typing works everywhere." : null;

  const value: KoshController = {
    ...turn, messages, phase, workingLabel, seconds: recorder.seconds, maxSeconds: recorder.maxSeconds,
    holding, speaking, micProblem, queued, canSpeakBack: messages.at(-1)?.role === "kosh" && messages.at(-1)?.kind !== "error",
    isOpen, open, close, send: (text, choice, shown) => send(text, choice, "typed", shown), upload, answerReminder,
    listen: () => void (checkFirst ? listen(true, true) : startTalk()), talking, hearing, startTalk: () => void startTalk(), endTalk: () => { endTalk(); hush(); }, finishListening: () => void finishListening(), cancelListening,
    speakLast: () => void speakReply("stop"), hush,
    reset, sessionId: shownSession, openPast, setDraft, draftFinished, seed, setInline,
    voiceReplies, setVoiceReplies: (on) => { setVoicePref(on ? "1" : "0"); if (!on) hush(); },
    checkFirst, setCheckFirst: (on) => setCheckPref(on ? "1" : "0"),
    language, setLanguage: setLanguagePref,
    speaker, setSpeaker,
    wakeEnabled, setWakeEnabled: (on) => { setWakePref(on ? "1" : "0"); setWakeTold("1"); retryWake(); }, wake,
  };
  const capture = useMemo<CaptureController>(() => ({ isOpen, open, close }), [isOpen, open, close]);

  return (
    <KoshContext.Provider value={value}>
      <KoshLevelContext.Provider value={talking ? talkLevel : phase === "recording" ? recorder.level : wakeLevel}>
      <CaptureContext.Provider value={capture}>
        {children}
        {allowed && !inline && <KoshWindow />}
        {called && <WakeFlash key={called.times} asked={called.asked} onDone={() => setCalled(null)} />}
      </CaptureContext.Provider>
      </KoshLevelContext.Provider>
    </KoshContext.Provider>
  );
}
