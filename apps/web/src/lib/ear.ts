/**
 * Hears where someone's words begin and end, in short pieces of microphone sound. It adapts: to how noisy the room is, to how
 * loudly Mira's own voice comes back into the microphone, and to how long this person pauses in the middle of a sentence.
 */
const QUIETEST_SPEECH = 0.0125;
const LOUDEST_ROOM = 0.0375;
const ABOVE_ROOM = 2.5;
const DIP_MS = 1200;            // speech dips between words, a fan never does: the quietest moment of this long is the room
const ABOVE_STEADY = 1.6;
const ABOVE_ECHO = 1.8;
const ECHO_MS = 320;            // her voice comes back a little later than it is played
const START_MS = 120;           // a knock is shorter than this
const START_OVER_HER_MS = 240;  // cutting her off takes a little more
const PAUSE_MS = 850;
const LONGEST_PAUSE_MS = 1700;
const TOO_SOON_MS = 1300;       // speaking again this soon after we thought they had finished: they had not

export type Heard = "start" | "end" | "nothing" | null;

export class Ear {
  /** Someone is speaking now. */
  speaking = false;
  /** How much of her own voice comes back. Starts careful and settles during her first words. */
  echo = 0.5;
  pause = PAUSE_MS;
  private room = 0.011;
  private now = 0;
  private levels: { at: number; level: number }[] = [];
  private played: { at: number; level: number }[] = [];
  private voiced = 0;
  private playing = 0;
  private lastVoice = 0;
  private peak = 0;
  private endedAt = -Infinity;

  /** `level` is what the microphone hears and `playing` what the speaker gives, both 0 to 1 (RMS), for the next `ms`. */
  push(level: number, playing: number, ms: number): Heard {
    this.now += ms;
    const now = this.now;
    this.levels.push({ at: now, level });
    while (now - this.levels[0]!.at > DIP_MS) this.levels.shift();
    this.played.push({ at: now, level: playing });
    while (now - this.played[0]!.at > ECHO_MS) this.played.shift();
    const hers = Math.max(...this.played.map((p) => p.level));
    const steady = now - this.levels[0]!.at > DIP_MS * 0.9 ? Math.min(...this.levels.map((p) => p.level)) * ABOVE_STEADY : 0;
    const own = hers * this.echo * ABOVE_ECHO;
    const bar = Math.max(steady, own, Math.min(LOUDEST_ROOM, Math.max(QUIETEST_SPEECH, this.room * ABOVE_ROOM)));
    const voice = level > bar;

    this.playing = playing > 0 ? this.playing + ms : 0;
    if (this.playing > ECHO_MS && hers > 0.02 && !this.speaking) {
      // Learn the echo from the loudest of the last moments, as it comes back late: down quickly, and up only by what did not pass for a person.
      const back = Math.min(1, Math.max(...this.levels.filter((l) => now - l.at <= ECHO_MS).map((l) => l.level)) / hers);
      if (back < this.echo) this.echo += (back - this.echo) * 0.12;
      else if (!voice) this.echo += (back - this.echo) * 0.05;
    }
    if (!voice && !this.speaking) this.room = Math.min(level, this.room + 0.0012 * (ms / 40));

    if (voice) { this.voiced += ms; this.lastVoice = now; this.peak = Math.max(this.peak, level); }
    else if (!this.speaking) this.voiced = Math.max(0, this.voiced - ms);

    if (!this.speaking) {
      if (this.voiced < (hers > 0.01 ? START_OVER_HER_MS : START_MS)) return null;
      this.speaking = true;
      if (now - this.endedAt < TOO_SOON_MS) this.pause = Math.min(LONGEST_PAUSE_MS, this.pause + 250);
      else this.pause = Math.max(PAUSE_MS, this.pause - 50);
      return "start";
    }
    if (steady > this.peak) { this.reset(); return "nothing"; } // it only got noisier in here
    if (now - this.lastVoice <= this.pause) return null;
    this.reset();
    this.endedAt = now;
    return "end";
  }

  /** What was taken for a person was her own voice, or no words at all. */
  mistaken(): void { this.echo = Math.min(1, this.echo * 1.6 + 0.02); }

  private reset(): void { this.speaking = false; this.voiced = 0; this.peak = 0; }
}

const words = (text: string) => text.toLowerCase().replace(/[^\p{L}\p{M}\p{N}\s]/gu, " ").split(/\s+/).filter(Boolean);

/** The microphone picked up Mira herself: nearly every word is one she was saying. */
export function isHerself(heard: string, said: string): boolean {
  const mine = words(heard), hers = new Set(words(said));
  return mine.length >= 3 && mine.filter((w) => hers.has(w)).length / mine.length >= 0.75;
}
