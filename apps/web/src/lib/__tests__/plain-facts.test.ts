import { describe, expect, it } from "vitest";
import { factRows, factTable, factText } from "@/lib/plain-facts";

const ID = "0245067a-5aa8-4c40-8de1-7b2b40d11e13";

describe("plain facts", () => {
  it("writes rupees, dates and yes or no", () => {
    expect(factText("total_minor", 17700000).text).toBe("₹1,77,000.00");
    expect(factText("posted_on", "2026-12-24").text.replace(/\s/g, " ")).toBe("24 Dec 2026");
    expect(factText("weekend", true).text).toBe("Yes");
    expect(factText("work_hours", [8, 21]).text).toBe("8:00 to 21:00");
    expect(factText("match", "narration").text).toBe("What");
  });
  it("leaves out internal ids, seals and empty values", () => {
    const rows = factRows({ party_id: null, account_id: ID, hash: "a".repeat(64), submitted_by: [ID], total_minor: 100 });
    expect(rows.map((r) => r.key)).toEqual(["total_minor"]);
  });
  it("turns a list of records into a table with readable headings", () => {
    const { columns } = factTable([{ entry_id: ID, total_minor: 5, seq: 3, lag_days: 40, narration: "Rent", entry_date: "2026-04-01", created_by_name: "Asha" }]);
    expect(columns.map((c) => c.label)).toEqual(["No.", "Dated", "What", "By", "Days late", "Amount"]);
  });
  it("never shows JSON", () => {
    const text = factText("detail", { name: "Asha", id: ID, address: { city: "Pune" } }).text;
    expect(text).toBe("Name: Asha, Address: City: Pune");
  });
});
