import { beforeEach, describe, expect, it, vi } from "vitest";
import { arrived, EXAMPLES, firstWelcome, frameAt, keepWelcome, readWelcome, TICK_MS, WELCOME_OFF } from "@/lib/welcome";

const NAMES = ["Hey Mira", "Hello Mira"];
const SAID = EXAMPLES.map((e) => e.said);

describe("the typing", () => {
  it("starts empty and ends with every line whole", () => {
    expect(frameAt(0, NAMES, SAID)).toMatchObject({ name: "", lines: [], done: false });
    expect(frameAt(100_000, NAMES, SAID)).toEqual({ name: "Hello Mira", lines: SAID, typing: SAID.length, done: true });
  });
  it("shows both names, and moves one small step at a time", () => {
    const seen = new Set<string>();
    let before = frameAt(0, NAMES, SAID);
    for (let t = 1; t < 400; t += 1) {
      const now = frameAt(t, NAMES, SAID);
      seen.add(now.name);
      expect(Math.abs(now.name.length - before.name.length)).toBeLessThanOrEqual(2);
      expect(now.lines.join("").length - before.lines.join("").length).toBeLessThanOrEqual(1);
      before = now;
    }
    expect(seen.has("Hey Mira") && seen.has("Hello Mira")).toBe(true);
  });
  it("is over in about two seconds", () => {
    let t = 0;
    while (!frameAt(t, NAMES, SAID).done) t += 1;
    expect(t * TICK_MS).toBeLessThan(2200);
  });
});

describe("when it shows", () => {
  const store = () => { const kept = new Map<string, string>(); return { getItem: (k: string) => kept.get(k) ?? null, setItem: (k: string, v: string) => { kept.set(k, v); }, removeItem: (k: string) => { kept.delete(k); } }; };
  beforeEach(() => { vi.stubGlobal("window", { sessionStorage: store(), localStorage: store() }); });
  it("after signing in, and stays closed once closed", () => {
    expect(readWelcome()).toBeNull();
    arrived();
    expect(readWelcome()).toBe("big");
    keepWelcome(null);
    expect(readWelcome()).toBeNull();
  });
  it("never for someone who asked not to see it", () => {
    window.localStorage.setItem(WELCOME_OFF, "1");
    arrived();
    expect(readWelcome()).toBeNull();
  });
  it("on a new visit while still signed in, but only over the front page of the app", () => {
    expect(firstWelcome("/ledger")).toBeNull();
    expect(firstWelcome("/home")).toBe("big");
    keepWelcome("small");
    expect(firstWelcome("/home")).toBe("small");
    keepWelcome(null);
    expect(firstWelcome("/home")).toBeNull();
    arrived();
    expect(firstWelcome("/ledger")).toBe("small");
  });
});
