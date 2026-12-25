import { NextResponse, type NextRequest } from "next/server";

/**
 * Per-request Content-Security-Policy with a nonce.
 *
 * - No inline or third-party script can run: scripts need this request's nonce
 *   ('strict-dynamic' lets Next's own chunks load from the nonce'd bootstrap).
 * - `connect-src 'self'`: the browser can only talk to this origin (the API is proxied),
 *   so injected markup has nowhere to exfiltrate to. Only /talk may also reach Sarvam.
 * - Invoices, emails and OCR text are rendered as text by React; nothing here permits
 *   framing, plugins, or form posts to other origins.
 */
export function proxy(request: NextRequest) {
  const nonce = btoa(String.fromCharCode(...crypto.getRandomValues(new Uint8Array(16))));
  const dev = process.env.NODE_ENV !== "production";
  const ws = process.env.NEXT_PUBLIC_WS_ORIGIN ?? "";
  // The payment page is the only one that talks to Sarvam directly: the customer's live call with Mira.
  const call = request.nextUrl.pathname === "/talk" ? " wss://*.sarvam.ai" : "";
  const csp = [
    "default-src 'self'",
    `script-src 'self' 'nonce-${nonce}' 'strict-dynamic'${dev ? " 'unsafe-eval'" : ""}`,
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data: blob:",
    "media-src 'self' blob:",
    "font-src 'self'",
    `connect-src 'self'${ws ? ` ${ws}` : ""}${call}${dev ? " ws: wss:" : ""}`,
    "worker-src 'self' blob:",
    "manifest-src 'self'",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'none'",
    ...(dev ? [] : ["upgrade-insecure-requests"]),
  ].join("; ");

  const headers = new Headers(request.headers);
  headers.set("x-nonce", nonce);
  headers.set("content-security-policy", csp);
  const response = NextResponse.next({ request: { headers } });
  response.headers.set("Content-Security-Policy", csp);
  if (!dev) response.headers.set("Strict-Transport-Security", "max-age=63072000; includeSubDomains; preload");
  return response;
}

export const config = {
  // Pages only: static assets, the API proxy and the service worker carry their own headers.
  matcher: [{ source: "/((?!api/|_next/static|_next/image|favicon.ico|icon.svg|sw.js|manifest.webmanifest|.*\\.(?:png|svg|ico|woff2?)$).*)" }],
};
