"use client";

import { Button } from "@/components/ui/button";
import { ReportLink } from "@/components/report/problem";

/** A page that broke while drawing. The rest of the app, and the books, are fine. */
export default function PageError({ error, reset }: { error: Error & { digest?: string }; reset: () => void }) {
  return (
    <main id="main" className="flex min-h-[70dvh] flex-col items-center justify-center px-6 text-center">
      <h1 className="display text-[34px] leading-tight text-ink">This page could not be shown</h1>
      <p className="mt-3 max-w-sm text-[15px] leading-relaxed text-ink-3">Your books are safe. Try again, or report it so we can fix it.</p>
      <Button variant="primary" className="mt-6" onClick={reset}>Try again</Button>
      <ReportLink className="mt-4" report={{ source: "error", shown: `This page could not be shown. ${error.name}: ${error.message}`, code: error.digest ?? "page_broke" }} />
    </main>
  );
}
