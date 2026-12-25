import { describe, expect, it } from "vitest";
import { addDays, fill, longDay, TALK_LANGUAGES, WORDS } from "@/app/talk/words";
import { toBase64, toSamples } from "@/lib/voice-call";

describe("sound pieces", () => {
  it("come back as they went", () => {
    const samples = toSamples(toBase64(new Int16Array([0, 16384, -32768, 32767]).buffer));
    expect([...samples].map((x) => Math.round(x * 100) / 100)).toEqual([0, 0.5, -1, 1]);
  });
  it("ignore half a sample", () => expect(toSamples(btoa("abc"))).toHaveLength(1));
});

describe("words on the payment page", () => {
  it("exist in every language, with the same blanks to fill", () => {
    const blanks = (s: string) => (s.match(/\{\w+\}/g) ?? []).sort().join();
    for (const [code] of TALK_LANGUAGES)
      for (const [key, english] of Object.entries(WORDS["en-IN"])) {
        const text = WORDS[code][key as keyof (typeof WORDS)["en-IN"]];
        expect(text, `${code} ${key}`).toBeTruthy();
        expect(blanks(text), `${code} ${key}`).toBe(blanks(english));
      }
  });
  it("name the day in each language with ordinary digits", () => {
    for (const [code] of TALK_LANGUAGES) expect(longDay("2027-01-05", code)).toContain("5");
    expect(longDay("2027-01-05", "od-IN")).not.toContain("January");
  });
  it("cross the year end", () => expect(addDays("2026-12-31", 1)).toBe("2027-01-01"));
  it("fill blanks once", () => expect(fill("{a} on {b}", { a: "₹5", b: "{a}" })).toBe("₹5 on {a}"));
});
