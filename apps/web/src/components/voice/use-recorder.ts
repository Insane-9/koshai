"use client";

import { useCallback, useEffect, useRef, useState } from "react";

export type RecorderState = "idle" | "requesting" | "recording" | "denied" | "unsupported";

const MAX_SECONDS = 30; // one REST transcription request covers at most 30 s of audio
const SPEECH_LEVEL = 0.09; // smoothed input level that counts as someone talking
const QUIET_AFTER_SPEECH_MS = 1500;
const NOBODY_SPOKE_MS = 7000;
const MIME_CANDIDATES = ["audio/webm;codecs=opus", "audio/ogg;codecs=opus", "audio/mp4", "audio/webm"];

/**
 * Microphone capture with a live input level (for the orb) and a hard 30-second ceiling.
 * Audio never leaves the page until `stop()` resolves and the caller chooses to upload it.
 */
export function useRecorder(onAutoStop?: (blob: Blob) => void, onNobodySpoke?: () => void) {
  const [state, setState] = useState<RecorderState>("idle");
  const [seconds, setSeconds] = useState(0);
  const [level, setLevel] = useState(0);
  const recorder = useRef<MediaRecorder | null>(null);
  const stream = useRef<MediaStream | null>(null);
  const audioCtx = useRef<AudioContext | null>(null);
  const raf = useRef<number | null>(null);
  const timer = useRef<number | null>(null);
  const chunks = useRef<Blob[]>([]);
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
    stream.current?.getTracks().forEach((t) => t.stop());
    stream.current = null;
    void audioCtx.current?.close().catch(() => undefined);
    audioCtx.current = null;
    recorder.current = null;
    setLevel(0);
  }, []);

  useEffect(() => cleanup, [cleanup]);

  /** `handsFree` ends the recording by itself once the speaker goes quiet (the blob arrives via `onAutoStop`). */
  const start = useCallback(async ({ handsFree = false }: { handsFree?: boolean } = {}): Promise<boolean> => {
    if (recorder.current) return true;
    if (typeof navigator === "undefined" || !navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") {
      setState("unsupported");
      return false;
    }
    setState("requesting");
    try {
      stream.current = await navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      });
    } catch {
      setState("denied");
      return false;
    }
    const mimeType = MIME_CANDIDATES.find((m) => MediaRecorder.isTypeSupported(m));
    const rec = new MediaRecorder(stream.current, mimeType ? { mimeType, audioBitsPerSecond: 32_000 } : undefined);
    chunks.current = [];
    rec.ondataavailable = (e) => e.data.size > 0 && chunks.current.push(e.data);
    rec.onstop = () => {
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
    audioCtx.current = new Ctx();
    const analyser = audioCtx.current.createAnalyser();
    analyser.fftSize = 512;
    audioCtx.current.createMediaStreamSource(stream.current).connect(analyser);
    const buffer = new Uint8Array(analyser.fftSize);
    let smooth = 0;
    const openedAt = performance.now();
    let lastSpeech: number | null = null;
    const tick = () => {
      analyser.getByteTimeDomainData(buffer);
      let sum = 0;
      for (const v of buffer) sum += ((v - 128) / 128) ** 2;
      smooth = smooth * 0.75 + Math.min(1, Math.sqrt(sum / buffer.length) * 3.2) * 0.25;
      setLevel(smooth);
      if (handsFree && rec.state === "recording") {
        const now = performance.now();
        if (smooth > SPEECH_LEVEL) lastSpeech = now;
        if (lastSpeech !== null && now - lastSpeech > QUIET_AFTER_SPEECH_MS) { rec.stop(); return; }
        if (lastSpeech === null && now - openedAt > NOBODY_SPOKE_MS) {
          resolveStop.current = () => undefined; // nothing was said: throw it away
          rec.stop();
          silent.current?.();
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
      if (elapsed >= MAX_SECONDS && recorder.current?.state === "recording") recorder.current.stop();
    }, 200);

    rec.start(250);
    setState("recording");
    return true;
  }, [cleanup]);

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
    const rec = recorder.current;
    if (rec && rec.state === "recording") {
      resolveStop.current = () => undefined;
      rec.stop();
    } else {
      cleanup();
      setState("idle");
    }
  }, [cleanup]);

  return { state, seconds, level, start, stop, cancel, maxSeconds: MAX_SECONDS };
}
