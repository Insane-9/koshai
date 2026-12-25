import { Compass } from "lucide-react";
import { Wordmark } from "@/components/brand";
import { ThemeMenu } from "@/components/theme-menu";

export const metadata = { title: "Page not found" };

export default function NotFound() {
  return (
    <main id="main" className="ledger-rule flex min-h-dvh flex-col items-center justify-center bg-bg px-6 text-center">
      <ThemeMenu className="fixed right-4 top-4" />
      <Wordmark className="mb-10" />
      <div className="mb-5 flex h-14 w-14 items-center justify-center rounded-full border border-line bg-surface text-ink-3 shadow-sm">
        <Compass className="h-6 w-6" aria-hidden="true" />
      </div>
      <h1 className="display text-[38px] leading-tight text-ink">This page isn&apos;t in the books</h1>
      <p className="mt-3 max-w-sm text-[15px] leading-relaxed text-ink-3">The link may be old or mistyped. Nothing has been changed or lost.</p>
      {/* A full page load, so a stale link also gets a fresh session check. */}
      <a href="/home" className="mt-7 inline-flex h-11 items-center rounded-[10px] bg-ink px-5 text-[15px] font-medium text-ink-inverse">Go to Home</a>
    </main>
  );
}
