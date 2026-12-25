/**
 * Tells the API who is visiting. On hosts where the website reaches the API over the public internet, the API's own
 * edge only sees the website. These headers are worth nothing without the key both services share.
 */
export const VISITOR_HEADERS = ["x-kosh-visitor-ip", "x-kosh-visitor-country", "x-kosh-visitor-key"] as const;

export function setVisitor(headers: Headers, env: Record<string, string | undefined> = process.env): void {
  for (const name of VISITOR_HEADERS) headers.delete(name); // whatever the browser sent is not evidence
  const key = env.KOSHAI_VISITOR_KEY;
  const hops = Number(env.KOSHAI_TRUSTED_PROXY_HOPS ?? 0);
  if (!key || !Number.isInteger(hops) || hops < 1) return;
  const chain = (headers.get("x-forwarded-for") ?? "").split(",").map((part) => part.trim()).filter(Boolean);
  const address = chain.at(-hops);
  if (!address) return;
  headers.set("x-kosh-visitor-ip", address);
  headers.set("x-kosh-visitor-country", headers.get("cf-ipcountry") ?? "");
  headers.set("x-kosh-visitor-key", key);
}
