"use client";

import { useEffect, useRef } from "react";
import { cn } from "@/lib/cn";

/**
 * Six-box authenticator code input. One real <input> underneath (so paste, SMS/OTP autofill,
 * password managers and screen readers all work); the boxes are presentation.
 */
export function OtpInput({
  value, onChange, onComplete, length = 6, autoFocus = true, invalid = false, disabled = false, label,
}: {
  value: string; onChange: (value: string) => void; onComplete?: (value: string) => void;
  length?: number; autoFocus?: boolean; invalid?: boolean; disabled?: boolean; label?: string;
}) {
  const ref = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (autoFocus) ref.current?.focus();
  }, [autoFocus]);

  return (
    <div className="relative mx-auto w-fit" onClick={() => ref.current?.focus()}>
      <input
        ref={ref}
        value={value}
        disabled={disabled}
        onChange={(e) => {
          const next = e.target.value.replace(/\D/g, "").slice(0, length);
          onChange(next);
          if (next.length === length) onComplete?.(next);
        }}
        inputMode="numeric"
        autoComplete="one-time-code"
        pattern="\d*"
        maxLength={length}
        aria-label={label ?? `${length}-digit code from your authenticator app`}
        aria-invalid={invalid}
        className="peer absolute inset-0 h-full w-full cursor-text opacity-0"
      />
      <div className={cn("flex gap-2", invalid && "animate-[shake_0.35s_ease-in-out]")} aria-hidden="true">
        {Array.from({ length }).map((_, i) => {
          const char = value[i] ?? "";
          const active = i === Math.min(value.length, length - 1);
          return (
            <div
              key={i}
              className={cn(
                "num flex h-13 w-11 max-[400px]:w-9 items-center justify-center rounded-[10px] border bg-surface text-xl font-medium shadow-sm transition-colors",
                invalid ? "border-neg text-neg" : char ? "border-ink-3 text-ink" : "border-line-strong text-ink-3",
                active && !invalid && "peer-focus:border-accent peer-focus:ring-2 peer-focus:ring-accent/25",
                i === 2 && "mr-2",
              )}
            >
              {char || <span className="h-1.5 w-1.5 rounded-full bg-line-strong" />}
            </div>
          );
        })}
      </div>
    </div>
  );
}
