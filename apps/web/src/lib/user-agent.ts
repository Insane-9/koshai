/**
 * Turn a User-Agent header into something a person recognises ("Chrome on macOS").
 * Display only — never use this for a security decision; user agents are trivially forged.
 */

export type DeviceKind = "desktop" | "mobile" | "tablet" | "machine" | "unknown";

export interface Device {
  browser: string | null;
  os: string | null;
  kind: DeviceKind;
  /** "Chrome on macOS", "Safari on iPhone", "curl", "Unknown device". */
  label: string;
}

const MACHINE_CLIENTS: [RegExp, string][] = [
  [/^curl\//i, "curl"],
  [/^wget\//i, "Wget"],
  [/python-requests|python-httpx|aiohttp|python-urllib/i, "Python script"],
  [/^node|node-fetch|undici|axios/i, "Node.js script"],
  [/go-http-client/i, "Go program"],
  [/okhttp/i, "Android app (OkHttp)"],
  [/postmanruntime/i, "Postman"],
  [/insomnia/i, "Insomnia"],
  [/headlesschrome/i, "Headless Chrome"],
  [/bot|crawler|spider/i, "Automated client"],
];

// Order matters: Edge and Opera also say "Chrome", Chrome also says "Safari".
const BROWSERS: [RegExp, string][] = [
  [/Edg(?:e|A|iOS)?\//, "Edge"],
  [/OPR\/|Opera\//, "Opera"],
  [/SamsungBrowser\//, "Samsung Internet"],
  [/Firefox\/|FxiOS\//, "Firefox"],
  [/Chrome\/|CriOS\//, "Chrome"],
  [/Safari\//, "Safari"],
];

const SYSTEMS: [RegExp, string][] = [
  [/iPhone|iPod/, "iPhone"],
  [/iPad/, "iPad"],
  [/Android/, "Android"],
  [/Windows NT/, "Windows"],
  [/CrOS/, "ChromeOS"],
  [/Mac OS X|Macintosh/, "macOS"],
  [/Linux|X11/, "Linux"],
];

export function describeUserAgent(userAgent: string | null | undefined): Device {
  const ua = (userAgent ?? "").trim();
  if (!ua) return { browser: null, os: null, kind: "unknown", label: "Unknown device" };

  for (const [pattern, name] of MACHINE_CLIENTS) {
    if (pattern.test(ua)) return { browser: name, os: null, kind: "machine", label: name };
  }

  const browser = BROWSERS.find(([pattern]) => pattern.test(ua))?.[1] ?? null;
  const os = SYSTEMS.find(([pattern]) => pattern.test(ua))?.[1] ?? null;
  const kind: DeviceKind =
    os === "iPhone" || (os === "Android" && /Mobile/.test(ua)) ? "mobile"
      : os === "iPad" || os === "Android" ? "tablet"
        : browser || os ? "desktop" : "unknown";
  const label = browser && os ? `${browser} on ${os}` : browser ?? os ?? "Unknown device";
  return { browser, os, kind, label };
}
