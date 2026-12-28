"use client";

import { useEffect, useRef, useState } from "react";
import { useRecorder } from "@/components/voice/use-recorder";
import { ApiError } from "@/lib/api";
import { koshApi } from "@/lib/kosh";
import { afterWakePhrase } from "./wake-phrase";

const MIN_BYTES = 1200; // less than this is a knock, not words
const LONGEST_MS = 20_000; // nobody calls Mira with a speech: long talk is dropped, unsent
const LEAST_MS = 200; // "Hey Mira" is about 600; a knock, a key or a click is under this
const QUIET_MS = 900; // shorter than in a conversation, so she answers to her name quickly
const AFTER_CALL_MS = 1500; // her name was heard: the next clip is still part of that
const AFTER_ERROR_MS = 10_000; // the connection or the service is in trouble: wait a little
const REST_AFTER = 20; // clips in a row without her name (a TV, a meeting): stop spending until someone touches the screen

export type WakeState = "off" | "listening" | "resting" | "paused" | "blocked" | "unsupported";

/**
 * "Hey Mira" while this tab is in front. The page itself notices when someone is talking; only that short clip goes to
 * Sarvam to be written down. Without the phrase, the words are dropped: nothing is stored or shown. Silence costs nothing.
 * The microphone is asked for as soon as this runs, which is when the app opens.
 */
export function useWakeWord({ enabled, paused, supported, onWake }: { enabled: boolean; paused: boolean; supported: boolean; onWake: (rest: string) => void }): { state: WakeState; level: number; retry: () => void } {
  const [visible, setVisible] = useState(true);
  const [blocked, setBlocked] = useState(false);
  const [round, setRound] = useState(0);
  const [resting, setResting] = useState(false);
  const misses = useRef(0);
  const live = useRef(false);
  const openedAt = useRef(0);
  const quietUntil = useRef(0); // clips are not sent before this
  const timer = useRef<number | undefined>(undefined);
  const callback = useRef(onWake);
  useEffect(() => { callback.current = onWake; });

  useEffect(() => {
    const update = () => setVisible(document.visibilityState === "visible");
    update();
    document.addEventListener("visibilitychange", update);
    return () => document.removeEventListener("visibilitychange", update);
  }, []);

  // Allowed again in the browser's site settings: carry on without a reload.
  useEffect(() => {
    let permission: PermissionStatus | undefined;
    let gone = false;
    const changed = () => setBlocked(permission?.state === "denied");
    navigator.permissions?.query({ name: "microphone" as PermissionName }).then((p) => {
      if (gone) return;
      permission = p;
      p.addEventListener("change", changed);
    }).catch(() => undefined); // some browsers cannot say; the switch in Voice settings asks again
    return () => { gone = true; permission?.removeEventListener("change", changed); };
  }, []);

  useEffect(() => {
    const touched = () => { misses.current = 0; setResting(false); };
    window.addEventListener("pointerdown", touched, true);
    window.addEventListener("keydown", touched, true);
    return () => { window.removeEventListener("pointerdown", touched, true); window.removeEventListener("keydown", touched, true); };
  }, []);

  const again = (ms: number) => { timer.current = window.setTimeout(() => { if (live.current) setRound((n) => n + 1); }, ms); };
  const heard = async (blob: Blob) => {
    if (!live.current) return;
    const words = blob.size >= MIN_BYTES && Date.now() - openedAt.current <= LONGEST_MS;
    again(0); // listen on while this clip is being checked: a gap here cut the "hey" off "Hey Mira"
    if (!words || Date.now() < quietUntil.current) return;
    try {
      const { text } = await koshApi.transcribe(blob, true);
      if (!live.current || Date.now() < quietUntil.current) return;
      const rest = afterWakePhrase(text.replace(/\s+/g, " "));
      if (rest !== null) { misses.current = 0; quietUntil.current = Date.now() + AFTER_CALL_MS; callback.current(rest); return; }
    } catch (err) {
      // A cough or a door has no words in it: a miss like any other. Anything else is a fault, so send nothing for a while.
      if (!(err instanceof ApiError && err.status >= 400 && err.status < 500 && err.status !== 429)) { quietUntil.current = Date.now() + AFTER_ERROR_MS; return; }
    }
    if ((misses.current += 1) >= REST_AFTER && live.current) setResting(true);
  };
  const { start, cancel, level } = useRecorder((blob) => void heard(blob), () => again(0));
  const run = enabled && supported && visible && !paused && !blocked && !resting;

  useEffect(() => {
    if (!run) return;
    live.current = true;
    openedAt.current = Date.now();
    void start({ handsFree: true, hold: true, quietMs: QUIET_MS, leastMs: LEAST_MS }).then((ok) => {
      if (!live.current) cancel();
      else if (ok === false) setBlocked(true);
    });
    return () => { live.current = false; window.clearTimeout(timer.current); };
  }, [run, round, start, cancel]);
  useEffect(() => (run ? cancel : undefined), [run, cancel]); // let go of the microphone only when listening ends, not between clips

  const state = !enabled ? "off" : !supported ? "unsupported" : blocked ? "blocked" : run ? "listening" : resting ? "resting" : "paused";
  return { state, level, retry: () => setBlocked(false) };
}
