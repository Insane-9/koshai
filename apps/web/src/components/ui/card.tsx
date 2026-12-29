import type { HTMLAttributes, ReactNode } from "react";
import { cn } from "@/lib/cn";

export function Card({ className, ...props }: HTMLAttributes<HTMLDivElement>) {
  return <div className={cn("rounded-[14px] border border-line bg-surface shadow-sm", className)} {...props} />;
}

export function CardHeader({
  title, description, action, className,
}: { title: ReactNode; description?: ReactNode; action?: ReactNode; className?: string }) {
  return (
    <div className={cn("flex flex-wrap items-start justify-between gap-x-4 gap-y-3 px-5 pt-4 pb-3", className)}>
      {/* The text keeps a readable width; an action too wide to sit beside it goes below. */}
      <div className="min-w-0 flex-1 basis-32">
        <h3 className="truncate text-[15px] font-semibold tracking-tight text-ink">{title}</h3>
        {description && <p className="mt-0.5 text-[13px] text-ink-3">{description}</p>}
      </div>
      {action && <div className="max-w-full shrink-0">{action}</div>}
    </div>
  );
}

export function CardBody({ className, ...props }: HTMLAttributes<HTMLDivElement>) {
  return <div className={cn("px-5 pb-5", className)} {...props} />;
}

type Tone = "neutral" | "accent" | "pos" | "neg" | "warn" | "info";
const tones: Record<Tone, string> = {
  neutral: "bg-surface-2 text-ink-2 border-line",
  accent: "bg-accent-soft text-accent border-accent-line",
  pos: "bg-pos-soft text-pos border-pos/20",
  neg: "bg-neg-soft text-neg border-neg/20",
  warn: "bg-warn-soft text-warn border-warn/25",
  info: "bg-info-soft text-info border-info/20",
};

export function Badge({
  tone = "neutral", dot = false, className, children,
}: { tone?: Tone; dot?: boolean; className?: string; children: ReactNode }) {
  return (
    <span className={cn("inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 text-[11.5px] font-medium leading-4 whitespace-nowrap", tones[tone], className)}>
      {dot && <span className="h-1.5 w-1.5 rounded-full bg-current" aria-hidden="true" />}
      {children}
    </span>
  );
}

const STATUS_TONE: Record<string, Tone> = {
  posted: "pos", approved: "pos", paid: "pos", active: "pos", verified: "pos", clean: "pos", open: "pos", done: "pos",
  confirmed: "pos", matched: "pos", signed: "pos", settled: "pos", resolved: "pos", ok: "pos", healthy: "pos",
  pending: "warn", submitted: "warn", draft: "neutral", computed: "info", needs_clarification: "warn", partial: "warn",
  needs_attention: "warn", soft_closed: "warn", unverified: "warn", invited: "info", queued: "info", running: "info",
  overdue: "neg", rejected: "neg", failed: "neg", frozen: "neg", locked: "neutral", cancelled: "neutral", stale: "neg",
  quarantined: "neg", suspended: "neg", disputed: "neg", discarded: "neutral", archived: "neutral", revoked: "neutral",
  expired: "neutral", dead: "neg", critical: "neg", high: "neg", medium: "warn", low: "info", info: "info",
};

/** A status string from the API, rendered consistently everywhere. */
export function StatusBadge({ status, className }: { status: string | null | undefined; className?: string }) {
  if (!status) return null;
  const label = status.replace(/_/g, " ");
  return (
    <Badge tone={STATUS_TONE[status] ?? "neutral"} dot className={cn("capitalize", className)}>
      {label}
    </Badge>
  );
}

export function Kbd({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <kbd className={cn("inline-flex h-5 min-w-5 items-center justify-center rounded-[5px] border border-line-strong bg-surface-2 px-1 font-sans text-[11px] font-medium text-ink-2", className)}>
      {children}
    </kbd>
  );
}

export function Skeleton({ className }: { className?: string }) {
  return <div className={cn("skeleton h-4", className)} aria-hidden="true" />;
}

export function EmptyState({
  icon, title, description, action, className,
}: { icon?: ReactNode; title: ReactNode; description?: ReactNode; action?: ReactNode; className?: string }) {
  return (
    <div className={cn("flex flex-col items-center justify-center px-6 py-14 text-center", className)}>
      {icon && (
        <div className="mb-4 flex h-12 w-12 items-center justify-center rounded-full border border-line bg-surface-2 text-ink-3">{icon}</div>
      )}
      <h3 className="text-[15px] font-semibold text-ink">{title}</h3>
      {description && <p className="mt-1 max-w-sm text-sm text-ink-3">{description}</p>}
      {action && <div className="mt-5">{action}</div>}
    </div>
  );
}

export function Callout({
  tone = "info", title, children, icon, className,
}: { tone?: Tone; title?: ReactNode; children?: ReactNode; icon?: ReactNode; className?: string }) {
  return (
    <div role={tone === "neg" ? "alert" : "note"} className={cn("flex gap-3 rounded-[10px] border px-3.5 py-3 text-[13px] leading-relaxed", tones[tone], className)}>
      {icon && <div className="mt-0.5 shrink-0">{icon}</div>}
      <div className="min-w-0 text-ink-2">
        {title && <div className="font-semibold text-ink">{title}</div>}
        {children}
      </div>
    </div>
  );
}

export function Avatar({ name, size = 28, className }: { name: string | null | undefined; size?: number; className?: string }) {
  const text = (name ?? "?").trim();
  const parts = text.split(/\s+/);
  const letters = ((parts[0]?.[0] ?? "?") + (parts.length > 1 ? (parts[parts.length - 1]?.[0] ?? "") : "")).toUpperCase();
  let hash = 0;
  for (const ch of text) hash = (hash * 31 + ch.charCodeAt(0)) % 360;
  return (
    <span
      className={cn("inline-flex shrink-0 items-center justify-center rounded-full font-semibold text-white", className)}
      style={{ width: size, height: size, fontSize: size * 0.38, background: `oklch(0.52 0.11 ${hash})` }}
      aria-hidden="true"
    >
      {letters}
    </span>
  );
}
