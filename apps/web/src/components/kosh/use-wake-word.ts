"use client";

import { useEffect, useRef, useState } from "react";
import { useRecorder } from "@/components/voice/use-recorder";
import { koshApi } from "@/lib/kosh";
import { afterWakePhrase } from "./wake-phrase";

const MIN_BYTES = 1200; // less than this is a knock, not words
const LONGEST_MS = 20_000; // nobody calls Mira with a speech: long talk is dropped, unsent
const AGAIN_MS = 250;
const AFTER_ERROR_MS = 30_000;

export type WakeState = "off" | "listening" | "paused" | "blocked" | "unsupported";

/**
 * "Hey Mira" while this tab is in front. The page itself notices when someone is talking; only that short clip goes to
 * Sarvam to be written down. Without the phrase, the words are dropped: nothing is stored or shown. Silence costs nothing.
 */
export function useWakeWord({ enabled, paused, supported, onWake }: { enabled: boolean; paused: boolean; supported: boolean; onWake: (rest: string) => void }): WakeState {
  const [visible, setVisible] = useState(true);
  const [blocked, setBlocked] = useState(false);
  const [round, setRound] = useState(0);
  const live = useRef(false);
  const openedAt = useRef(0);
  const timer = useRef<number | undefined>(undefined);
  const callback = useRef(onWake);
  useEffect(() => { callback.current = onWake; });

  useEffect(() => {
    const update = () => setVisible(document.visibilityState === "visible");
    update();
    document.addEventListener("visibilitychange", update);
    return () => document.removeEventListener("visibilitychange", update);
  }, []);

  const again = (ms: number) => { timer.current = window.setTimeout(() => { if (live.current) setRound((n) => n + 1); }, ms); };
  const heard = async (blob: Blob) => {
    if (!live.current) return;
    if (blob.size < MIN_BYTES || Date.now() - openedAt.current > LONGEST_MS) { again(AGAIN_MS); return; }
    try {
      const { text } = await koshApi.transcribe(blob);
      if (!live.current) return;
      const rest = afterWakePhrase(text.replace(/\s+/g, " "));
      if (rest !== null) { callback.current(rest); return; }
      again(AGAIN_MS);
    } catch {
      if (live.current) again(AFTER_ERROR_MS);
    }
  };
  const { start, cancel } = useRecorder((blob) => void heard(blob), () => again(AGAIN_MS));
  const run = enabled && supported && visible && !paused && !blocked;

  useEffect(() => {
    if (!run) return;
    live.current = true;
    openedAt.current = Date.now();
    void start({ handsFree: true }).then((ok) => {
      if (!live.current) cancel();
      else if (!ok) setBlocked(true);
    });
    return () => { live.current = false; window.clearTimeout(timer.current); cancel(); };
  }, [run, round, start, cancel]);

  if (!enabled) return "off";
  if (!supported) return "unsupported";
  if (blocked) return "blocked";
  return run ? "listening" : "paused";
}
