"use client";

import { useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, CircleAlert } from "lucide-react";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { Wordmark } from "@/components/brand";
import { ThemeMenu } from "@/components/theme-menu";
import { CopyLine } from "@/components/integrations/add-account";
import { Spinner } from "@/components/ui/button";
import { api, ApiError, errorMessage } from "@/lib/api";
import { fetchSession } from "@/lib/session";

interface Done { provider: string; kind: "mailbox" | "channel"; name: string; renewed: boolean }
type View = { step: "working" } | { step: "done"; result: Done } | { step: "approved" } | { step: "failed"; message: string; adminUrl?: string; signedOut?: boolean };

/**
 * Where Google, Microsoft and Razorpay send the browser back. The code in the address is worthless on its own:
 * the API accepts it once, from the same signed-in person who started. It is removed from the address bar at once.
 */
export default function ConnectCallback() {
  const qc = useQueryClient();
  const started = useRef(false);
  const [view, setView] = useState<View>({ step: "working" });

  useEffect(() => {
    if (started.current) return; // the code works once; React may run effects twice in development
    started.current = true;
    const q = new URLSearchParams(window.location.search);
    window.history.replaceState(null, "", window.location.pathname);
    void (async () => {
      if (q.has("admin_consent")) {
        // An administrator who approved the app. They may not have a KoshAI account at all.
        setView(q.has("error") ? { step: "failed", message: "The approval was not completed." } : { step: "approved" });
        return;
      }
      const state = q.get("state");
      if (!state || state.length < 20) { setView({ step: "failed", message: "This page is only used while connecting an account." }); return; }
      try {
        if (!(await fetchSession())) { setView({ step: "failed", signedOut: true, message: "You were signed out of KoshAI. Sign in, then connect the account again." }); return; }
        const result = await api.post<Done>("/connectors/sign-in/complete", {
          state, code: q.get("code"), error: q.get("error"), error_description: q.get("error_description")?.slice(0, 2000) ?? null,
        });
        void qc.invalidateQueries({ queryKey: ["integrations"] });
        setView({ step: "done", result });
      } catch (e) {
        const details = e instanceof ApiError ? (e.details as { admin_url?: string } | null) : null;
        setView({ step: "failed", message: errorMessage(e), adminUrl: details?.admin_url });
      }
    })();
  }, [qc]);

  return (
    <main id="main" className="ledger-rule flex min-h-dvh flex-col items-center justify-center bg-bg px-6 py-10 text-center">
      <ThemeMenu className="fixed right-4 top-4" />
      <Wordmark className="mb-9" />
      <div className="w-full max-w-md rounded-[16px] border border-line bg-surface p-7 shadow-sm" role="status">
        {view.step === "working" && <><Spinner className="mx-auto h-7 w-7 text-ink-3" /><h1 className="mt-4 text-lg font-semibold text-ink">Finishing the connection</h1></>}
        {view.step === "done" && (<>
          <CheckCircle2 className="mx-auto h-9 w-9 text-pos" aria-hidden="true" />
          <h1 className="mt-3 break-words text-lg font-semibold text-ink">{view.result.name} is {view.result.renewed ? "connected again" : "connected"}</h1>
          <p className="mt-1.5 text-sm text-ink-3">{view.result.kind === "mailbox" ? "Bills and receipts from the last 30 days are being read now." : "The last 90 days of transactions are being imported now."}</p>
        </>)}
        {view.step === "approved" && (<>
          <CheckCircle2 className="mx-auto h-9 w-9 text-pos" aria-hidden="true" />
          <h1 className="mt-3 text-lg font-semibold text-ink">KoshAI is approved for your company</h1>
          <p className="mt-1.5 text-sm text-ink-3">Tell the person who asked that they can sign in now. You can close this page.</p>
        </>)}
        {view.step === "failed" && (<>
          <CircleAlert className="mx-auto h-9 w-9 text-warn" aria-hidden="true" />
          <h1 className="mt-3 text-lg font-semibold text-ink">Not connected</h1>
          <p className="mt-1.5 text-sm text-ink-3">{view.message}</p>
          {view.adminUrl && <div className="mt-4 text-left"><CopyLine label="Approval link for their Microsoft 365 administrator" value={view.adminUrl} /></div>}
        </>)}
        {view.step !== "working" && view.step !== "approved" && (
          <Link href={view.step === "failed" && view.signedOut ? "/login?next=%2Fintegrations" : "/integrations"} className="mt-6 inline-flex h-10 items-center rounded-[9px] bg-ink px-5 text-sm font-medium text-ink-inverse">{view.step === "failed" && view.signedOut ? "Sign in" : "Back to Integrations"}</Link>
        )}
      </div>
    </main>
  );
}
