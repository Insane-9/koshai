"use client";

import { Sparkles } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import { useSession } from "@/lib/session";

/** At the top of every page of a sample business. */
export function DemoBanner() {
  const { session, signOut } = useSession();
  const [leaving, setLeaving] = useState(false);
  if (!session?.is_demo) return null;
  const leave = () => {
    setLeaving(true);
    signOut().catch((err: unknown) => { setLeaving(false); toast.error("You are still in the demo", { description: errorMessage(err) }); });
  };
  return (
    <div role="status" className="flex flex-wrap items-center gap-x-4 gap-y-1 border-b border-accent-line bg-accent-soft px-4 py-2 text-[13px] text-ink-2">
      <span className="flex min-w-0 items-center gap-2"><Sparkles className="h-4 w-4 shrink-0 text-accent" aria-hidden="true" /><span><strong className="font-medium text-ink">Sample business.</strong> <span className="max-sm:hidden">The names and amounts are invented. </span>Change anything, only you see it.</span></span>
      <span className="ml-auto flex shrink-0 items-center gap-4">
        <button type="button" disabled={leaving} onClick={leave} className="font-medium text-ink-2 hover:text-ink disabled:opacity-60">{leaving ? "Leaving…" : "Leave"}</button>
        <Link href="/signup" className="font-medium text-accent hover:underline">Create a free account</Link>
      </span>
    </div>
  );
}
