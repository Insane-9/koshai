import { ArrowUpRight } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";
import { cn } from "@/lib/cn";
import { inr } from "@/lib/format";
import type { AccountType } from "./types";

/**
 * Building blocks for printed-quality statements: a ruled table whose figure columns never
 * wrap, section headings, account lines that drill into the ledger, subtotals, called-out
 * derived lines and double-ruled totals.
 */

/**
 * A statement figure in accounting notation: negatives in parentheses (and tinted — the
 * brackets carry the meaning, the colour only helps). Positive figures reserve the width of
 * the closing bracket so decimal points line up down the column.
 */
export function Amount({
  value, symbol = false, dashZero = false, className,
}: { value: number | null | undefined; symbol?: boolean; dashZero?: boolean; className?: string }) {
  if (value === null || value === undefined || (dashZero && value === 0)) {
    return <span className={cn("num whitespace-nowrap text-ink-3", className)}>—<span className="invisible" aria-hidden="true">)</span></span>;
  }
  return (
    <span className={cn("num whitespace-nowrap", value < 0 && "text-neg", className)}>
      {inr(value, { symbol, sign: "accounting" })}
      {value >= 0 && <span className="invisible" aria-hidden="true">)</span>}
    </span>
  );
}

/** A balance with its side. `value` is positive in the account's natural direction. */
export function drCr(type: AccountType, value: number): "Dr" | "Cr" | "" {
  if (value === 0) return "";
  const debitNormal = type === "asset" || type === "expense";
  return (value > 0) === debitNormal ? "Dr" : "Cr";
}

export function Balance({ type, value, className }: { type: AccountType; value: number; className?: string }) {
  const side = drCr(type, value);
  return (
    <span className={cn("num whitespace-nowrap", className)}>
      {inr(Math.abs(value), { symbol: false })}
      <span className="ml-1 inline-block w-[1.4em] text-left text-[0.85em] font-normal text-ink-3">{side}</span>
    </span>
  );
}

/** Integer paise only. Used for group subtotals the API does not return; grand totals always come from the API. */
export const sumMinor = (values: number[]): number => values.reduce((total, value) => total + value, 0);

/** `part` as a percentage of `whole`; null when there is nothing to divide by. Display only. */
export function share(part: number, whole: number): number | null {
  return whole === 0 ? null : (part / whole) * 100;
}

export function StatementTable({ caption, minWidth = 520, className, children }: { caption: string; minWidth?: number; className?: string; children: ReactNode }) {
  return (
    <div className="relative w-full overflow-x-auto">
      <table className={cn("w-full border-collapse text-[13.5px]", className)} style={{ minWidth }}>
        <caption className="sr-only">{caption}</caption>
        {children}
      </table>
    </div>
  );
}

const cell = "px-3 first:pl-5 last:pr-5";

export function ColHead({ num, className, children }: { num?: boolean; className?: string; children?: ReactNode }) {
  return (
    <th scope="col" className={cn(cell, "whitespace-nowrap border-b border-line py-2 text-left text-[11.5px] font-semibold uppercase tracking-wider text-ink-3", num && "text-right", className)}>
      {children}
      {/* Figures reserve a closing bracket's width; headings do too, so both end on the same edge. */}
      {num && <span className="invisible" aria-hidden="true">)</span>}
    </th>
  );
}

/** A figure cell. Never wraps, never truncates. */
export function Num({ className, children }: { className?: string; children?: ReactNode }) {
  return <td className={cn(cell, "num whitespace-nowrap py-2 text-right align-baseline", className)}>{children}</td>;
}

export function SectionRow({ label, cols, note }: { label: ReactNode; cols: number; note?: ReactNode }) {
  return (
    <tr data-print-heading className="border-b border-line/70 bg-surface-2/50">
      <th scope="colgroup" colSpan={cols} className={cn(cell, "py-1.5 text-left text-[11.5px] font-semibold uppercase tracking-wider text-ink-2")}>
        {label}
        {note && <span className="ml-2 font-normal normal-case tracking-normal text-ink-3">{note}</span>}
      </th>
    </tr>
  );
}

/** One account (or head) on a statement. With `href` the name links to its general ledger. */
export function LineRow({
  code, name, href, hint, className, children,
}: { code?: string | null; name: ReactNode; href?: string | null; hint?: ReactNode; className?: string; children: ReactNode }) {
  return (
    <tr className={cn("group border-b border-line/60 transition-colors hover:bg-surface-2/60", className)}>
      <td className={cn(cell, "py-2 align-baseline")}>
        <div className="flex items-baseline gap-3">
          {code !== undefined && <span className="num w-12 shrink-0 text-ink-3">{code}</span>}
          <span className="min-w-0">
            {href ? (
              <Link href={href} className="rounded-[4px] text-ink underline-offset-2 hover:text-accent hover:underline">
                {name}
                <ArrowUpRight className="ml-1 inline h-3 w-3 -translate-y-px text-ink-3 opacity-0 transition-opacity group-hover:opacity-100 group-focus-within:opacity-100 print:hidden" aria-hidden="true" />
              </Link>
            ) : (
              <span className="text-ink">{name}</span>
            )}
            {hint && <span className="ml-2 text-xs text-ink-3">{hint}</span>}
          </span>
        </div>
      </td>
      {children}
    </tr>
  );
}

/** A section with nothing in it still shows, so the statement keeps its shape from period to period. */
export function EmptyLineRow({ cols, children = "No activity" }: { cols: number; children?: ReactNode }) {
  return (
    <tr className="border-b border-line/60">
      <td colSpan={cols} className={cn(cell, "py-2 text-ink-3")}><span className="pl-[3.75rem]">{children}</span></td>
    </tr>
  );
}

const sumStyles = {
  /** Total of one section. */
  subtotal: "border-b border-line bg-surface font-medium text-ink [&>*]:border-t [&>*]:border-line-strong",
  /** A result line the reader looks for: gross profit, EBITDA, net cash flow. */
  derived: "border-y border-line-strong bg-surface-2/80 font-semibold text-ink",
  /** The statement's bottom line, double-ruled as on a printed balance sheet. */
  total: "border-t-2 border-ink/70 bg-surface-2/60 text-[14px] font-semibold text-ink [&>*]:border-b-[3px] [&>*]:border-double [&>*]:border-ink/70",
} as const;

export function SumRow({
  kind, label, hint, children,
}: { kind: keyof typeof sumStyles; label: ReactNode; hint?: ReactNode; children: ReactNode }) {
  return (
    <tr className={sumStyles[kind]}>
      <th scope="row" className={cn(cell, "py-2 text-left align-baseline [font-weight:inherit]", kind === "derived" && "shadow-[inset_3px_0_0_var(--accent)]")}>
        {label}
        {hint && <span className="ml-2 text-xs font-normal text-ink-3">{hint}</span>}
      </th>
      {children}
    </tr>
  );
}

/** Loading placeholder shaped like a statement rather than a generic list. */
export function StatementSkeleton({ rows = 9 }: { rows?: number }) {
  return (
    <div className="divide-y divide-line/70" aria-busy="true" aria-label="Loading statement">
      {Array.from({ length: rows }).map((_, i) => (
        <div key={i} className="flex items-center gap-4 px-5 py-3">
          <div className="skeleton h-3.5 w-10" />
          <div className={cn("skeleton h-3.5", i % 4 === 0 ? "w-32" : i % 3 === 0 ? "w-56" : "w-44")} />
          <div className="skeleton ml-auto h-3.5 w-24" />
        </div>
      ))}
    </div>
  );
}
