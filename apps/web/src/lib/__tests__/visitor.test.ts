import { describe, expect, it } from "vitest";
import { setVisitor } from "@/lib/visitor";

const env = { KOSHAI_VISITOR_KEY: "k", KOSHAI_TRUSTED_PROXY_HOPS: "2" };

describe("setVisitor", () => {
  it("counts from the right, so a made-up address in front changes nothing", () => {
    const headers = new Headers({ "x-forwarded-for": "1.2.3.4, 203.0.113.9, 10.0.0.1", "cf-ipcountry": "IN" });
    setVisitor(headers, env);
    expect(headers.get("x-kosh-visitor-ip")).toBe("203.0.113.9");
    expect(headers.get("x-kosh-visitor-country")).toBe("IN");
    expect(headers.get("x-kosh-visitor-key")).toBe("k");
  });

  it("drops what the browser claims, also when nothing is configured", () => {
    const headers = new Headers({ "x-kosh-visitor-ip": "1.2.3.4", "x-kosh-visitor-key": "guess", "x-forwarded-for": "203.0.113.9" });
    setVisitor(headers, {});
    expect(headers.has("x-kosh-visitor-ip")).toBe(false);
    expect(headers.has("x-kosh-visitor-key")).toBe(false);
  });
});
