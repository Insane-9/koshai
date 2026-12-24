import type { NextConfig } from "next";

/**
 * The browser only ever talks to this origin. `/api/*` is proxied at runtime by
 * `src/app/api/[...path]/route.ts`, so session cookies are first-party (SameSite, __Host- prefix)
 * and the CSP can stay `connect-src 'self'` regardless of where the API is hosted.
 */
const config: NextConfig = {
  reactStrictMode: true,
  // `NEXT_OUTPUT=standalone` (set in the Docker build) emits a self-contained server bundle.
  output: process.env.NEXT_OUTPUT === "standalone" ? "standalone" : undefined,
  // Lets a production build run next to a live dev server (CI checks, local verification).
  distDir: process.env.NEXT_DIST_DIR ?? ".next",
  // The development badge sat on top of the Settings link.
  devIndicators: false,
  poweredByHeader: false,
  agentRules: false,
  experimental: { agentUpgrade: false },
  // Member notifications link to /settings/team; people and roles live under Organisation.
  async redirects() {
    return [{ source: "/settings/team", destination: "/org?tab=people", permanent: false }];
  },
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "X-Frame-Options", value: "DENY" },
          { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
          { key: "Cross-Origin-Opener-Policy", value: "same-origin" },
          // Microphone is needed for push-to-talk; everything else stays off.
          { key: "Permissions-Policy", value: "microphone=(self), camera=(self), geolocation=(), payment=(), usb=()" },
        ],
      },
      { source: "/sw.js", headers: [{ key: "Cache-Control", value: "no-cache" }, { key: "Service-Worker-Allowed", value: "/" }] },
    ];
  },
};

export default config;
