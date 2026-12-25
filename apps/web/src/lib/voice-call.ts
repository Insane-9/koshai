/**
 * One spoken call with a Sarvam Voice Agent, in the browser. Our server fetched the one-use address, so no key is here.
 * Messages are the ones Sarvam's own web kit exchanges: 16 kHz sound both ways, live words, and an end signal.
 */

export type CallState = "connecting" | "listening" | "speaking" | "ended";
export interface CallStart { url: string; language_name: string; variables: Record<string, string>; seconds: number }
interface Handlers {
  onState: (state: CallState) => void;
  onWords: (who: "mira" | "you", text: string) => void;
}
interface ServerMessage { type?: string; audio_base64?: string; role?: string; content?: string; event_id?: number }

const RATE = 16000;
const now = () => Date.now() / 1000;

export function toBase64(buffer: ArrayBuffer): string {
  let text = "";
  for (const byte of new Uint8Array(buffer)) text += String.fromCharCode(byte);
  return btoa(text);
}

export function toSamples(base64: string): Float32Array<ArrayBuffer> {
  const bytes = Uint8Array.from(atob(base64), (c) => c.charCodeAt(0));
  const view = new DataView(bytes.buffer);
  const out = new Float32Array(Math.floor(bytes.length / 2));
  for (let i = 0; i < out.length; i += 1) out[i] = view.getInt16(i * 2, true) / 32768;
  return out;
}

export class VoiceCall {
  private socket: WebSocket | null = null;
  private audio: AudioContext | null = null;
  private mic: MediaStream | null = null;
  private playing = new Set<AudioBufferSourceNode>();
  private playUntil = 0;
  private limit: number | null = null;
  private over = false;

  constructor(private readonly handlers: Handlers) {}

  /** Asks for the microphone first, so a refusal does not use up a paid call. Rejects if the call cannot start. */
  async start(getCall: () => Promise<CallStart>): Promise<void> {
    this.handlers.onState("connecting");
    try {
      this.audio = new AudioContext();
      this.mic = await navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      });
      await this.audio.audioWorklet.addModule("/pcm-capture.js");
      await this.audio.resume();
      if (this.over) return this.release();
      const call = await getCall();
      if (this.over) return;
      await this.connect(call);
    } catch (error) {
      this.end();
      throw error;
    }
  }

  private connect(call: CallStart): Promise<void> {
    const url = new URL(call.url);
    for (const [key, value] of Object.entries({
      user_identifier: "payment-link", user_identifier_type: "custom", interaction_type: "call",
      input_sample_rate: String(RATE), output_sample_rate: String(RATE),
    })) url.searchParams.set(key, value);
    return new Promise((resolve, reject) => {
      const socket = new WebSocket(url);
      this.socket = socket;
      const tooSlow = window.setTimeout(() => { reject(new Error("no answer")); }, 12_000);
      socket.onopen = () => {
        window.clearTimeout(tooSlow);
        this.send({ type: "client.action.interaction_start", agent_variables: call.variables, initial_language_name: call.language_name });
        this.listen();
        this.handlers.onState("listening");
        this.limit = window.setTimeout(() => this.end(), call.seconds * 1000);
        resolve();
      };
      socket.onmessage = (event) => this.receive(event.data);
      socket.onclose = () => { window.clearTimeout(tooSlow); reject(new Error("closed")); this.finishSpeaking(); };
    });
  }

  private listen(): void {
    if (!this.audio || !this.mic) return;
    const capture = new AudioWorkletNode(this.audio, "pcm-capture", { numberOfOutputs: 0 });
    capture.port.onmessage = (event: MessageEvent<ArrayBuffer>) =>
      this.send({ type: "client.media.audio_chunk", audio_base64: toBase64(event.data), format: "audio/wav", sample_rate: RATE });
    this.audio.createMediaStreamSource(this.mic).connect(capture);
  }

  private send(message: Record<string, unknown>): void {
    if (this.socket?.readyState === WebSocket.OPEN) this.socket.send(JSON.stringify({ origin: "client", timestamp: now(), ...message }));
  }

  private receive(raw: unknown): void {
    let message: ServerMessage;
    try { message = JSON.parse(String(raw)) as ServerMessage; } catch { return; }
    if (message.type === "server.media.audio_chunk" && message.audio_base64) this.play(message.audio_base64);
    else if (message.type === "server.event.user_interrupt") this.hush();
    else if (message.type === "server.event.transcription" && message.content) this.handlers.onWords(message.role === "user" ? "you" : "mira", message.content);
    else if (message.type === "server.system.ping") this.send({ type: "client.system.pong", event_id: message.event_id });
    else if (message.type === "server.action.interaction_end") this.finishSpeaking();
  }

  private play(base64: string): void {
    if (!this.audio || this.over) return;
    const samples = toSamples(base64);
    if (!samples.length) return;
    const buffer = this.audio.createBuffer(1, samples.length, RATE);
    buffer.copyToChannel(samples, 0);
    const source = this.audio.createBufferSource();
    source.buffer = buffer;
    source.connect(this.audio.destination);
    // A small head start hides uneven arrival.
    const at = Math.max(this.playUntil, this.audio.currentTime + (this.playing.size ? 0 : 0.15));
    this.playUntil = at + buffer.duration;
    if (!this.playing.size) this.handlers.onState("speaking");
    this.playing.add(source);
    source.onended = () => {
      this.playing.delete(source);
      if (!this.playing.size && !this.over) this.handlers.onState("listening");
    };
    source.start(at);
  }

  private hush(): void {
    for (const source of this.playing) { source.onended = null; source.stop(); }
    this.playing.clear();
    this.playUntil = 0;
    if (!this.over) this.handlers.onState("listening");
  }

  /** The other side has gone: let Mira's last words play out, then close. */
  private finishSpeaking(): void {
    if (this.over) return;
    const left = this.audio ? Math.max(0, this.playUntil - this.audio.currentTime) : 0;
    if (this.limit) window.clearTimeout(this.limit);
    this.limit = window.setTimeout(() => this.end(), left * 1000);
  }

  end(): void {
    if (this.over) return;
    this.over = true;
    if (this.limit) window.clearTimeout(this.limit);
    this.send({ type: "client.action.interaction_end" });
    this.hush();
    this.release();
    this.handlers.onState("ended");
  }

  private release(): void {
    this.socket?.close();
    this.mic?.getTracks().forEach((t) => t.stop());
    this.mic = null;
    if (this.audio && this.audio.state !== "closed") void this.audio.close();
  }
}
