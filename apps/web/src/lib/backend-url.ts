/**
 * Resolve the upstream FastAPI base URL at request time (never baked at build time).
 * Accepts full URLs (http://api:8000, https://api.example.in) as well as bare
 * `host:port` values emitted by PaaS internal service discovery (e.g. Render `hostport`).
 */
export function getBackendUrl(): string {
  const raw = (process.env.KOSHAI_API_URL ?? "http://127.0.0.1:8000").trim().replace(/\/+$/, "");
  if (/^https?:\/\//i.test(raw)) return raw;
  return `http://${raw}`;
}
