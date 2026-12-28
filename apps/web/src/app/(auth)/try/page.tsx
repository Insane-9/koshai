"use client";

import { ArrowRight } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";
import { AuthHeading } from "@/components/auth/auth-shell";
import { Problem } from "@/components/report/problem";
import { Button } from "@/components/ui/button";
import { api, errorMessage, setCsrfToken } from "@/lib/api";
import { useSession, type SessionData } from "@/lib/session";
import { arrived } from "@/lib/welcome";

const INSIDE = ["Tell Mira about an expense, check the entry, and see it in the ledger", "See the day money runs short, and who to ask for it", "Rearrange the dashboard by asking"];
const CHOICE = "flex h-11 items-center justify-center rounded-[10px] border border-line-strong bg-surface text-[14px] font-medium text-ink hover:border-ink";

function Try() {
  const { session, refresh } = useSession();
  const router = useRouter();
  const over = useSearchParams().get("over") === "1";
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const open = async () => {
    setBusy(true);
    setError(null);
    try {
      if (!session) {
        setCsrfToken((await api.post<SessionData>("/demo", undefined, { quiet401: true })).csrf_token);
        await refresh();
      }
      arrived();
      router.replace("/home");
    } catch (err) {
      setError(errorMessage(err));
      setBusy(false);
    }
  };

  return (
    <>
      <AuthHeading title={over ? "Your demo has ended" : "Try KoshAI now"} subtitle={over ? "It closes after a while without use. Open a fresh one, or keep your own books with a free account." : "Look around a sample coffee business. It is yours alone, and nothing in it is real."} />
      <ul className="mb-6 space-y-2 text-[14px] leading-snug text-ink-2">
        {INSIDE.map((what) => <li key={what} className="flex gap-2.5"><span aria-hidden="true" className="mt-[7px] h-1.5 w-1.5 shrink-0 rounded-full bg-accent" />{what}</li>)}
      </ul>
      <Button variant="primary" size="lg" className="w-full" loading={busy} onClick={() => void open()}>
        {session && !session.is_demo ? "Go to my books" : session ? "Go back to the demo" : "Continue without an account"} <ArrowRight className="h-4 w-4" />
      </Button>
      {busy && <p role="status" className="mt-2.5 text-center text-[13px] text-ink-3">Opening the sample business. This can take up to a minute when many people are trying it.</p>}
      {error && <Problem className="mt-3 text-[13px] text-neg">{error}</Problem>}
      <p className="my-6 flex items-center gap-3 text-[13px] text-ink-3 before:h-px before:flex-1 before:bg-line after:h-px after:flex-1 after:bg-line">or keep your own books</p>
      <div className="grid gap-3 sm:grid-cols-2">
        <Link href="/signup" className={CHOICE}>Create an account</Link>
        <Link href="/login" className={CHOICE}>Sign in</Link>
      </div>
      <p className="mt-5 text-[13px] leading-relaxed text-ink-3">An account is free, needs only your email, and starts with some AI credits.</p>
    </>
  );
}

export default function TryPage() {
  return <Suspense><Try /></Suspense>;
}
