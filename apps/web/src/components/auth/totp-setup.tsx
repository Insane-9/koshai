"use client";

import { Problem } from "@/components/report/problem";
import { Check, Copy, Download, KeyRound, Smartphone } from "lucide-react";
import QRCode from "qrcode";
import { useEffect, useState } from "react";
import { toast } from "sonner";
import { api, errorMessage } from "@/lib/api";
import type { SessionData } from "@/lib/session";
import { Button } from "@/components/ui/button";
import { Callout, Skeleton } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/input";
import { OtpInput } from "@/components/ui/otp";

interface Setup { secret: string; otpauth_uri: string; issuer: string; account: string }

/**
 * First-time authenticator enrolment. The QR code is drawn in the browser — the secret is
 * never sent to an image service — and the account only becomes usable after a valid code.
 */
export function TotpSetup({ onEnrolled }: { onEnrolled: (result: { recovery_codes: string[]; session: SessionData }) => void }) {
  const [setup, setSetup] = useState<Setup | null>(null);
  const [qr, setQr] = useState<string | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [code, setCode] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [showKey, setShowKey] = useState(false);

  useEffect(() => {
    let cancelled = false;
    api.post<Setup>("/auth/mfa/totp/begin", undefined, { quiet401: true })
      .then(async (data) => {
        if (cancelled) return;
        setSetup(data);
        setQr(await QRCode.toDataURL(data.otpauth_uri, { margin: 1, width: 220, errorCorrectionLevel: "M", color: { dark: "#16130e", light: "#ffffff" } }));
      })
      .catch((err) => !cancelled && setLoadError(errorMessage(err)));
    return () => { cancelled = true; };
  }, []);

  const confirm = async (value: string) => {
    if (value.length !== 6 || busy) return;
    setBusy(true);
    setError(null);
    try {
      onEnrolled(await api.post("/auth/mfa/totp/confirm", { code: value }, { quiet401: true }));
    } catch (err) {
      setError(errorMessage(err));
      setCode("");
      setBusy(false);
    }
  };

  if (loadError) {
    return <Callout tone="neg" title="Could not start authenticator setup">{loadError} <a className="underline" href="/login">Sign in again</a>.</Callout>;
  }

  return (
    <div className="space-y-6">
      <ol className="space-y-5 text-sm">
        <li className="flex gap-3">
          <StepDot n={1} />
          <div>
            <div className="font-medium text-ink">Open your authenticator app</div>
            <p className="mt-0.5 text-[13px] text-ink-3">Google Authenticator, Microsoft Authenticator, Authy, 1Password — any TOTP app works.</p>
          </div>
        </li>
        <li className="flex gap-3">
          <StepDot n={2} />
          <div className="min-w-0 flex-1">
            <div className="font-medium text-ink">Scan this code</div>
            <div className="mt-3 flex flex-col items-start gap-3 sm:flex-row sm:items-center">
              <div className="rounded-[14px] border border-line bg-white p-2 shadow-sm">
                {qr ? <img src={qr} width={148} height={148} alt="QR code to add KoshAI to your authenticator app" /> : <Skeleton className="h-[148px] w-[148px]" />}
              </div>
              <div className="min-w-0 text-[13px] text-ink-3">
                <p className="flex items-center gap-1.5"><Smartphone className="h-3.5 w-3.5" /> Can&apos;t scan?</p>
                <button type="button" className="mt-1 font-medium text-accent hover:underline" onClick={() => setShowKey((v) => !v)}>
                  {showKey ? "Hide setup key" : "Enter a setup key instead"}
                </button>
                {showKey && setup && (
                  <div className="mt-2">
                    <code className="code block break-all rounded-[8px] border border-line bg-surface-2 px-2.5 py-2 text-[12px] text-ink">{setup.secret.replace(/(.{4})/g, "$1 ").trim()}</code>
                    <button type="button" className="mt-1.5 inline-flex items-center gap-1 text-xs text-ink-2 hover:text-ink"
                      onClick={() => navigator.clipboard.writeText(setup.secret).then(() => toast.success("Setup key copied"))}>
                      <Copy className="h-3 w-3" /> Copy key
                    </button>
                    <p className="mt-1 text-xs">Account: {setup.account} · Time-based · 6 digits</p>
                  </div>
                )}
              </div>
            </div>
          </div>
        </li>
        <li className="flex gap-3">
          <StepDot n={3} />
          <div className="flex-1">
            <div className="font-medium text-ink">Enter the 6-digit code it shows</div>
            <div className="mt-3">
              <OtpInput value={code} onChange={(v) => { setCode(v); setError(null); }} onComplete={confirm} invalid={Boolean(error)} disabled={busy || !setup} autoFocus={false} />
            </div>
            {error && <Problem className="mt-3 text-[13px] text-neg">{error}</Problem>}
          </div>
        </li>
      </ol>
      <Button variant="primary" size="lg" className="w-full" loading={busy} disabled={code.length !== 6} onClick={() => confirm(code)}>
        Turn on two-factor sign-in
      </Button>
    </div>
  );
}

function StepDot({ n }: { n: number }) {
  return <span className="num mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-full border border-line-strong bg-surface text-xs font-medium text-ink-2">{n}</span>;
}

/** Shown exactly once. The user must acknowledge having stored the codes before continuing. */
export function RecoveryCodes({ codes, onDone, doneLabel = "Continue" }: { codes: string[]; onDone: () => void; doneLabel?: string }) {
  const [saved, setSaved] = useState(false);
  const text = `KoshAI recovery codes\nEach code works once. Keep them somewhere safe and offline.\n\n${codes.join("\n")}\n`;
  const download = () => {
    const url = URL.createObjectURL(new Blob([text], { type: "text/plain" }));
    const a = document.createElement("a");
    a.href = url;
    a.download = "koshai-recovery-codes.txt";
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };
  return (
    <div className="space-y-5">
      <Callout tone="warn" icon={<KeyRound className="h-4 w-4" />} title="Save these recovery codes now">
        If you lose your phone, a recovery code is the only way back in. Each works once. We cannot show them again.
      </Callout>
      <ul className="grid grid-cols-2 gap-x-6 gap-y-2 rounded-[12px] border border-line bg-surface p-4 shadow-sm">
        {codes.map((c) => <li key={c} className="code text-[13.5px] tracking-wide text-ink">{c}</li>)}
      </ul>
      <div className="flex gap-2">
        <Button className="flex-1" icon={<Download className="h-4 w-4" />} onClick={download}>Download</Button>
        <Button className="flex-1" icon={<Copy className="h-4 w-4" />} onClick={() => navigator.clipboard.writeText(text).then(() => toast.success("Recovery codes copied"))}>Copy</Button>
      </div>
      <label className="flex items-start gap-2.5 text-[13px] text-ink-2">
        <Checkbox checked={saved} onChange={(e) => setSaved(e.target.checked)} className="mt-0.5" />
        I have stored these codes somewhere safe.
      </label>
      <Button variant="primary" size="lg" className="w-full" disabled={!saved} icon={<Check className="h-4 w-4" />} onClick={onDone}>{doneLabel}</Button>
    </div>
  );
}
