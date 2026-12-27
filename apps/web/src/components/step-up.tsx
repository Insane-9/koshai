"use client";

import { ShieldCheck } from "lucide-react";
import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { api, errorMessage, onStepUpRequired } from "@/lib/api";
import { SecondLockDialog } from "@/components/auth/account-checks";
import { Button } from "@/components/ui/button";
import { OtpInput } from "@/components/ui/otp";
import { Dialog } from "@/components/ui/overlay";
import { useSession } from "@/lib/session";

/**
 * Step-up authentication. Sensitive actions (approving payroll, changing bank details, creating
 * API keys…) need an authenticator code entered in the last few minutes. When the API answers
 * 403 `step_up_required`, this dialog asks for the code and the original request is retried —
 * the calling screen never has to know.
 */

interface StepUpContextValue {
  /** Ask for a code proactively, before starting a sensitive flow. Resolves true when verified. */
  requestStepUp: (reason?: string) => Promise<boolean>;
}
const StepUpContext = createContext<StepUpContextValue | null>(null);

export function StepUpProvider({ children }: { children: ReactNode }) {
  const { session } = useSession();
  const needsSetup = session ? !session.second_lock_on : false;
  const [open, setOpen] = useState(false);
  const [setup, setSetup] = useState(false); // stays open for the recovery codes after the lock is on
  const [reason, setReason] = useState("");
  const [code, setCode] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const setupNeeded = useRef(needsSetup);
  useEffect(() => { setupNeeded.current = needsSetup; }, [needsSetup]);
  const resolver = useRef<((ok: boolean) => void) | null>(null);

  const requestStepUp = useCallback((message?: string) => {
    // One prompt at a time: concurrent callers share the same outcome.
    return new Promise<boolean>((resolve) => {
      const previous = resolver.current;
      resolver.current = (ok) => {
        previous?.(ok);
        resolve(ok);
      };
      setReason(message ?? "Confirm it is you to continue.");
      setCode("");
      setError(null);
      if (setupNeeded.current) setSetup(true);
      else setOpen(true);
    });
  }, []);

  useEffect(() => {
    onStepUpRequired(requestStepUp);
    return () => onStepUpRequired(null);
  }, [requestStepUp]);

  const finish = (ok: boolean) => {
    setOpen(false);
    setSetup(false);
    setBusy(false);
    resolver.current?.(ok);
    resolver.current = null;
  };

  const submit = async (value: string) => {
    if (value.length !== 6 || busy) return;
    setBusy(true);
    setError(null);
    try {
      // quiet401: a wrong code answers 401, which must not be mistaken for an expired session.
      await api.post("/auth/step-up", { code: value }, { quiet401: true });
      finish(true);
    } catch (err) {
      setError(errorMessage(err));
      setCode("");
      setBusy(false);
    }
  };

  return (
    <StepUpContext.Provider value={{ requestStepUp }}>
      {children}
      <SecondLockDialog open={setup} onDone={finish} description={`${reason} This needs a code from an authenticator app, which you have not set up yet. It takes about a minute.`} />
      <Dialog
        open={open}
        onOpenChange={(next) => !next && finish(false)}
        size="sm"
        title={<span className="flex items-center gap-2"><ShieldCheck className="h-4.5 w-4.5 text-accent" /> Confirm it&apos;s you</span>}
        description={reason}
        footer={
          <>
            <Button variant="ghost" onClick={() => finish(false)}>Cancel</Button>
            <Button variant="primary" loading={busy} disabled={code.length !== 6} onClick={() => submit(code)}>Confirm</Button>
          </>
        }
      >
        <div className="py-2">
          <OtpInput value={code} onChange={(v) => { setCode(v); setError(null); }} onComplete={submit} invalid={Boolean(error)} disabled={busy} />
          <p className="mt-4 text-center text-[13px] text-ink-3" role={error ? "alert" : undefined}>
            {error ? <span className="text-neg">{error}</span> : "Enter the 6-digit code from your authenticator app."}
          </p>
        </div>
      </Dialog>
    </StepUpContext.Provider>
  );
}

export function useStepUp(): StepUpContextValue {
  const ctx = useContext(StepUpContext);
  if (!ctx) throw new Error("useStepUp must be used inside <StepUpProvider>");
  return ctx;
}
