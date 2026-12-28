"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { onFirstTouch } from "@/lib/first-touch";

export type RecorderState = "idle" | "requesting" | "recording" | "denied" | "unsupported";

const MAX_SECONDS = 30; // one REST transcription request covers at most 30 s of audio
// Someone is talking when the level is well above the room's own noise. A phone at arm's length is much quieter than a laptop.
const QUIETEST_SPEECH = 0.04;
const LOUDEST_ROOM = 0.12;
const ABOVE_ROOM = 2.5;
const SETTLE_MS = 400;
// A fan, an AC or music never dips; speech does, between syllables and words. So the quietest moment of the last while is the room.
const DIP_MS = 1200;
const ABOVE_STEADY = 1.6;
const QUIET_AFTER_SPEECH_MS = 1500;
const NOBODY_SPOKE_MS = 7000;
const MIME_CANDIDATES = ["audio/webm;codecs=opus", "audio/ogg;codecs=opus", "audio/mp4", "audio/webm"];

/**
 * Microphone capture with a live input level (for the orb) and a hard ceiling: 30 seconds unless the caller asks for longer.
 * Audio never leaves the page until `stop()` resolves and the caller chooses to upload it.
 */
export function useRecorder(onAutoStop?: (blob: Blob) => void, onNobodySpoke?: () => void, maxSeconds = MAX_SECONDS) {
  const [state, setState] = useState<RecorderState>("idle");
  const [seconds, setSeconds] = useState(0);
  const [level, setLevel] = useState(0);
  const recorder = useRef<MediaRecorder | null>(null);
  const stream = useRef<MediaStream | null>(null);
  const audioCtx = useRef<AudioContext | null>(null);
  const raf = useRef<number | null>(null);
  const timer = useRef<number | null>(null);
  const chunks = useRef<Blob[]>([]);
  const attempt = useRef(0); // a start that was cancelled while the browser was still asking for the microphone must not go on
  const held = useRef(false); // keep the microphone open between recordings
  const room = useRef(0.036); // how loud this room is when nobody speaks
  const recent = useRef<{ at: number; level: number }[]>([]); // levels of the last DIP_MS, kept between recordings
  const resolveStop = useRef<((blob: Blob | null) => void) | null>(null);
  const autoStop = useRef(onAutoStop);
  const silent = useRef(onNobodySpoke);
  useEffect(() => {
    autoStop.current = onAutoStop;
    silent.current = onNobodySpoke;
  });

  const cleanup = useCallback(() => {
    if (raf.current) cancelAnimationFrame(raf.current);
    if (timer.current) window.clearInterval(timer.current);
    raf.current = null;
    timer.current = null;
    recorder.current = null;
    setLevel(0);
    if (held.current) return;
    stream.current?.getTracks().forEach((t) => t.stop());
    stream.current = null;
    void audioCtx.current?.close().catch(() => undefined);
    audioCtx.current = null;
  }, []);

  useEffect(() => () => { attempt.current += 1; held.current = false; cleanup(); }, [cleanup]);

  /**
   * `handsFree` ends the recording by itself once the speaker goes quiet (the blob arrives via `onAutoStop`).
   * `hold` keeps the microphone open afterwards, so the next `start` misses nothing; `cancel` lets go of it.
   * `leastMs` is how much sound counts as talking: a knock or a click is shorter, and the recording goes on.
   * Resolves true when recording, false when there is no microphone to use, null when it was cancelled before it began.
   */
  const start = useCallback(async ({ handsFree = false, hold = false, quietMs = QUIET_AFTER_SPEECH_MS, leastMs = 0 }: { handsFree?: boolean; hold?: boolean; quietMs?: number; leastMs?: number } = {}): Promise<boolean | null> => {
    if (recorder.current) return true;
    const mine = (attempt.current += 1);
    if (typeof navigator === "undefined" || !navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") {
      setState("unsupported");
      return false;
    }
    held.current = hold;
    if (stream.current && !stream.current.getAudioTracks().some((t) => t.readyState === "live")) { // unplugged, or taken by a call
      held.current = false;
      cleanup();
      held.current = hold;
    }
    if (!stream.current) {
      setState("requesting");
      try {
        const opened = await navigator.mediaDevices.getUserMedia({
          audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
        });
        if (mine !== attempt.current) { opened.getTracks().forEach((t) => t.stop()); return null; }
        stream.current = opened;
      } catch {
        if (mine !== attempt.current) return null;
        held.current = false;
        setState("denied");
        return false;
      }
    }
    const mimeType = MIME_CANDIDATES.find((m) => MediaRecorder.isTypeSupported(m));
    const rec = new MediaRecorder(stream.current, mimeType ? { mimeType, audioBitsPerSecond: 32_000 } : undefined);
    chunks.current = [];
    rec.ondataavailable = (e) => e.data.size > 0 && chunks.current.push(e.data);
    rec.onstop = () => {
      source.disconnect();
      const blob = chunks.current.length ? new Blob(chunks.current, { type: rec.mimeType || "audio/webm" }) : null;
      cleanup();
      setState("idle");
      if (resolveStop.current) {
        resolveStop.current(blob);
        resolveStop.current = null;
      } else if (blob) {
        autoStop.current?.(blob);
      }
    };
    recorder.current = rec;

    // Input level for the orb: RMS of the time-domain signal, smoothed.
    const Ctx = window.AudioContext ?? (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
    const ctx = (audioCtx.current ??= new Ctx());
    // Phones may keep the meter asleep until the screen is touched; asleep, it would report silence for ever.
    if (ctx.state !== "running") {
      void ctx.resume().catch(() => undefined);
      onFirstTouch(() => { if (ctx.state !== "running" && ctx.state !== "closed") void ctx.resume().catch(() => undefined); });
    }
    const analyser = ctx.createAnalyser();
    analyser.fftSize = 512;
    const source = ctx.createMediaStreamSource(stream.current);
    source.connect(analyser);
    const buffer = new Uint8Array(analyser.fftSize);
    let smooth = 0;
    const openedAt = performance.now();
    let lastSpeech: number | null = null;
    let peak = 0;
    let talked = 0; // milliseconds above the room
    let before = openedAt;
    if (openedAt - (recent.current.at(-1)?.at ?? 0) > 500) recent.current = []; // the microphone was off meanwhile
    const tick = () => {
      analyser.getByteTimeDomainData(buffer);
      let sum = 0;
      for (const v of buffer) sum += ((v - 128) / 128) ** 2;
      smooth = smooth * 0.75 + Math.min(1, Math.sqrt(sum / buffer.length) * 3.2) * 0.25;
      setLevel(smooth);
      if (handsFree && rec.state === "recording") {
        const now = performance.now();
        const past = recent.current;
        past.push({ at: now, level: smooth });
        while (past.length && now - past[0]!.at > DIP_MS) past.shift();
        const steady = past.length && now - past[0]!.at > DIP_MS * 0.9 ? Math.min(...past.map((p) => p.level)) * ABOVE_STEADY : 0;
        if (smooth > Math.max(steady, Math.min(LOUDEST_ROOM, Math.max(QUIETEST_SPEECH, room.current * ABOVE_ROOM)))) { lastSpeech = now; peak = Math.max(peak, smooth); talked += Math.min(100, now - before); }
        before = now;
        if (lastSpeech !== null && peak < steady) { lastSpeech = null; peak = 0; talked = 0; } // what sounded like the start of talk was only the room
        if (now - openedAt > SETTLE_MS) room.current = Math.min(smooth, room.current + 0.0001);
        if (lastSpeech !== null && now - lastSpeech > quietMs) {
          if (talked >= leastMs) { rec.stop(); return; }
          lastSpeech = null; peak = 0; talked = 0;
        }
        if (lastSpeech === null && now - openedAt > NOBODY_SPOKE_MS) {
          resolveStop.current = () => silent.current?.(); // nothing was said: throw it away, and say so once it has really stopped
          rec.stop();
          return;
        }
      }
      raf.current = requestAnimationFrame(tick);
    };
    tick();

    setSeconds(0);
    const startedAt = Date.now();
    timer.current = window.setInterval(() => {
      const elapsed = (Date.now() - startedAt) / 1000;
      setSeconds(Math.floor(elapsed));
      if (elapsed >= maxSeconds && recorder.current?.state === "recording") recorder.current.stop();
    }, 200);

    rec.start(250);
    setState("recording");
    return true;
  }, [cleanup, maxSeconds]);

  /** Stop and return the recording (null when nothing was captured). */
  const stop = useCallback((): Promise<Blob | null> => {
    const rec = recorder.current;
    if (!rec || rec.state !== "recording") return Promise.resolve(null);
    return new Promise((resolve) => {
      resolveStop.current = resolve;
      rec.stop();
    });
  }, []);

  /** Throw the recording away. */
  const cancel = useCallback(() => {
    attempt.current += 1;
    held.current = false;
    const rec = recorder.current;
    if (rec && rec.state === "recording") {
      resolveStop.current = () => undefined;
      rec.stop();
    } else {
      cleanup();
      setState("idle");
    }
  }, [cleanup]);

  return { state, seconds, level, start, stop, cancel, maxSeconds };
}
