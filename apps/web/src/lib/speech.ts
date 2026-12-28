/** Playing a spoken reply: Sarvam's voice only. Without it the reply stays on screen, silent. */

import { onFirstTouch } from "./first-touch";

const WAIT_FOR_TOUCH_MS = 20_000;

let playing: HTMLAudioElement | null = null;
let release: (() => void) | null = null;
let loudness: { step: number; levels: number[] } | null = null;

const STEP_SECONDS = 0.05;

/** How loud each moment of a 16-bit WAV is. Anything else gives a steady guess. */
export function loudnessOf(bytes: Uint8Array): { step: number; levels: number[] } {
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const tag = (at: number) => String.fromCharCode(...bytes.subarray(at, at + 4));
  let rate = 0, channels = 1;
  if (bytes.length > 44 && tag(0) === "RIFF") {
    for (let at = 12; at + 8 <= bytes.length; ) {
      const name = tag(at), size = view.getUint32(at + 4, true), body = at + 8;
      if (name === "fmt ") { channels = view.getUint16(body + 2, true); rate = view.getUint32(body + 4, true); if (view.getUint16(body + 14, true) !== 16) break; }
      if (name === "data" && rate) {
        const last = Math.min(bytes.length, body + size), per = Math.max(1, Math.round(rate * STEP_SECONDS) * channels), levels: number[] = [];
        for (let from = body; from + 1 < last; from += per * 2) {
          let sum = 0, n = 0;
          for (let i = from; i + 1 < Math.min(last, from + per * 2); i += 2) { sum += (view.getInt16(i, true) / 32768) ** 2; n += 1; }
          levels.push(Math.sqrt(sum / n));
        }
        return { step: STEP_SECONDS, levels };
      }
      at = body + size + (size % 2);
    }
  }
  return { step: Infinity, levels: [0.15] };
}

/** How loud Mira is at this moment, 0 when she is silent: so that her own voice is not taken for the person's. */
export function playingLevel(): number {
  if (!playing || playing.paused || !loudness) return 0;
  return Math.max(0.001, loudness.levels[Number.isFinite(loudness.step) ? Math.floor(playing.currentTime / loudness.step) : 0] ?? 0);
}

export function stopSpeaking(): void {
  playing?.pause();
  playing = null;
  release?.();
  release = null;
}

function toBlobUrl(base64: string, mime: string): string {
  const bytes = Uint8Array.from(atob(base64), (c) => c.charCodeAt(0));
  loudness = loudnessOf(bytes);
  // A blob URL, not a data: URL: the page's Content-Security-Policy only allows blob: media.
  return URL.createObjectURL(new Blob([bytes], { type: mime }));
}

/** Speak and resolve when finished (or stopped). Resolves false when nothing could be played. */
export function speakAloud(speech: { text: string; language: string; audio_base64: string | null; mime: string | null }): Promise<boolean> {
  stopSpeaking();
  return new Promise((resolve) => {
    let url: string | null = null;
    let settled = false;
    const finish = (ok: boolean) => {
      if (settled) return;
      settled = true;
      if (url) URL.revokeObjectURL(url);
      release = null;
      resolve(ok);
    };
    let forget = () => {};
    release = () => { forget(); finish(false); };
    if (speech.audio_base64) {
      url = toBlobUrl(speech.audio_base64, speech.mime ?? "audio/wav");
      const audio = new Audio(url);
      playing = audio;
      audio.onended = () => finish(true);
      audio.onerror = () => finish(false);
      audio.play().catch((err: unknown) => {
        if (settled) return;
        if (!(err instanceof DOMException && err.name === "NotAllowedError")) { finish(false); return; }
        // Nobody has touched the page yet, so the browser holds the sound back: speak at the first touch instead.
        const timeout = window.setTimeout(() => { forget(); finish(false); }, WAIT_FOR_TOUCH_MS);
        const stopWaiting = onFirstTouch(() => { window.clearTimeout(timeout); if (!settled) audio.play().catch(() => finish(false)); });
        forget = () => { window.clearTimeout(timeout); stopWaiting(); };
      });
      return;
    }
    finish(false);
  });
}
