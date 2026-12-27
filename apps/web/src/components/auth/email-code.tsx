"use client";

import { MailCheck } from "lucide-react";
import { useEffect, useState } from "react";
import { Problem } from "@/components/report/problem";
import { Button } from "@/components/ui/button";
import { OtpInput } from "@/components/ui/otp";
import { errorMessage } from "@/lib/api";

const WAIT_SECONDS = 60; // the server keeps the code already on its way for this long

/** The six digits sent to someone's email. */
export function EmailCode({ email, onVerify, onResend, doneLabel = "Verify my email" }: {
  email: string; onVerify: (code: string) => Promise<void>; onResend: () => Promise<unknown>; doneLabel?: string;
}) {
  const [code, setCode] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [wait, setWait] = useState(WAIT_SECONDS);

  useEffect(() => {
    if (wait <= 0) return;
    const timer = window.setTimeout(() => setWait((s) => s - 1), 1000);
    return () => window.clearTimeout(timer);
  }, [wait]);

  const verify = async (value: string) => {
    if (value.length !== 6 || busy) return;
    setBusy(true);
    setError(null);
    setNote(null);
    try {
      await onVerify(value);
    } catch (err) {
      setError(errorMessage(err));
      setCode("");
      setBusy(false);
    }
  };

  const resend = async () => {
    setError(null);
    setNote(null);
    setWait(WAIT_SECONDS);
    try {
      await onResend();
      setNote("A new code is on its way.");
    } catch (err) {
      setError(errorMessage(err));
      setWait(0);
    }
  };

  return (
    <div className="space-y-5">
      <p className="flex items-start gap-2 text-[13px] text-ink-3">
        <MailCheck className="mt-0.5 h-4 w-4 shrink-0 text-accent" aria-hidden="true" />
        <span>We sent a 6-digit code to <span className="break-all font-medium text-ink">{email}</span>. Not there in a minute? Look in spam.</span>
      </p>
      <OtpInput label="6-digit code from the email" value={code} onChange={(v) => { setCode(v); setError(null); }} onComplete={verify} invalid={Boolean(error)} disabled={busy} />
      {error && <Problem className="text-center text-[13px] text-neg">{error}</Problem>}
      {note && <p role="status" className="text-center text-[13px] text-ink-3">{note}</p>}
      <Button variant="primary" size="lg" className="w-full" loading={busy} disabled={code.length !== 6} onClick={() => verify(code)}>{doneLabel}</Button>
      <Button variant="ghost" className="w-full" disabled={wait > 0} onClick={() => void resend()}>{wait > 0 ? `Send a new code in ${wait}s` : "Send a new code"}</Button>
    </div>
  );
}
