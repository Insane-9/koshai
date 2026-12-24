import { cn } from "@/lib/cn";

/** The KoshAI mark: a stylised कोष vault-seal — a ring with a ledger "K" cut by one rule. */
export function Mark({ size = 28, className }: { size?: number; className?: string }) {
  return (
    <svg width={size} height={size} viewBox="0 0 32 32" className={className} aria-hidden="true">
      <rect width="32" height="32" rx="9" fill="var(--ink)" />
      <path d="M10 8v16M10 16.5 20.5 8M13.6 13.4 21.5 24" fill="none" stroke="var(--ink-inverse)" strokeWidth="2.6" strokeLinecap="round" strokeLinejoin="round" />
      <circle cx="23.5" cy="16" r="2.2" fill="var(--accent)" />
    </svg>
  );
}

/** Mira's mark: the quieter sibling of the KoshAI seal. Same line and dot, in a soft round; the dot is her voice. */
export function MiraMark({ size = 28, className, dotClassName }: { size?: number; className?: string; dotClassName?: string }) {
  return (
    <svg width={size} height={size} viewBox="0 0 32 32" className={className} aria-hidden="true">
      <circle cx="16" cy="16" r="16" fill="var(--accent-soft)" />
      <path d="M9 22.5v-10L16 19.5l7-7v10" fill="none" stroke="var(--ink)" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" />
      <circle cx="16" cy="10.6" r="2.2" className={cn("transition-colors", dotClassName ?? "fill-accent")} />
    </svg>
  );
}

export function Wordmark({ className, size = 28 }: { className?: string; size?: number }) {
  return (
    <span className={cn("inline-flex items-center gap-2.5", className)}>
      <Mark size={size} />
      <span className="text-[17px] font-semibold tracking-tight text-ink">
        Kosh<span className="text-accent">AI</span>
      </span>
    </span>
  );
}
