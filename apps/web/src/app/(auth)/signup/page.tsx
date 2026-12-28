"use client";

import { Problem } from "@/components/report/problem";
import { ArrowRight, Check } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useMemo, useState, useSyncExternalStore, type FormEvent } from "react";
import { AuthHeading } from "@/components/auth/auth-shell";
import { EmailCode } from "@/components/auth/email-code";
import { RecoveryCodes, TotpSetup } from "@/components/auth/totp-setup";
import { Button } from "@/components/ui/button";
import { Field, Input } from "@/components/ui/input";
import { api, ApiError, errorMessage, setCsrfToken } from "@/lib/api";
import { cn } from "@/lib/cn";
import { pendingInvite } from "@/lib/pending-invite";
import { useSession, type SessionData } from "@/lib/session";

type Step = "details" | "email" | "enroll" | "recovery_codes";

const noSubscribe = () => () => undefined;

/** Mirrors the server's policy so feedback is instant; the server remains the authority. */
function passwordChecks(password: string, email: string) {
  const local = email.split("@")[0]?.toLowerCase() ?? "";
  return [
    { ok: password.length >= 12, label: "At least 12 characters" },
    { ok: new Set(password.toLowerCase()).size >= 6, label: "Not a repeated pattern" },
    { ok: !(local.length >= 4 && password.toLowerCase().includes(local)), label: "Not based on your email" },
  ];
}

export default function SignupPage() {
  const router = useRouter();
  const { refresh } = useSession();
  const [step, setStep] = useState<Step>("details");
  const [fullName, setFullName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [codes, setCodes] = useState<string[]>([]);
  const joining = useSyncExternalStore(noSubscribe, () => pendingInvite() !== null, () => false);
  const checks = useMemo(() => passwordChecks(password, email), [password, email]);
  const valid = fullName.trim().length > 0 && /\S+@\S+\.\S+/.test(email) && checks.every((c) => c.ok);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setErrors({});
    setFormError(null);
    try {
      const result = await api.post<{ next: string }>("/auth/signup", { email, password, full_name: fullName }, { quiet401: true });
      setPassword("");
      setStep(result.next === "email_verify" ? "email" : "enroll");
    } catch (err) {
      if (err instanceof ApiError && err.code === "weak_password") setErrors({ password: err.message });
      else if (err instanceof ApiError && ["email_taken", "email_not_verified"].includes(err.code)) setErrors({ email: err.message });
      else if (err instanceof ApiError && Object.keys(err.fields).length) setErrors(err.fields);
      else setFormError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const enter = async () => { await refresh(); router.replace(pendingInvite() ? "/invite/accept" : "/onboarding"); };

  if (step === "email") {
    return (
      <>
        <Progress current={1} />
        <AuthHeading title="Verify your email" subtitle="Your account opens once we know this address is yours." />
        <EmailCode email={email.trim()} onResend={() => api.post("/auth/email/resend", undefined, { quiet401: true })}
          onVerify={async (code) => { await api.post("/auth/email/verify", { code }, { quiet401: true }); setStep("enroll"); }} />
      </>
    );
  }
  if (step === "enroll") {
    return (
      <>
        <Progress current={2} />
        <AuthHeading title="Protect your account" subtitle="Your books deserve two locks. Add an authenticator app — it takes about a minute." />
        <TotpSetup onEnrolled={({ recovery_codes, session }) => { setCsrfToken(session.csrf_token); setCodes(recovery_codes); setStep("recovery_codes"); }}
          onLater={async () => { setCsrfToken((await api.post<SessionData>("/auth/mfa/later", undefined, { quiet401: true })).csrf_token); await enter(); }} />
      </>
    );
  }
  if (step === "recovery_codes") {
    return (
      <>
        <Progress current={3} />
        <AuthHeading title="Keep a way back in" subtitle="Two-factor sign-in is on." />
        <RecoveryCodes codes={codes} doneLabel={joining ? "Continue to the invitation" : "Set up my workspace"} onDone={enter} />
      </>
    );
  }

  return (
    <>
      <Progress current={1} />
      <AuthHeading title="Create your account" subtitle="Sixty seconds to a working set of books." />
      <form onSubmit={submit} className="space-y-4" noValidate>
        <Field label="Your name" error={errors.full_name}>
          {(props) => <Input {...props} value={fullName} onChange={(e) => setFullName(e.target.value)} autoComplete="name" autoFocus className="h-11" />}
        </Field>
        <Field label="Email" error={errors.email} hint="Gmail, Outlook, your company’s address: any email works, as long as you can open its inbox.">
          {(props) => <Input {...props} type="email" value={email} onChange={(e) => setEmail(e.target.value)} autoComplete="username" className="h-11" placeholder="you@gmail.com" />}
        </Field>
        <Field label="Password" error={errors.password} hint="A short sentence is stronger and easier to remember than a jumble of symbols.">
          {(props) => <Input {...props} type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="new-password" className="h-11" />}
        </Field>
        {password.length > 0 && (
          <ul className="space-y-1.5 text-[12.5px]">
            {checks.map((c) => (
              <li key={c.label} className={cn("flex items-center gap-2", c.ok ? "text-pos" : "text-ink-3")}>
                <span className={cn("flex h-3.5 w-3.5 items-center justify-center rounded-full border", c.ok ? "border-pos bg-pos text-white" : "border-line-strong")}>
                  {c.ok && <Check className="h-2.5 w-2.5" strokeWidth={3} />}
                </span>
                {c.label}
              </li>
            ))}
          </ul>
        )}
        {formError && <Problem className="text-[13px] text-neg">{formError}</Problem>}
        <Button type="submit" variant="primary" size="lg" className="w-full" loading={busy} disabled={!valid}>
          Continue <ArrowRight className="h-4 w-4" />
        </Button>
      </form>
      <p className="mt-5 text-[13px] text-ink-3">
        Already have an account? <Link href="/login" className="font-medium text-accent hover:underline">Sign in</Link>. Just looking? <Link href="/try" className="font-medium text-accent hover:underline">Try it without an account</Link>.
      </p>
    </>
  );
}

function Progress({ current }: { current: 1 | 2 | 3 }) {
  const steps = ["Account", "Two-factor", "Recovery"];
  return (
    <ol className="mb-8 flex items-center gap-2 text-xs" aria-label="Sign-up progress">
      {steps.map((label, i) => {
        const n = i + 1;
        const state = n < current ? "done" : n === current ? "current" : "todo";
        return (
          <li key={label} className="flex items-center gap-2" aria-current={state === "current" ? "step" : undefined}>
            <span className={cn("num flex h-5 w-5 shrink-0 items-center justify-center rounded-full text-[11px] font-medium",
              state === "done" && "bg-pos text-white", state === "current" && "bg-ink text-ink-inverse", state === "todo" && "border border-line-strong text-ink-3")}>
              {state === "done" ? <Check className="h-3 w-3" strokeWidth={3} /> : n}
            </span>
            <span className={state === "todo" ? "text-ink-3" : "font-medium text-ink"}>{label}</span>
            {n < steps.length && <span className="mx-1 max-[359px]:mx-0 h-px w-6 max-[359px]:w-2 bg-line-strong" />}
          </li>
        );
      })}
    </ol>
  );
}
