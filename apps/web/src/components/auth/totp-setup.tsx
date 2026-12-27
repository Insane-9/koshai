"use client";

import { Problem } from "@/components/report/problem";
import { Check, Copy, Download, ExternalLink, KeyRound, Smartphone } from "lucide-react";
import QRCode from "qrcode";
import { useEffect, useState } from "react";
import { toast } from "sonner";
import { api, errorMessage } from "@/lib/api";
import type { SessionData } from "@/lib/session";
import { Button } from "@/components/ui/button";
import { Callout, Skeleton } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/input";
import { OtpInput } from "@/components/ui/otp";

// Google's own listings. Any other authenticator app works too.
const GOOGLE_PLAY = "https://play.google.com/store/apps/details?id=com.google.android.apps.authenticator2";
const APP_STORE = "https://apps.apple.com/app/google-authenticator/id388497605";

interface Setup { secret: string; otpauth_uri: string; issuer: string; account: string }

/**
 * First-time authenticator enrolment. The QR code is drawn in the browser — the secret is
 * never sent to an image service — and the account only becomes usable after a valid code.
 */
export function TotpSetup({ onEnrolled, onLater, signedIn = false }: {
  onEnrolled: (result: { recovery_codes: string[]; session: SessionData }) => void;
  /** Leave it for now. Offered on a computer, and on a phone only when the app did not open. */
  onLater?: () => void | Promise<void>;
  /** From inside the app, after "I'll do it later". */
  signedIn?: boolean;
}) {
  const base = signedIn ? "/auth/second-lock" : "/auth/mfa/totp";
  const [setup, setSetup] = useState<Setup | null>(null);
  const [qr, setQr] = useState<string | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [code, setCode] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [cannotScan, setCannotScan] = useState(false);
  const [notOpened, setNotOpened] = useState(false);
  const [leaving, setLeaving] = useState(false);

  useEffect(() => {
    let cancelled = false;
    api.post<Setup>(`${base}/begin`, undefined, { quiet401: true })
      .then(async (data) => {
        if (cancelled) return;
        setSetup(data);
        setQr(await QRCode.toDataURL(data.otpauth_uri, { margin: 1, width: 220, errorCorrectionLevel: "M", color: { dark: "#16130e", light: "#ffffff" } }));
      })
      .catch((err) => !cancelled && setLoadError(errorMessage(err)));
    return () => { cancelled = true; };
  }, [base]);

  const confirm = async (value: string) => {
    if (value.length !== 6 || busy) return;
    setBusy(true);
    setError(null);
    try {
      onEnrolled(await api.post(`${base}/confirm`, { code: value }, { quiet401: true }));
    } catch (err) {
      setError(errorMessage(err));
      setCode("");
      setBusy(false);
    }
  };

  const later = async () => {
    setLeaving(true);
    setError(null);
    try {
      await onLater?.();
    } catch (err) {
      setError(errorMessage(err));
    }
    setLeaving(false);
  };
  const laterChoice = onLater && (
    <div className="mt-3 rounded-[12px] border border-line bg-surface-2/60 p-3">
      <Button className="w-full" loading={leaving} onClick={() => void later()}>I’ll do it later</Button>
      <p className="mt-2 text-xs leading-relaxed text-ink-3">We will remind you every 2 days when you sign in. Until then only your password protects the account, and actions such as paying salaries ask you to set this up first.</p>
    </div>
  );

  if (loadError) {
    return <Callout tone="neg" title="Could not start authenticator setup">{loadError} <a className="underline" href="/login">Sign in again</a>.</Callout>;
  }

  return (
    <div className="space-y-6">
      <ol className="space-y-5 text-sm">
        <li className="flex gap-3">
          <StepDot n={1} />
          <div>
            <div className="font-medium text-ink">Get an authenticator app</div>
            <p className="mt-0.5 text-[13px] text-ink-3">It is free, and shows a new 6-digit code every 30 seconds. Already have Google Authenticator, Microsoft Authenticator, Authy or 1Password? Use that one.</p>
            <p className="mt-1.5 flex flex-wrap gap-x-4 gap-y-1 text-[13px]">
              <a href={GOOGLE_PLAY} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 py-1 font-medium text-accent hover:underline">Google Play (Android) <ExternalLink className="h-3 w-3" /></a>
              <a href={APP_STORE} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 py-1 font-medium text-accent hover:underline">App Store (iPhone) <ExternalLink className="h-3 w-3" /></a>
            </p>
          </div>
        </li>
        <li className="flex gap-3">
          <StepDot n={2} />
          <div className="min-w-0 flex-1">
            {/* A phone cannot scan its own screen, so there the app is opened directly with KoshAI filled in. */}
            <div className="pointer-fine:hidden">
              <div className="font-medium text-ink">Add KoshAI to the app</div>
              {setup ? (
                <a href={setup.otpauth_uri} className="mt-3 flex h-11 w-full items-center justify-center gap-2 rounded-[10px] bg-accent px-4 text-sm font-medium text-accent-ink">
                  <Smartphone className="h-4 w-4" /> Open my authenticator app
                </a>
              ) : <Skeleton className="mt-3 h-11 w-full" />}
              <p className="mt-2 text-[13px] text-ink-3">It opens with KoshAI filled in. Save it, then come back here with the code it shows.</p>
              {!notOpened ? (
                <Button className="mt-3 w-full" onClick={() => setNotOpened(true)}>It didn’t open</Button>
              ) : (
                <div className="mt-3">
                  <p className="text-[13px] text-ink-3">Copy this key. In the app, tap +, then “Enter a setup key”, and paste it.</p>
                  {setup && <SetupKey setup={setup} />}
                  <details className="mt-2 text-[13px]">
                    <summary className="cursor-pointer py-1 font-medium text-accent">My authenticator is on another phone</summary>
                    <p className="mt-1 text-ink-3">Scan this with that phone.</p>
                    {qr && <img src={qr} width={168} height={168} className="mt-2 rounded-[14px] border border-line bg-white p-2" alt="QR code to add KoshAI to your authenticator app" />}
                  </details>
                  {laterChoice}
                </div>
              )}
            </div>
            <div className="pointer-coarse:hidden">
              <div className="font-medium text-ink">Scan this code with the app</div>
              <div className="mt-3 w-fit rounded-[14px] border border-line bg-white p-2 shadow-sm">
                {qr ? <img src={qr} width={148} height={148} alt="QR code to add KoshAI to your authenticator app" /> : <Skeleton className="h-[148px] w-[148px]" />}
              </div>
              {!cannotScan ? (
                <Button className="mt-3" onClick={() => setCannotScan(true)}>I can’t scan right now, show other ways</Button>
              ) : (
                <div className="mt-3">
                  <p className="text-[13px] text-ink-3">Type this key into the app instead: tap +, then “Enter a setup key”.</p>
                  {setup && <SetupKey setup={setup} />}
                  {laterChoice}
                </div>
              )}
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
        Turn on the authenticator
      </Button>
    </div>
  );
}

function SetupKey({ setup }: { setup: Setup }) {
  return (
    <div className="mt-2">
      <code className="code block break-all rounded-[8px] border border-line bg-surface-2 px-2.5 py-2 text-[12px] text-ink">{setup.secret.replace(/(.{4})/g, "$1 ").trim()}</code>
      <button type="button" className="mt-1.5 inline-flex items-center gap-1 py-1 text-[13px] font-medium text-ink-2 hover:text-ink"
        onClick={() => navigator.clipboard.writeText(setup.secret).then(() => toast.success("Setup key copied"), () => toast.error("Could not copy. Press and hold the key to copy it."))}>
        <Copy className="h-3.5 w-3.5" /> Copy key
      </button>
      <p className="mt-1 text-xs text-ink-3">Account: {setup.account} · Time-based · 6 digits</p>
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
