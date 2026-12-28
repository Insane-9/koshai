"use client";

import { Sparkles } from "lucide-react";
import Link from "next/link";
import { useKosh } from "@/components/kosh/kosh-context";
import { useSession } from "@/lib/session";

/** At the top of every page of a sample business. */
export function DemoBanner() {
  const { session, signOut } = useSession();
  if (!session?.is_demo) return null;
  return (
    <div role="status" className="flex flex-wrap items-center gap-x-4 gap-y-1 border-b border-accent-line bg-accent-soft px-4 py-2 text-[13px] text-ink-2">
      <span className="flex min-w-0 items-center gap-2"><Sparkles className="h-4 w-4 shrink-0 text-accent" aria-hidden="true" /><span><strong className="font-medium text-ink">Sample business.</strong> <span className="max-sm:hidden">The names and amounts are invented. </span>Change anything, only you see it.</span></span>
      <span className="ml-auto flex shrink-0 items-center gap-4">
        <button type="button" onClick={() => void signOut()} className="font-medium text-ink-2 hover:text-ink">Leave</button>
        <Link href="/signup" className="font-medium text-accent hover:underline">Create a free account</Link>
      </span>
    </div>
  );
}

const TRIES = ["Paid 2,500 to Ramesh for petrol, cash", "Who is late to pay me?", "Will I have enough money for salaries?", "Bijli ka bill 3,200 diya, bank se"];

/** Things to say to Mira, for someone who has just arrived. */
export function DemoTries() {
  const { session } = useSession();
  const kosh = useKosh();
  if (!session?.is_demo) return null;
  return (
    <section aria-labelledby="demo-tries" className="mb-6 rounded-[16px] border border-accent-line bg-surface p-5 shadow-sm">
      <h2 id="demo-tries" className="text-[15px] font-semibold text-ink">Start here: tell Mira something</h2>
      <p className="mt-1 text-[13.5px] text-ink-2">She writes the entry, you check or change it, and after your yes it is in the ledger.</p>
      <div className="mt-3.5 flex flex-wrap gap-2">
        {TRIES.map((said) => (
          <button key={said} type="button" disabled={kosh.phase !== "idle"} onClick={() => { kosh.open(); kosh.send(said); }}
            className="min-h-10 rounded-full border border-line-strong bg-surface px-4 py-2 text-left text-[13.5px] text-ink hover:border-ink disabled:opacity-60">{said}</button>
        ))}
      </div>
      <p className="mt-3.5 flex flex-wrap gap-x-5 gap-y-1.5 text-[13px] font-medium text-accent">
        <Link href="/ledger" className="hover:underline">See the ledger</Link><Link href="/cash-plan" className="hover:underline">When the money runs short</Link><Link href="/receivables" className="hover:underline">Who is late</Link>
      </p>
    </section>
  );
}
