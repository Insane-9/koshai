"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useState, type FormEvent } from "react";
import { toast } from "sonner";
import { AuthHeading } from "@/components/auth/auth-shell";
import { Button } from "@/components/ui/button";
import { Callout } from "@/components/ui/card";
import { Field, Input } from "@/components/ui/input";
import { api, errorMessage } from "@/lib/api";

function ResetForm() {
  const router = useRouter();
  const token = useSearchParams().get("token") ?? "";
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const mismatch = confirm.length > 0 && confirm !== password;

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api.post("/auth/password/reset", { token, new_password: password }, { quiet401: true });
      toast.success("Password updated. Sign in with your new password.");
      router.replace("/login");
    } catch (err) {
      setError(errorMessage(err));
      setBusy(false);
    }
  };

  if (!token) {
    return <Callout tone="neg" title="This reset link is incomplete">Request a new one from the <Link className="underline" href="/forgot-password">reset page</Link>.</Callout>;
  }
  return (
    <>
      <AuthHeading title="Choose a new password" subtitle="Every other session will be signed out." />
      <form onSubmit={submit} className="space-y-4" noValidate>
        <Field label="New password" hint="At least 12 characters. A short sentence works well." error={error}>
          {(props) => <Input {...props} type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="new-password" autoFocus className="h-11" />}
        </Field>
        <Field label="Confirm new password" error={mismatch ? "The passwords do not match." : null}>
          {(props) => <Input {...props} type="password" value={confirm} onChange={(e) => setConfirm(e.target.value)} autoComplete="new-password" className="h-11" />}
        </Field>
        <Button type="submit" variant="primary" size="lg" className="w-full" loading={busy} disabled={password.length < 12 || password !== confirm}>Update password</Button>
      </form>
    </>
  );
}

export default function ResetPasswordPage() {
  return <Suspense><ResetForm /></Suspense>;
}
