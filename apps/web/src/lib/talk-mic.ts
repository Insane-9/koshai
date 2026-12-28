import { Ear } from "./ear";
import { onFirstTouch } from "./first-touch";
import { playingLevel } from "./speech";
import { encodeWav } from "./wav";

const RATE = 16_000;            // public/pcm-capture.js
const BEFORE_MS = 480;          // kept from before the first word was noticed, so it is not cut
const LONGEST_MS = 28_000;      // one transcription covers 30 seconds

interface Handlers {
  onStart: (overHer: boolean) => void;
  /** Their words as a WAV. `overHer`: they began while she was speaking. null = it was not speech after all. */
  onWords: (wav: Blob | null, overHer: boolean) => void;
  onLevel: (level: number) => void;
  /** The microphone was unplugged or taken away. */
  onLost: () => void;
}

/** The microphone of a conversation: open until it is closed, through her thinking and her speaking. Nothing leaves the page but words. */
export class TalkMic {
  readonly ear = new Ear();
  private stream: MediaStream | null = null;
  private audio: AudioContext | null = null;
  private pieces: Float32Array[] = [];
  private over = false;
  private overHer = false;

  constructor(private readonly on: Handlers) {}

  /** False when there is no microphone to use. */
  async open(): Promise<boolean> {
    if (!navigator.mediaDevices?.getUserMedia || typeof AudioWorkletNode === "undefined") return false;
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
      this.stream = stream;
      if (this.over) { this.close(); return true; }
      const audio = (this.audio = new AudioContext());
      await audio.audioWorklet.addModule("/pcm-capture.js");
      if (this.over) { this.close(); return true; }
      if (audio.state !== "running") { // phones may keep it asleep until the screen is touched
        void audio.resume().catch(() => undefined);
        onFirstTouch(() => { if (audio.state === "suspended") void audio.resume().catch(() => undefined); });
      }
      const node = new AudioWorkletNode(audio, "pcm-capture", { numberOfOutputs: 0 });
      node.port.onmessage = (e: MessageEvent<ArrayBuffer>) => this.take(new Int16Array(e.data));
      audio.createMediaStreamSource(stream).connect(node);
      stream.getAudioTracks()[0]?.addEventListener("ended", () => { if (!this.over) this.on.onLost(); });
      return true;
    } catch {
      this.close();
      return false;
    }
  }

  private take(raw: Int16Array): void {
    if (this.over) return;
    const piece = Float32Array.from(raw, (v) => v / 32768);
    let sum = 0;
    for (const v of piece) sum += v * v;
    const level = Math.sqrt(sum / piece.length);
    const ms = (piece.length / RATE) * 1000;
    const hers = playingLevel();
    this.on.onLevel(Math.min(1, level * 5));
    const heard = this.ear.push(level, hers, ms);
    this.pieces.push(piece);
    if (heard === "start") { this.overHer = hers > 0; this.on.onStart(this.overHer); }
    else if (heard === "end") this.finish();
    else if (heard === "nothing") { this.pieces = []; this.on.onWords(null, this.overHer); }
    else if (this.ear.speaking) { if (this.pieces.length * ms >= LONGEST_MS) this.finish(); }
    else while (this.pieces.length * ms > BEFORE_MS) this.pieces.shift();
  }

  private finish(): void {
    const all = new Float32Array(this.pieces.reduce((n, p) => n + p.length, 0));
    let at = 0;
    for (const p of this.pieces) { all.set(p, at); at += p.length; }
    this.pieces = [];
    this.on.onWords(new Blob([encodeWav(all, RATE)], { type: "audio/wav" }), this.overHer);
  }

  close(): void {
    this.over = true;
    this.pieces = [];
    this.stream?.getTracks().forEach((t) => t.stop());
    this.stream = null;
    if (this.audio && this.audio.state !== "closed") void this.audio.close().catch(() => undefined);
    this.audio = null;
  }
}
