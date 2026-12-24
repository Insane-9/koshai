import { describe, expect, it } from "vitest";
import { fyLabel, fyStart, inr, inrCompact, parseRupees, rupeesInput, shortHash, titleCase } from "../format";

describe("inr", () => {
  it("groups in lakhs and crores", () => {
    expect(inr(12345678)).toBe("₹1,23,456.78");
    expect(inr(100)).toBe("₹1.00");
    expect(inr(99999999999)).toBe("₹99,99,99,999.99");
    expect(inr(0)).toBe("₹0.00");
  });
  it("handles negatives, strings and bigints without floating point", () => {
    expect(inr(-150000000)).toBe("−₹15,00,000.00");
    expect(inr("9007199254740993")).toBe("₹9,00,71,99,25,47,409.93"); // beyond Number.MAX_SAFE_INTEGER
    expect(inr(5n)).toBe("₹0.05");
    expect(inr(-12345, { sign: "accounting" })).toBe("(₹123.45)");
  });
  it("renders missing values as a dash, never as zero", () => {
    expect(inr(null)).toBe("—");
    expect(inr(undefined)).toBe("—");
    expect(inr("not a number")).toBe("—");
  });
  it("supports options", () => {
    expect(inr(1250000, { paise: false })).toBe("₹12,500");
    expect(inr(1250000, { paise: "auto" })).toBe("₹12,500");
    expect(inr(1250050, { paise: "auto" })).toBe("₹12,500.50");
    expect(inr(1250000, { symbol: false })).toBe("12,500.00");
  });
});

describe("inrCompact", () => {
  it("uses Indian units", () => {
    expect(inrCompact(1250000000)).toBe("₹1.25 Cr");
    expect(inrCompact(15000000)).toBe("₹1.5 L");
    expect(inrCompact(840000)).toBe("₹8.4 K");
    expect(inrCompact(45000)).toBe("₹450");
    expect(inrCompact(-25000000)).toBe("−₹2.5 L");
  });
});

describe("parseRupees", () => {
  it("accepts Indian-formatted input and returns paise", () => {
    expect(parseRupees("1,23,456.78")).toBe(12345678);
    expect(parseRupees("₹ 500")).toBe(50000);
    expect(parseRupees("0.5")).toBe(50);
    expect(parseRupees("19.99")).toBe(1999); // 19.99 * 100 is 1998.9999… in floating point
  });
  it("rejects anything that is not a plain amount", () => {
    for (const bad of ["", "abc", "1.234", "-5", "1e5", "12,34.5.6"]) expect(parseRupees(bad)).toBeNull();
  });
  it("round-trips with rupeesInput", () => {
    for (const minor of [0, 5, 50, 1999, 12345678]) expect(parseRupees(rupeesInput(minor))).toBe(minor);
  });
});

describe("financial year helpers", () => {
  it("starts on 1 April", () => {
    expect(fyStart("2026-12-23")).toBe("2026-04-01");
    expect(fyStart("2027-03-31")).toBe("2026-04-01");
    expect(fyStart("2027-04-01")).toBe("2027-04-01");
    expect(fyLabel("2026-12-23")).toBe("FY 2026–27");
    expect(fyLabel("2026-01-15")).toBe("FY 2025–26");
  });
});

describe("text helpers", () => {
  it("formats identifiers for display", () => {
    expect(titleCase("needs_clarification")).toBe("Needs Clarification");
    expect(shortHash("a".repeat(64), 6)).toBe("aaaaaa…aaaaaa");
  });
});
