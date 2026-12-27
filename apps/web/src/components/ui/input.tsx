"use client";

import { forwardRef, useId, useState, type InputHTMLAttributes, type ReactNode, type SelectHTMLAttributes, type TextareaHTMLAttributes } from "react";
import { ReportLink } from "@/components/report/problem";
import { lastFailure } from "@/lib/api";
import { cn } from "@/lib/cn";
import { inr, parseRupees, rupeesInput } from "@/lib/format";

const base =
  "w-full rounded-[8px] border border-line-strong bg-surface px-3 text-sm text-ink placeholder:text-ink-3 shadow-sm transition-colors hover:border-ink-3 focus:border-accent focus:outline-none focus:ring-2 focus:ring-accent/25 disabled:bg-surface-2 disabled:text-ink-3 aria-[invalid=true]:border-neg aria-[invalid=true]:ring-neg/20";

export const Input = forwardRef<HTMLInputElement, InputHTMLAttributes<HTMLInputElement>>(function Input({ className, ...props }, ref) {
  return <input ref={ref} className={cn(base, "h-9", className)} {...props} />;
});

export const Textarea = forwardRef<HTMLTextAreaElement, TextareaHTMLAttributes<HTMLTextAreaElement>>(function Textarea(
  { className, rows = 3, ...props },
  ref,
) {
  return <textarea ref={ref} rows={rows} className={cn(base, "py-2 leading-relaxed", className)} {...props} />;
});

export const Select = forwardRef<HTMLSelectElement, SelectHTMLAttributes<HTMLSelectElement>>(function Select(
  { className, children, ...props },
  ref,
) {
  return (
    <select
      ref={ref}
      className={cn(
        base,
        "select-arrow h-9 appearance-none pr-9",
        className,
      )}
      {...props}
    >
      {children}
    </select>
  );
});

interface FieldProps {
  label: ReactNode;
  hint?: ReactNode;
  error?: string | null;
  optional?: boolean;
  className?: string;
  children: (props: { id: string; "aria-invalid": boolean; "aria-describedby"?: string }) => ReactNode;
}

/** Label + control + hint/error, wired for screen readers. */
export function Field({ label, hint, error, optional, className, children }: FieldProps) {
  const id = useId();
  const describedBy = error ? `${id}-error` : hint ? `${id}-hint` : undefined;
  return (
    <div className={cn("space-y-1.5", className)}>
      <label htmlFor={id} className="flex items-baseline justify-between text-[13px] font-medium text-ink-2">
        <span>{label}</span>
        {optional && <span className="text-xs font-normal text-ink-3">Optional</span>}
      </label>
      {children({ id, "aria-invalid": Boolean(error), "aria-describedby": describedBy })}
      {error ? (
        <p id={`${id}-error`} role="alert" className="text-xs text-neg">{error}{typeof error === "string" && lastFailure(error) && <ReportLink className="ml-2" report={{ source: "error", shown: error }} />}</p>
      ) : hint ? (
        <p id={`${id}-hint`} className="text-xs text-ink-3">{hint}</p>
      ) : null}
    </div>
  );
}

interface MoneyInputProps extends Omit<InputHTMLAttributes<HTMLInputElement>, "value" | "onChange" | "type"> {
  /** Paise. `null` while empty or unparseable. */
  value: number | null;
  onValueChange: (minor: number | null) => void;
}

/**
 * Rupee entry that speaks paise to the rest of the app. While focused it shows exactly what
 * was typed; otherwise it shows the value with Indian grouping.
 */
export const MoneyInput = forwardRef<HTMLInputElement, MoneyInputProps>(function MoneyInput(
  { value, onValueChange, className, placeholder = "0.00", onBlur, onFocus, ...props },
  ref,
) {
  const [typing, setTyping] = useState<string | null>(null); // non-null only while focused
  const display = typing ?? (value === null ? "" : inr(value, { symbol: false }));

  return (
    <div className="relative">
      <span className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-sm text-ink-3">₹</span>
      <input
        ref={ref}
        inputMode="decimal"
        data-money
        autoComplete="off"
        placeholder={placeholder}
        value={display}
        onChange={(e) => {
          setTyping(document.activeElement === e.target ? e.target.value : null); // filled by voice: show it grouped
          onValueChange(e.target.value.trim() === "" ? null : parseRupees(e.target.value));
        }}
        onFocus={(e) => {
          setTyping(value === null ? "" : rupeesInput(value));
          const input = e.target;
          requestAnimationFrame(() => input.select());
          onFocus?.(e);
        }}
        onBlur={(e) => {
          setTyping(null);
          onBlur?.(e);
        }}
        className={cn(base, "num h-9 pl-7 text-right", className)}
        {...props}
      />
    </div>
  );
});

export function Checkbox({ className, ...props }: InputHTMLAttributes<HTMLInputElement>) {
  return (
    <input
      type="checkbox"
      className={cn(
        "h-4 w-4 shrink-0 rounded-[4px] border border-line-strong bg-surface text-accent accent-[var(--accent)] focus-visible:ring-2 focus-visible:ring-accent/30",
        className,
      )}
      {...props}
    />
  );
}
