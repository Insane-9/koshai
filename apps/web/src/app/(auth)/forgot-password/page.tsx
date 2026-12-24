"use client";

import { MailCheck } from "lucide-react";
import Link from "next/link";
import { useState, type FormEvent } from "react";
import { AuthHeading } from "@/components/auth/auth-shell";
import { Button } from "@/components/ui/button";
import { Callout } from "@/components/ui/card";
import { Field, Input } from "@/components/ui/input";
import { api, errorMessage } from "@/lib/api";

export default function ForgotPasswordPage() {
  const [email, setEmail] = useState("");
  const [sent, setSent] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api.post("/auth/password/forgot", { email }, { quiet401: true });
      setSent(true);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <AuthHeading title="Reset your password" subtitle="We will email a link that works for 30 minutes. You will still need your authenticator app to sign in." />
      {sent ? (
        <Callout tone="pos" icon={<MailCheck className="h-4 w-4" />} title="Check your inbox">
          If an account exists for {email}, a reset link is on its way.
        </Callout>
      ) : (
        <form onSubmit={submit} className="space-y-4" noValidate>
          <Field label="Work email" error={error}>
            {(props) => <Input {...props} type="email" value={email} onChange={(e) => setEmail(e.target.value)} autoComplete="username" autoFocus className="h-11" />}
          </Field>
          <Button type="submit" variant="primary" size="lg" className="w-full" loading={busy} disabled={!/\S+@\S+\.\S+/.test(email)}>Send reset link</Button>
        </form>
      )}
      <p className="mt-5 text-[13px] text-ink-3"><Link href="/login" className="font-medium text-accent hover:underline">Back to sign in</Link></p>
    </>
  );
}
