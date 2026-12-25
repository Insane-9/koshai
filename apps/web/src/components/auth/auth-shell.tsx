import { Fingerprint, Landmark, ShieldCheck } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";
import { Mark, Wordmark } from "@/components/brand";
import { ThemeMenu } from "@/components/theme-menu";

const POINTS = [
  { icon: Fingerprint, title: "Two factors, every sign-in", body: "Your password plus a code from your authenticator app. No remembered devices, no exceptions." },
  { icon: ShieldCheck, title: "A ledger that cannot be quietly edited", body: "Every entry is sealed into a SHA-256 chain. Corrections are reversals you can see." },
  { icon: Landmark, title: "Your books stay in India", body: "Speech, documents and reasoning run on India-hosted models with no training on your data." },
];

/** Two-pane frame for sign-in, sign-up and recovery. The left pane is brand; the right is the task. */
export function AuthShell({ children, footer }: { children: ReactNode; footer?: ReactNode }) {
  return (
    <div className="grid min-h-dvh lg:grid-cols-[minmax(0,1.05fr)_minmax(0,1fr)]">
      <aside className="grain relative hidden overflow-hidden bg-[#14110c] text-[#f4f0e7] lg:flex lg:flex-col lg:justify-between lg:p-12">
        <div className="pointer-events-none absolute inset-0 opacity-[0.16]" style={{ backgroundImage: "repeating-linear-gradient(to bottom, transparent 0 31px, #f4f0e7 31px 32px)" }} />
        <div className="pointer-events-none absolute -right-40 -top-40 h-[520px] w-[520px] rounded-full opacity-40 blur-3xl" style={{ background: "radial-gradient(closest-side, #ff8a3d, transparent)" }} />
        <Link href="/" aria-label="KoshAI, about page" className="relative flex w-fit items-center gap-2.5">
          <svg width="30" height="30" viewBox="0 0 32 32" aria-hidden="true">
            <rect width="32" height="32" rx="9" fill="#f4f0e7" />
            <path d="M10 8v16M10 16.5 20.5 8M13.6 13.4 21.5 24" fill="none" stroke="#14110c" strokeWidth="2.6" strokeLinecap="round" strokeLinejoin="round" />
            <circle cx="23.5" cy="16" r="2.2" fill="#ff8a3d" />
          </svg>
          <span className="text-[17px] font-semibold tracking-tight">Kosh<span className="text-[#ff8a3d]">AI</span></span>
        </Link>

        <div className="relative max-w-xl">
          <p className="mb-5 text-[12px] font-semibold uppercase tracking-[0.18em] text-[#ff8a3d]">कोष · the treasury</p>
          <h1 className="display text-[56px] leading-[1.02] xl:text-[68px]">
            Say it once.<br />
            <em className="text-[#ffb27d]">The books</em> keep themselves.
          </h1>
          <p className="mt-6 max-w-md text-[15px] leading-relaxed text-[#c5bfb1]">
            “Paid AWS dedh lakh from the HDFC card.” KoshAI hears it, drafts the entry, and waits for your nod — then seals it into a ledger your auditor can verify.
          </p>
        </div>

        <ul className="relative grid gap-5 xl:grid-cols-3">
          {POINTS.map(({ icon: Icon, title, body }) => (
            <li key={title} className="border-t border-white/15 pt-4">
              <Icon className="mb-2.5 h-4.5 w-4.5 text-[#ff8a3d]" aria-hidden="true" />
              <div className="text-[13.5px] font-semibold">{title}</div>
              <p className="mt-1 text-[12.5px] leading-relaxed text-[#9c9486]">{body}</p>
            </li>
          ))}
        </ul>
      </aside>

      <main id="main" className="flex min-h-dvh flex-col bg-bg">
        <div className="flex items-center justify-between gap-4 px-6 py-5 lg:justify-end">
          <Link href="/" aria-label="KoshAI, about page" className="lg:hidden"><Wordmark /></Link>
          <nav aria-label="About KoshAI" className="flex items-center gap-5 whitespace-nowrap text-[13.5px] font-medium text-ink-2">
            <Link href="/" className="hover:text-ink">About KoshAI</Link>
            <Link href="/#team" className="hover:text-ink max-sm:hidden">Meet the team</Link>
            <ThemeMenu className="-mx-1.5" />
          </nav>
        </div>
        <div className="flex flex-1 items-center justify-center px-6 py-10">
          <div className="w-full max-w-[400px] animate-rise">{children}</div>
        </div>
        <footer className="flex flex-wrap items-center justify-between gap-3 px-6 py-5 text-xs text-ink-3">
          <span className="flex items-center gap-2"><Mark size={16} /> Decision support, not a substitute for your Chartered Accountant.</span>
          {footer}
        </footer>
      </main>
    </div>
  );
}

export function AuthHeading({ title, subtitle }: { title: ReactNode; subtitle?: ReactNode }) {
  return (
    <div className="mb-7">
      <h2 className="display text-[34px] leading-tight text-ink">{title}</h2>
      {subtitle && <p className="mt-2 text-sm leading-relaxed text-ink-3">{subtitle}</p>}
    </div>
  );
}

/** Where to go after authenticating. Only same-origin paths are honoured (no open redirects). */
export function safeNext(next: string | null | undefined, fallback = "/home"): string {
  if (!next || !next.startsWith("/") || next.startsWith("//") || next.startsWith("/\\")) return fallback;
  if (/^\/(login|signup|forgot-password|reset-password)/.test(next)) return fallback;
  return next;
}
