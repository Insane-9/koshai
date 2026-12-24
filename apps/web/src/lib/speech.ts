/** Playing a spoken reply: Sarvam's voice only. Without it the reply stays on screen, silent. */

let playing: HTMLAudioElement | null = null;
let release: (() => void) | null = null;

export function stopSpeaking(): void {
  playing?.pause();
  playing = null;
  release?.();
  release = null;
}

function toBlobUrl(base64: string, mime: string): string {
  const bytes = Uint8Array.from(atob(base64), (c) => c.charCodeAt(0));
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
    release = () => finish(false);
    if (speech.audio_base64) {
      url = toBlobUrl(speech.audio_base64, speech.mime ?? "audio/wav");
      const audio = new Audio(url);
      playing = audio;
      audio.onended = () => finish(true);
      audio.onerror = () => finish(false);
      audio.play().catch(() => finish(false));
      return;
    }
    finish(false);
  });
}
