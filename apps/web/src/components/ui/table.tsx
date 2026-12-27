"use client";

import { ChevronLeft, ChevronRight } from "lucide-react";
import type { HTMLAttributes, ReactNode, TdHTMLAttributes, ThHTMLAttributes } from "react";
import { cn } from "@/lib/cn";
import { inr, type MoneyOptions } from "@/lib/format";
import { Button } from "./button";
import { ReportLink } from "@/components/report/problem";
import { EmptyState, Skeleton } from "./card";

/** Dense, readable finance table. Numeric columns: pass `num` to Th/Td for right-aligned tabular figures. */
export function Table({ className, children, ...props }: HTMLAttributes<HTMLTableElement>) {
  return (
    <div className="relative w-full overflow-x-auto">
      <table className={cn("w-full border-collapse text-sm", className)} {...props}>{children}</table>
    </div>
  );
}

export function THead({ children, sticky = false }: { children: ReactNode; sticky?: boolean }) {
  return <thead className={cn("text-left", sticky && "sticky top-0 z-10 bg-surface")}>{children}</thead>;
}

export function Th({ className, num, ...props }: ThHTMLAttributes<HTMLTableCellElement> & { num?: boolean }) {
  return (
    <th
      scope="col"
      className={cn("whitespace-nowrap border-b border-line px-3 py-2 text-[11.5px] font-semibold uppercase tracking-wider text-ink-3 first:pl-5 last:pr-5", num && "text-right", className)}
      {...props}
    />
  );
}

export function Tr({ className, interactive, ...props }: HTMLAttributes<HTMLTableRowElement> & { interactive?: boolean }) {
  return (
    <tr
      className={cn("border-b border-line/70 last:border-0", interactive && "cursor-pointer transition-colors hover:bg-surface-2/70 focus-visible:bg-surface-2", className)}
      tabIndex={interactive ? 0 : undefined}
      onKeyDown={interactive ? (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); (e.currentTarget as HTMLElement).click(); } } : undefined}
      {...props}
    />
  );
}

export function Td({ className, num, muted, ...props }: TdHTMLAttributes<HTMLTableCellElement> & { num?: boolean; muted?: boolean }) {
  return <td className={cn("px-3 py-2.5 align-middle first:pl-5 last:pr-5", num && "num text-right whitespace-nowrap", muted && "text-ink-3", className)} {...props} />;
}

/** An amount in paise. Negative values are tinted; zero can be shown as a dash. */
export function Money({
  value, className, colored = false, dashZero = false, ...opts
}: { value: number | string | null | undefined; className?: string; colored?: boolean; dashZero?: boolean } & MoneyOptions) {
  const n = value === null || value === undefined ? null : Number(value);
  if (n === null || (dashZero && n === 0)) return <span className={cn("num text-ink-3", className)}>—</span>;
  return (
    <span className={cn("num", colored && n < 0 && "text-neg", colored && n > 0 && "text-pos", className)}>{inr(value, opts)}</span>
  );
}

export function TableSkeleton({ rows = 6, cols = 5 }: { rows?: number; cols?: number }) {
  return (
    <div className="divide-y divide-line/70" aria-busy="true" aria-label="Loading">
      {Array.from({ length: rows }).map((_, r) => (
        <div key={r} className="flex items-center gap-4 px-5 py-3">
          {Array.from({ length: cols }).map((_, c) => (
            <Skeleton key={c} className={cn("h-3.5", c === 0 ? "w-24" : c === cols - 1 ? "ml-auto w-20" : "flex-1")} />
          ))}
        </div>
      ))}
    </div>
  );
}

export function Pagination({
  total, limit, offset, onChange,
}: { total: number; limit: number; offset: number; onChange: (offset: number) => void }) {
  if (total <= limit) return null;
  const from = offset + 1;
  const to = Math.min(total, offset + limit);
  return (
    <div className="flex items-center justify-between border-t border-line px-5 py-2.5 text-[13px] text-ink-3">
      <span className="num">{from}–{to} of {total}</span>
      <div className="flex gap-1">
        <Button size="icon" variant="ghost" aria-label="Previous page" disabled={offset === 0} onClick={() => onChange(Math.max(0, offset - limit))}>
          <ChevronLeft className="h-4 w-4" />
        </Button>
        <Button size="icon" variant="ghost" aria-label="Next page" disabled={to >= total} onClick={() => onChange(offset + limit)}>
          <ChevronRight className="h-4 w-4" />
        </Button>
      </div>
    </div>
  );
}

/** Loading / error / empty / content in one place, so every list behaves the same way. */
export function DataState({
  loading, error, empty, emptyState, skeleton, onRetry, children,
}: {
  loading: boolean; error?: unknown; empty: boolean; emptyState: ReactNode; skeleton?: ReactNode; onRetry?: () => void; children: ReactNode;
}) {
  if (loading) return <>{skeleton ?? <TableSkeleton />}</>;
  if (error) {
    const message = error instanceof Error ? error.message : "Could not load this.";
    return (
      <EmptyState
        title="Could not load this"
        description={message}
        action={<div className="flex flex-col items-center gap-2">{onRetry && <Button onClick={onRetry}>Try again</Button>}<ReportLink report={{ source: "error", shown: message }} /></div>}
      />
    );
  }
  if (empty) return <>{emptyState}</>;
  return <>{children}</>;
}
