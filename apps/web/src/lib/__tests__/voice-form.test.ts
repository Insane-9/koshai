import { describe, expect, it } from "vitest";
import { boxKind, hintFor, splitLine, typed } from "@/lib/voice-form";

const box = (label: string, over: Partial<Parameters<typeof boxKind>[0]> = {}) => boxKind({ tag: "INPUT", type: "text", inputMode: "", money: false, label, ...over });

describe("reading a form", () => {
  it("knows which line a box is on", () => {
    expect(splitLine("Line 2 GST rate")).toEqual({ label: "GST rate", line: 2 });
    expect(splitLine("Debit, line 1")).toEqual({ label: "Debit", line: 1 });
    expect(splitLine("Customer")).toEqual({ label: "Customer", line: 0 });
  });
  it("tells money, dates and counts apart", () => {
    expect(box("Rate", { money: true })).toBe("money");
    expect(box("Due", { type: "date" })).toBe("date");
    expect(box("GST rate", { inputMode: "decimal" })).toBe("percent");
    expect(box("Quantity", { inputMode: "decimal" })).toBe("int");
    expect(box("INR per unit", { inputMode: "decimal" })).toBe("money");
    expect(box("Phone")).toBe("phone");
    expect(box("HSN/SAC", { inputMode: "numeric" })).toBe("text");
    expect(box("Role", { tag: "SELECT" })).toBe("choice");
    expect(box("Photo", { type: "color" })).toBeNull();
  });
  it("types rupees for paise and percent for basis points", () => {
    expect(typed({ kind: "money" }, 5000050)).toBe("50000.50");
    expect(typed({ kind: "percent" }, 1800)).toBe("18");
    expect(typed({ kind: "month" }, "2026-12-01")).toBe("2026-12");
  });
  it("hints at the boxes that must be filled first", () => {
    expect(hintFor([{ label: "Notes", required: false }, { label: "Customer", required: true }, { label: "GST rate", required: true }])).toBe("customer, GST rate, notes");
  });
});
