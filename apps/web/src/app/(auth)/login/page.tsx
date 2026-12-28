"use client";

import { Problem } from "@/components/report/problem";
import { ArrowLeft, ArrowRight, LockKeyhole } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useState, type FormEvent } from "react";
import { AuthHeading, safeNext } from "@/components/auth/auth-shell";
import { EmailCode } from "@/components/auth/email-code";
import { RecoveryCodes, TotpSetup } from "@/components/auth/totp-setup";
import { Button } from "@/components/ui/button";
import { Callout } from "@/components/ui/card";
import { Field, Input } from "@/components/ui/input";
import { OtpInput } from "@/components/ui/otp";
import { api, errorMessage, setCsrfToken } from "@/lib/api";
import { pendingInvite } from "@/lib/pending-invite";
import { useSession, type SessionData } from "@/lib/session";

type Next = "mfa_verify" | "mfa_enroll" | "email_verify" | "signed_in";
type Step = "password" | "email" | "code" | "enroll" | "recovery_codes";

function LoginFlow() {
  const router = useRouter();
  const params = useSearchParams();
  const { refresh } = useSession();
  const [step, setStep] = useState<Step>("password");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [useRecovery, setUseRecovery] = useState(false);
  const [recoveryCode, setRecoveryCode] = useState("");
  const [recoveryCodes, setRecoveryCodes] = useState<string[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const finish = async (session?: SessionData) => {
    if (session) setCsrfToken(session.csrf_token);
    const current = await refresh();
    // Someone who opened an invitation first goes back to it, workspace or not.
    if (pendingInvite()) router.replace("/invite/accept");
    else router.replace(current?.workspace ? safeNext(params.get("next")) : "/onboarding");
  };

  const go = async (next: Next) => {
    if (next === "signed_in") await finish();
    else setStep(next === "email_verify" ? "email" : next === "mfa_enroll" ? "enroll" : "code");
  };

  const submitPassword = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const result = await api.post<{ next: Next }>("/auth/login", { email, password }, { quiet401: true });
      await go(result.next);
      setPassword("");
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const submitCode = async (value: string) => {
    if (busy || value.trim().length < 6) return;
    setBusy(true);
    setError(null);
    try {
      await finish(await api.post<SessionData>("/auth/mfa/verify", { code: value.trim() }, { quiet401: true }));
    } catch (err) {
      const message = errorMessage(err);
      setError(message);
      setCode("");
      setBusy(false);
      // An expired challenge means the password step must be repeated.
      if (/expired/i.test(message)) setStep("password");
    }
  };

  if (step === "email") {
    return (
      <>
        <AuthHeading title="Verify your email" subtitle="Your email is recorded but not verified. Please verify it to sign in." />
        <EmailCode email={email.trim()} onResend={() => api.post("/auth/email/resend", undefined, { quiet401: true })}
          onVerify={async (value) => go((await api.post<{ next: Next }>("/auth/email/verify", { code: value }, { quiet401: true })).next)} />
        <button type="button" className="mt-5 w-full text-center text-[13px] text-ink-3 hover:text-ink" onClick={() => { setStep("password"); setError(null); }}>Use a different account</button>
      </>
    );
  }
  if (step === "enroll") {
    return (
      <>
        <AuthHeading title="Set up two-factor sign-in" subtitle="KoshAI holds your books. A code from an authenticator app keeps them safe even if someone learns your password." />
        <TotpSetup onEnrolled={({ recovery_codes, session }) => { setCsrfToken(session.csrf_token); setRecoveryCodes(recovery_codes); setStep("recovery_codes"); }}
          onLater={async () => finish(await api.post<SessionData>("/auth/mfa/later", undefined, { quiet401: true }))} />
      </>
    );
  }
  if (step === "recovery_codes") {
    return (
      <>
        <AuthHeading title="One last thing" subtitle="Two-factor sign-in is on." />
        <RecoveryCodes codes={recoveryCodes} onDone={() => finish()} />
      </>
    );
  }
  if (step === "code") {
    return (
      <>
        <button type="button" onClick={() => { setStep("password"); setError(null); setCode(""); }} className="mb-6 inline-flex items-center gap-1.5 text-[13px] text-ink-3 hover:text-ink">
          <ArrowLeft className="h-3.5 w-3.5" /> Use a different account
        </button>
        <AuthHeading
          title={useRecovery ? "Enter a recovery code" : "Enter your code"}
          subtitle={useRecovery ? "Use one of the codes you saved when you set up two-factor sign-in. Each works once." : <>Open your authenticator app and enter the 6-digit code for <span className="font-medium text-ink">{email}</span>.</>}
        />
        {useRecovery ? (
          <form onSubmit={(e) => { e.preventDefault(); void submitCode(recoveryCode); }} className="space-y-4">
            <Field label="Recovery code" error={error}>
              {(props) => <Input {...props} value={recoveryCode} onChange={(e) => setRecoveryCode(e.target.value)} placeholder="ABCD-EFGH-JKLM" autoFocus autoComplete="off" spellCheck={false} className="num h-11 text-center text-base uppercase tracking-widest" />}
            </Field>
            <Button type="submit" variant="primary" size="lg" className="w-full" loading={busy}>Sign in</Button>
          </form>
        ) : (
          <div className="space-y-5">
            <OtpInput value={code} onChange={(v) => { setCode(v); setError(null); }} onComplete={submitCode} invalid={Boolean(error)} disabled={busy} />
            {error && <Problem className="text-center text-[13px] text-neg">{error}</Problem>}
            <Button variant="primary" size="lg" className="w-full" loading={busy} disabled={code.length !== 6} onClick={() => submitCode(code)}>Verify and sign in</Button>
          </div>
        )}
        <button type="button" className="mt-5 w-full text-center text-[13px] text-ink-3 hover:text-ink" onClick={() => { setUseRecovery((v) => !v); setError(null); }}>
          {useRecovery ? "Use my authenticator app instead" : "Lost your phone? Use a recovery code"}
        </button>
      </>
    );
  }

  return (
    <>
      <AuthHeading title="Welcome back" subtitle="Sign in to your workspace." />
      {params.get("reason") === "expired" && <Callout tone="info" className="mb-5">You were signed out after a period of inactivity.</Callout>}
      <form onSubmit={submitPassword} className="space-y-4" noValidate>
        <Field label="Email">
          {(props) => <Input {...props} type="email" value={email} onChange={(e) => setEmail(e.target.value)} autoComplete="username" autoFocus required className="h-11" placeholder="The email you signed up with" />}
        </Field>
        <Field label={<span className="flex w-full items-center justify-between">Password</span>} error={error}>
          {(props) => <Input {...props} type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="current-password" required className="h-11" />}
        </Field>
        <Button type="submit" variant="primary" size="lg" className="w-full" loading={busy} disabled={!email || !password}>
          Continue <ArrowRight className="h-4 w-4" />
        </Button>
      </form>
      <div className="mt-5 flex items-center justify-between text-[13px]">
        <Link href="/forgot-password" className="text-ink-3 hover:text-ink">Forgot password?</Link>
        <Link href="/signup" className="font-medium text-accent hover:underline">Create an account</Link>
      </div>
      <p className="mt-4 text-[13px] text-ink-3">Just looking? <Link href="/try" className="font-medium text-accent hover:underline">Try it without an account</Link></p>
      <p className="mt-8 flex items-center gap-2 text-xs text-ink-3"><LockKeyhole className="h-3.5 w-3.5" /> Next: the code from your authenticator app, if you have set it up.</p>
    </>
  );
}

export default function LoginPage() {
  return <Suspense><LoginFlow /></Suspense>;
}
