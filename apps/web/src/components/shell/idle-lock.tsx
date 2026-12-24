"use client";

import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/overlay";
import { api } from "@/lib/api";
import { useSession } from "@/lib/session";

const WARN_AFTER_MS = 25 * 60_000; // the server ends idle sessions at 30 minutes
const GRACE_SECONDS = 120;

/**
 * Finance data should not sit open on an unattended screen. After 25 quiet minutes we ask;
 * with no answer the session is ended locally as well as on the server.
 */
export function IdleLock() {
  const { signOut } = useSession();
  const [warning, setWarning] = useState(false);
  const [remaining, setRemaining] = useState(GRACE_SECONDS);
  const last = useRef(0); // set when the effect starts watching

  useEffect(() => {
    const touch = () => { if (!warning) last.current = Date.now(); };
    if (last.current === 0) last.current = Date.now();
    const events = ["pointerdown", "keydown", "scroll", "touchstart"] as const;
    events.forEach((e) => window.addEventListener(e, touch, { passive: true }));
    const timer = window.setInterval(() => {
      if (!warning && Date.now() - last.current > WARN_AFTER_MS) {
        setRemaining(GRACE_SECONDS);
        setWarning(true);
      }
    }, 15_000);
    return () => {
      events.forEach((e) => window.removeEventListener(e, touch));
      window.clearInterval(timer);
    };
  }, [warning]);

  useEffect(() => {
    if (!warning) return;
    const timer = window.setInterval(() => {
      setRemaining((s) => {
        if (s <= 1) {
          window.clearInterval(timer);
          void signOut();
          return 0;
        }
        return s - 1;
      });
    }, 1000);
    return () => window.clearInterval(timer);
  }, [warning, signOut]);

  const stay = async () => {
    last.current = Date.now();
    setWarning(false);
    await api.get("/auth/session").catch(() => undefined); // slides the server-side idle window
  };

  return (
    <Dialog
      open={warning}
      onOpenChange={(open) => !open && void stay()}
      size="sm"
      title="Still there?"
      description="For your security you will be signed out after a period of inactivity."
      footer={<><Button variant="ghost" onClick={() => void signOut()}>Sign out now</Button><Button variant="primary" onClick={() => void stay()}>Stay signed in</Button></>}
    >
      <p className="py-2 text-center text-sm text-ink-2">
        Signing out in <span className="num text-lg font-medium text-ink">{Math.floor(remaining / 60)}:{String(remaining % 60).padStart(2, "0")}</span>
      </p>
    </Dialog>
  );
}
