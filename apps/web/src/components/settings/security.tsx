"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Eye, EyeOff, History, KeyRound, LockKeyhole, RefreshCw, ShieldCheck, TriangleAlert } from "lucide-react";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { SecondLockDialog } from "@/components/auth/account-checks";
import { RecoveryCodes } from "@/components/auth/totp-setup";
import { Button } from "@/components/ui/button";
import { Badge, Callout, Card, CardBody, CardHeader, EmptyState, Skeleton } from "@/components/ui/card";
import { ConfirmDialog } from "@/components/ui/confirm";
import { Field, Input } from "@/components/ui/input";
import { Dialog } from "@/components/ui/overlay";
import { DataState } from "@/components/ui/table";
import { api, ApiError, errorMessage } from "@/lib/api";
import { cn } from "@/lib/cn";
import { fmtDateTime } from "@/lib/format";
import { useSession } from "@/lib/session";
import { SignInActivity, type LoginEvent } from "./sign-in-activity";

interface SecurityOverview {
  recovery_codes_remaining: number;
  login_history: LoginEvent[];
  mfa: { verified_at: string | null };
}

export const SECURITY_KEY = ["auth", "security"] as const;
export const SESSIONS_KEY = ["auth", "sessions"] as const;
const CODES_PER_SET = 10;
const LOW_CODES = 3;

function TwoFactorCard({ verifiedAt, loading }: { verifiedAt: string | null | undefined; loading: boolean }) {
  const { session } = useSession();
  const [setup, setSetup] = useState(false);
  const minutes = session?.step_up_window_minutes ?? null;
  if (session && (!session.second_lock_on || setup)) {
    return (
      <Card>
        <CardHeader title="Two-factor sign-in" action={<Badge tone="warn" dot>Not set up</Badge>} />
        <CardBody className="space-y-3">
          <p className="text-sm leading-relaxed text-ink-2">Only your password protects this account now. Add an authenticator app, and nobody gets in without your phone too.</p>
          <Button variant="primary" onClick={() => setSetup(true)}>Set up my authenticator app</Button>
        </CardBody>
        <SecondLockDialog open={setup} onDone={() => setSetup(false)} description="It takes about a minute." />
      </Card>
    );
  }
  return (
    <Card>
      <CardHeader title="Two-factor sign-in" action={<Badge tone="pos" dot>Always on</Badge>} />
      <CardBody className="space-y-3">
        <div className="flex items-start gap-3">
          <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-[9px] border border-pos/20 bg-pos-soft text-pos" aria-hidden="true">
            <ShieldCheck className="h-[18px] w-[18px]" />
          </span>
          <div className="min-w-0 text-sm leading-relaxed text-ink-2">
            <p className="font-medium text-ink">Authenticator app</p>
            <p>
              Every sign-in needs your password and a 6-digit code from your authenticator app. This protects the books for everyone in the workspace,
              so <strong className="font-semibold text-ink">it cannot be turned off</strong>.
            </p>
          </div>
        </div>
        <ul className="space-y-1.5 border-t border-line pt-3 text-[13px] text-ink-2">
          <li className="flex items-start gap-2">
            <LockKeyhole className="mt-0.5 h-3.5 w-3.5 shrink-0 text-ink-3" aria-hidden="true" />
            <span>Sensitive actions — large approvals, password and key changes — ask for a fresh code{minutes ? ` if you have not entered one in the last ${minutes} minutes` : ""}.</span>
          </li>
          <li className="flex items-start gap-2">
            <History className="mt-0.5 h-3.5 w-3.5 shrink-0 text-ink-3" aria-hidden="true" />
            {loading ? <Skeleton className="h-4 w-48" /> : <span>This session was verified with a code {verifiedAt ? <>on <time dateTime={verifiedAt}>{fmtDateTime(verifiedAt)}</time></> : "at sign-in"}.</span>}
          </li>
        </ul>
        <p className="text-xs leading-relaxed text-ink-3">
          Lost or replaced your phone? Sign in with a recovery code, or ask a workspace owner to reset your authenticator — you will set it up again at your next sign-in.
        </p>
      </CardBody>
    </Card>
  );
}

function RecoveryCard({ remaining, loading, error, onRetry }: { remaining: number | undefined; loading: boolean; error: unknown; onRetry: () => void }) {
  const queryClient = useQueryClient();
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  // The new codes live here, and only while the dialog is open. They are never cached or stored.
  const [codes, setCodes] = useState<string[] | null>(null);

  const regenerate = async () => {
    setBusy(true);
    setProblem(null);
    try {
      const result = await api.post<{ recovery_codes: string[] }>("/auth/recovery-codes/regenerate");
      setConfirming(false);
      setCodes(result.recovery_codes);
      void queryClient.invalidateQueries({ queryKey: SECURITY_KEY });
    } catch (err) {
      setProblem(
        err instanceof ApiError && err.code === "step_up_required"
          ? "New codes need a code from your authenticator app first. Your current recovery codes still work."
          : `${errorMessage(err)} Your current recovery codes still work.`,
      );
    } finally {
      setBusy(false);
    }
  };

  const count = remaining ?? 0;
  const total = Math.max(CODES_PER_SET, count);
  const low = remaining !== undefined && count <= LOW_CODES;

  return (
    <Card>
      <CardHeader
        title="Recovery codes"
        description="One-time codes that get you in when your phone is not with you."
        action={remaining !== undefined ? <Badge tone={count === 0 ? "neg" : low ? "warn" : "neutral"}>{count} left</Badge> : undefined}
      />
      <CardBody className="space-y-3">
        {loading ? (
          <div className="space-y-2" aria-busy="true" aria-label="Loading recovery codes"><Skeleton className="h-5 w-40" /><Skeleton className="h-3 w-full" /></div>
        ) : error ? (
          <Callout tone="neg" title="Could not check your recovery codes">
            {errorMessage(error)}
            <div className="mt-2"><Button size="sm" onClick={onRetry}>Try again</Button></div>
          </Callout>
        ) : (
          <>
            <div>
              <p className="text-sm text-ink"><span className="num text-[22px] font-medium leading-none">{count}</span> <span className="text-ink-3">of {total} unused</span></p>
              <div className="mt-2 flex gap-1" role="img" aria-label={`${count} of ${total} recovery codes unused`}>
                {Array.from({ length: total }).map((_, index) => (
                  <span key={index} className={cn("h-1.5 flex-1 rounded-full", index < count ? (count === 0 ? "bg-neg" : low ? "bg-warn" : "bg-pos") : "bg-surface-3")} />
                ))}
              </div>
            </div>
            {count === 0 ? (
              <Callout tone="neg" icon={<TriangleAlert className="h-4 w-4 text-neg" />} title="You have no recovery codes left">
                If you lose your phone now, only a workspace owner can get you back in. Generate a new set and keep it somewhere safe.
              </Callout>
            ) : low ? (
              <Callout tone="warn" icon={<TriangleAlert className="h-4 w-4 text-warn" />} title={`Only ${count} recovery ${count === 1 ? "code" : "codes"} left`}>
                Each code works once. Generate a new set before you run out.
              </Callout>
            ) : null}
            <div className="flex flex-wrap items-center justify-between gap-3">
              <p className="min-w-0 flex-1 basis-56 text-xs leading-relaxed text-ink-3">We keep only a fingerprint of each code, so the codes themselves cannot be shown again — only replaced.</p>
              <Button variant={low ? "primary" : "secondary"} icon={<RefreshCw className="h-4 w-4" />} onClick={() => { setProblem(null); setConfirming(true); }}>Generate new codes</Button>
            </div>
          </>
        )}
      </CardBody>

      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        title="Generate new recovery codes?"
        description="You will be asked for your authenticator code, then shown 10 new codes exactly once."
        confirmLabel="Generate new codes"
        busy={busy}
        error={problem}
        onConfirm={() => void regenerate()}
      >
        <div className="flex items-start gap-2.5 rounded-[10px] border border-warn/25 bg-warn-soft px-3.5 py-3 text-[13px] leading-relaxed text-ink-2">
          <KeyRound className="mt-0.5 h-4 w-4 shrink-0 text-warn" aria-hidden="true" />
          <span>
            <strong className="font-semibold text-ink">Your {count > 0 ? `${count} remaining ` : ""}old {count === 1 ? "code stops" : "codes stop"} working immediately.</strong>{" "}
            Anything you printed or saved before becomes useless.
          </span>
        </div>
      </ConfirmDialog>

      <Dialog
        open={codes !== null}
        onOpenChange={() => undefined}
        dismissible={false}
        size="md"
        title="Your new recovery codes"
        description="The previous set no longer works. Store these before you close this window."
      >
        {codes && (
          <RecoveryCodes
            codes={codes}
            doneLabel="I’m done"
            onDone={() => {
              setCodes(null);
              toast.success("Recovery codes replaced", { description: "Only the new set works from now on." });
            }}
          />
        )}
      </Dialog>
    </Card>
  );
}

function PasswordField({
  label, value, onChange, autoComplete, error, hint, show, onToggleShow,
}: {
  label: string; value: string; onChange: (value: string) => void; autoComplete: string; error?: string | null; hint?: string;
  show: boolean; onToggleShow?: () => void;
}) {
  return (
    <Field label={label} error={error} hint={hint}>
      {(props) => (
        <div className="relative">
          <Input {...props} type={show ? "text" : "password"} value={value} onChange={(e) => onChange(e.target.value)} autoComplete={autoComplete}
            maxLength={256} spellCheck={false} autoCapitalize="none" className={onToggleShow ? "pr-10" : undefined} />
          {onToggleShow && (
            <button type="button" onClick={onToggleShow} aria-label={show ? "Hide passwords" : "Show passwords"} aria-pressed={show}
              className="absolute right-1 top-1/2 -translate-y-1/2 rounded-[6px] p-1.5 text-ink-3 hover:bg-surface-2 hover:text-ink">
              {show ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
            </button>
          )}
        </div>
      )}
    </Field>
  );
}

function PasswordCard() {
  const { session, refresh } = useSession();
  const queryClient = useQueryClient();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const [show, setShow] = useState(false);
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState(false);
  const [errors, setErrors] = useState<{ current?: string; next?: string; form?: string }>({});

  const mismatch = confirm.length > 0 && next !== confirm;
  const same = next.length > 0 && next === current;
  const valid = current.length > 0 && next.length > 0 && next === confirm && !same;

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!valid || busy) return;
    setBusy(true);
    setErrors({});
    setDone(false);
    try {
      // quiet401: a wrong current password answers 401 and must not bounce the user to /login.
      await api.post("/auth/password/change", { current_password: current, new_password: next }, { quiet401: true });
      setCurrent("");
      setNext("");
      setConfirm("");
      setShow(false);
      setDone(true);
      void queryClient.invalidateQueries({ queryKey: SESSIONS_KEY });
      void queryClient.invalidateQueries({ queryKey: SECURITY_KEY });
      toast.success("Password changed", { description: "Every other session was signed out." });
    } catch (err) {
      if (err instanceof ApiError && err.code === "invalid_credentials") setErrors({ current: err.message });
      else if (err instanceof ApiError && err.code === "weak_password") setErrors({ next: err.message });
      else if (err instanceof ApiError && err.code === "step_up_required") setErrors({ form: "Changing your password needs a code from your authenticator app. Your password was not changed." });
      else if (err instanceof ApiError && err.status === 401) {
        setErrors({ form: "Your session has ended. Sign in again to change your password." });
        void refresh(); // the app shell sends a signed-out browser to the login page
      } else setErrors({ form: `${errorMessage(err)} Your password was not changed.` });
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card>
      <CardHeader title="Password" description="Changing it signs out every other device." />
      <CardBody>
        <form onSubmit={(e) => void submit(e)} className="space-y-4" noValidate>
          {/* Lets password managers attach the new password to the right account. */}
          <input type="text" name="username" autoComplete="username" value={session?.user.email ?? ""} readOnly hidden />
          <PasswordField label="Current password" value={current} onChange={(v) => { setCurrent(v); setErrors((e) => ({ ...e, current: undefined })); }}
            autoComplete="current-password" error={errors.current} show={show} onToggleShow={() => setShow((v) => !v)} />
          <PasswordField label="New password" value={next} onChange={(v) => { setNext(v); setErrors((e) => ({ ...e, next: undefined })); }}
            autoComplete="new-password" show={show}
            error={errors.next ?? (same ? "Choose a password different from your current one." : null)}
            hint="A short sentence of unrelated words is strong and easy to remember." />
          <PasswordField label="Confirm new password" value={confirm} onChange={setConfirm} autoComplete="new-password" show={show}
            error={mismatch ? "The two new passwords do not match." : null} />
          {errors.form && <Callout tone="neg" title="Password not changed">{errors.form}</Callout>}
          {done && (
            <Callout tone="pos" icon={<ShieldCheck className="h-4 w-4 text-pos" />} title="Password changed">
              Every other session was signed out. This device stays signed in.
            </Callout>
          )}
          <div className="flex flex-wrap items-center justify-between gap-3">
            <p className="flex min-w-0 flex-1 basis-48 items-center gap-1.5 text-xs text-ink-3"><LockKeyhole className="h-3.5 w-3.5 shrink-0" aria-hidden="true" /> You will be asked for your authenticator code.</p>
            <Button type="submit" variant="primary" loading={busy} disabled={!valid}>Change password</Button>
          </div>
        </form>
      </CardBody>
    </Card>
  );
}

/** Two-factor status, recovery codes, password and the account's recent security events. */
export function SecurityTab() {
  const { session } = useSession();
  const security = useQuery({ queryKey: SECURITY_KEY, queryFn: () => api.get<SecurityOverview>("/auth/security") });
  const events = security.data?.login_history ?? [];

  return (
    <div className="space-y-6">
      <div className="grid items-start gap-6 lg:grid-cols-2">
        <div className="space-y-6">
          <TwoFactorCard verifiedAt={security.data?.mfa.verified_at} loading={security.isPending} />
          {session?.second_lock_on && <RecoveryCard remaining={security.data?.recovery_codes_remaining} loading={security.isPending} error={security.error} onRetry={() => void security.refetch()} />}
        </div>
        <PasswordCard />
      </div>

      <Card>
        <CardHeader title="Recent sign-in activity" description="The last 30 security events on your account. Tell a workspace owner if something here was not you." />
        <DataState
          loading={security.isPending}
          error={security.error}
          onRetry={() => void security.refetch()}
          empty={events.length === 0}
          emptyState={<EmptyState className="py-10" icon={<History className="h-5 w-5" />} title="No activity recorded yet" description="Sign-ins, failed attempts and password changes will be listed here." />}
        >
          <SignInActivity events={events} />
        </DataState>
      </Card>
    </div>
  );
}
