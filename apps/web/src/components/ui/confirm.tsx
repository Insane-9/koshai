"use client";

import { Problem } from "@/components/report/problem";
import type { ReactNode } from "react";
import { Button } from "./button";
import { Dialog } from "./overlay";

/**
 * Confirmation for an action that cannot be undone (revoke, remove, withdraw, sign out).
 * The title names the thing; the description says what happens next. Stays open while the
 * action runs and shows the server's message if it fails.
 */
export function ConfirmDialog({
  open, onOpenChange, title, description, confirmLabel, cancelLabel = "Cancel", tone = "danger", busy = false, error, onConfirm, children,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: ReactNode;
  description?: ReactNode;
  confirmLabel: string;
  cancelLabel?: string;
  tone?: "danger" | "primary";
  busy?: boolean;
  error?: string | null;
  onConfirm: () => void;
  /** The thing being acted on, shown in the body (a name, a device, a key prefix). */
  children: ReactNode;
}) {
  return (
    <Dialog
      open={open}
      onOpenChange={(next) => { if (!busy) onOpenChange(next); }}
      size="sm"
      title={title}
      description={description}
      footer={
        <>
          <Button variant="ghost" disabled={busy} onClick={() => onOpenChange(false)}>{cancelLabel}</Button>
          <Button variant={tone} loading={busy} onClick={onConfirm}>{confirmLabel}</Button>
        </>
      }
    >
      {children}
      {error && <Problem className="mt-3 text-[13px] text-neg">{error}</Problem>}
    </Dialog>
  );
}
