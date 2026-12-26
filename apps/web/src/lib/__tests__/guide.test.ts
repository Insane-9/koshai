import { existsSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { findTopics, GUIDE } from "../guide";

const topics = GUIDE.flatMap((c) => c.topics);

describe("the guide", () => {
  it("has one home for every topic", () => expect(new Set(topics.map((t) => t.id)).size).toBe(topics.length));
  it.each(topics.flatMap((t) => (t.open ? [t.open.href] : [])))("links to a page that exists: %s", (href) => {
    const app = join(__dirname, "../../app");
    expect(["(app)", "(auth)", ""].some((group) => existsSync(join(app, group, href.split("?")[0] ?? href, "page.tsx")))).toBe(true);
  });
  it("finds a topic by any of its words, and says when there is none", () => {
    expect(findTopics("payslips").flatMap((c) => c.topics).map((t) => t.id)).toContain("salaries");
    expect(findTopics("GST due").length).toBeGreaterThan(0);
    expect(findTopics("  ")).toBe(GUIDE);
    expect(findTopics("cricket")).toEqual([]);
  });
});
