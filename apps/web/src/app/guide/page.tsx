import type { Metadata } from "next";
import Link from "next/link";
import { Wordmark } from "@/components/brand";
import { GuideBody } from "@/components/guide/guide-body";
import { ThemeMenu } from "@/components/theme-menu";

export const metadata: Metadata = { title: "How to use KoshAI", description: "Short steps for everything in KoshAI: talking to Mira, the cash plan, getting paid, bills, salaries, tax and your books." };

/** Open to everyone, so a person can see how it works before making an account. */
export default function GuidePage() {
  return (
    <div className="min-h-dvh bg-bg">
      <header className="mx-auto flex max-w-[1120px] items-center justify-between gap-3 px-5 py-5 sm:px-8 print:hidden">
        <Link href="/" aria-label="KoshAI, front page"><Wordmark /></Link>
        <nav aria-label="Main" className="flex items-center gap-1">
          <ThemeMenu />
          <Link href="/home" className="inline-flex h-10 items-center whitespace-nowrap rounded-[10px] bg-ink px-4 text-sm font-medium text-ink-inverse hover:bg-ink-2">Open KoshAI</Link>
        </nav>
      </header>
      <main id="main" className="mx-auto max-w-[1120px] px-5 pb-20 pt-8 sm:px-8 sm:pt-12">
        <h1 className="display text-[44px] leading-tight text-ink sm:text-[60px]">How to use KoshAI</h1>
        <p className="mt-3 max-w-[56ch] text-[17px] leading-relaxed text-ink-2">Short steps for one job at a time. Or skip the reading: say “Hey Mira” in the app and ask.</p>
        <GuideBody />
      </main>
    </div>
  );
}
