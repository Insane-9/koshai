"use client";

import { MailWarning } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { EmailCode } from "@/components/auth/email-code";
import { RecoveryCodes, TotpSetup } from "@/components/auth/totp-setup";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/overlay";
import { api, errorMessage } from "@/lib/api";
import { useSession } from "@/lib/session";

/** Set up the authenticator from inside the app. `onDone(true)` once it is on and the recovery codes are stored. */
export function SecondLockDialog({ open, onDone, onLater, description }: {
  open: boolean; onDone: (ok: boolean) => void; onLater?: () => void; description: string;
}) {
  const { refresh } = useSession();
  const [codes, setCodes] = useState<string[] | null>(null);
  return (
    <Dialog open={open} dismissible={codes === null} onOpenChange={(next) => !next && onDone(false)}
      title={codes ? "Keep a way back in" : "Set up your authenticator app"}
      description={codes ? "Your authenticator app is on. It is asked for at every sign-in from now on." : description}>
      <div className="py-2">
        {codes
          ? <RecoveryCodes codes={codes} doneLabel="I’m done" onDone={() => { setCodes(null); onDone(true); void refresh(); }} />
          : open && <TotpSetup signedIn onEnrolled={(result) => setCodes(result.recovery_codes)} onLater={onLater} />}
      </div>
    </Dialog>
  );
}

/** Asked at sign-in, when two days have passed since the last "I'll do it later". */
export function SecondLockReminder() {
  const { session, refresh } = useSession();
  const [open, setOpen] = useState(false);
  const due = session?.remind_second_lock ?? false;
  const [seen, setSeen] = useState(false);
  if (due && !seen) {
    setSeen(true);
    setOpen(true);
  }
  const later = () => {
    setOpen(false);
    void api.post("/auth/second-lock/later").then(refresh).catch(() => undefined); // asked again next time if this did not arrive
  };
  return <SecondLockDialog open={open} onDone={(ok) => (ok ? setOpen(false) : later())} onLater={later}
    description="Your account is open with a password only. A code from your phone keeps your books safe even if someone learns it." />;
}

/** For someone who signed up before emails had to be verified. */
export function VerifyEmailBanner() {
  const { session, refresh } = useSession();
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  if (!session || session.email_verified) return null;
  const send = () => api.post("/auth/email/mine/send");
  const start = async () => {
    setBusy(true);
    try {
      await send();
      setOpen(true);
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };
  return (
    <>
      <div role="status" className="flex flex-wrap items-center justify-center gap-x-3 gap-y-1 border-b border-warn/25 bg-warn-soft px-4 py-2 text-[13px] text-ink-2">
        <span className="flex items-center gap-2"><MailWarning className="h-4 w-4 shrink-0 text-warn" aria-hidden="true" /> Your email is recorded but not verified. You will need it at your next sign-in.</span>
        <Button size="sm" loading={busy} onClick={() => void start()}>Verify now</Button>
      </div>
      <Dialog open={open} onOpenChange={setOpen} size="sm" title="Verify your email" description="It proves this address is yours.">
        <div className="py-2">
          <EmailCode email={session.user.email} onResend={send} onVerify={async (code) => {
            await api.post("/auth/email/mine/verify", { code }, { quiet401: true });
            setOpen(false);
            toast.success("Your email is verified");
            await refresh();
          }} />
        </div>
      </Dialog>
    </>
  );
}
