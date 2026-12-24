import { describe, expect, it } from "vitest";
import { joinText } from "@/lib/microphone";
import { actionLabel, nextCheck, type Reminder } from "@/lib/reminders";

const now = Date.parse("2026-12-24T10:00:00+05:30");
const at = (seconds: number, status: Reminder["status"] = "pending") => ({ status, due_at: new Date(now + seconds * 1000).toISOString() });

describe("nextCheck", () => {
  it("looks right after the next reminder, once a minute at most, and never hammers the server", () => {
    expect(nextCheck([], now)).toBe(60_000);
    expect(nextCheck([at(20), at(3600)], now)).toBe(22_500);
    expect(nextCheck([at(3600)], now)).toBe(60_000);
    expect(nextCheck([at(-30)], now)).toBe(3_000);
    expect(nextCheck([at(-30, "due")], now)).toBe(60_000);
  });
});

describe("actionLabel", () => {
  const r = (kind: Reminder["kind"], field: Reminder["field"]) => actionLabel({ kind, field } as Reminder);
  it("names what the button does", () => {
    expect(r("entry", null)).toBe("Finish the entry");
    expect(r("detail", "invoice")).toBe("Upload the invoice");
    expect(r("detail", "serial")).toBe("Answer now");
    expect(r("general", null)).toBeNull();
  });
});

describe("joinText", () => {
  it("adds spoken words after typed ones and respects the limit", () => {
    expect(joinText("", " hello ", 100)).toBe("hello");
    expect(joinText("please ", "make it compact", 100)).toBe("please make it compact");
    expect(joinText("keep", "  ", 100)).toBe("keep");
    expect(joinText("abc", "defgh", 6)).toBe("abc de");
  });
});
