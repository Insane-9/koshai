import { describe, expect, it } from "vitest";
import { Ear, isHerself, type Heard } from "@/lib/ear";
import { loudnessOf } from "@/lib/speech";
import { encodeWav } from "@/lib/wav";

const MS = 40;
/** Syllables: loud with short dips, as speech is. */
const talk = (t: number, loud: number) => (t % 280 < 200 ? loud : loud * 0.15);
function play(ear: Ear, ms: number, mic: (t: number) => number, hers: (t: number) => number = () => 0): Heard[] {
  const out: Heard[] = [];
  for (let t = 0; t < ms; t += MS) { const h = ear.push(mic(t), hers(t), MS); if (h) out.push(h); }
  return out;
}
const quiet = () => 0.003;

describe("the ear", () => {
  it("hears words begin and end, and nothing in silence", () => {
    const ear = new Ear();
    expect(play(ear, 3000, quiet)).toEqual([]);
    expect(play(ear, 1500, (t) => talk(t, 0.12))).toEqual(["start"]);
    expect(play(ear, 1500, quiet)).toEqual(["end"]);
  });
  it("does not take a knock or a steady fan for words", () => {
    const ear = new Ear();
    play(ear, 2000, quiet);
    expect(play(ear, 1200, (t) => (t < 80 ? 0.4 : 0.003))).toEqual([]);
    expect(play(new Ear(), 6000, () => 0.03).filter((h) => h === "end")).toEqual([]);
  });
  it("still hears a person over a fan", () => {
    const ear = new Ear();
    play(ear, 4000, () => 0.03);
    expect(play(ear, 1500, (t) => 0.03 + talk(t, 0.12))).toContain("start");
  });
  it.each([0.02, 0.15, 0.4])("is not cut off by her own voice coming back (%d of it)", (back) => {
    const ear = new Ear();
    play(ear, 1500, quiet);
    const hers = (t: number) => talk(t, 0.18);
    expect(play(ear, 8000, (t) => 0.003 + hers(Math.max(0, t - 120)) * back, hers)).toEqual([]);
  });
  it.each([0.02, 0.15])("hears a person talk over her within half a second (%d comes back)", (back) => {
    const ear = new Ear();
    play(ear, 1500, quiet);
    const hers = (t: number) => talk(t, 0.18);
    play(ear, 2000, (t) => hers(t) * back, hers);
    expect(play(ear, 520, (t) => hers(t) * back + talk(t + 60, 0.14), hers)).toEqual(["start"]);
  });
  it("learns to wait longer for someone who pauses in the middle", () => {
    const ear = new Ear();
    play(ear, 1500, quiet);
    const first = ear.pause;
    for (let i = 0; i < 3; i += 1) { play(ear, 800, (t) => talk(t, 0.12)); play(ear, 1100, quiet); }
    expect(ear.pause).toBeGreaterThan(first);
    expect(ear.pause).toBeLessThanOrEqual(1700);
  });
});

describe("her own words", () => {
  it("are told apart from an answer", () => {
    const said = "₹5,000. Yeh paisa kis account se gaya? Options hain: Cash on Hand, Primary Bank Account.";
    expect(isHerself("yeh paisa kis account se gaya", said)).toBe(true);
    expect(isHerself("Cash on Hand", "Cash on Hand")).toBe(true);
    expect(isHerself("cash se", said)).toBe(false);
    expect(isHerself("nahi ruko, bank se diya tha", said)).toBe(false);
  });
  it("have a loudness read from the sound itself", () => {
    const sound = new Float32Array(16_000).map((_, i) => (i < 8000 ? 0 : Math.sin(i / 5) * 0.5));
    const { levels } = loudnessOf(new Uint8Array(encodeWav(sound, 16_000)));
    expect(levels).toHaveLength(20);
    expect(levels[2]).toBeLessThan(0.001);
    expect(levels[15]).toBeGreaterThan(0.3);
  });
});
