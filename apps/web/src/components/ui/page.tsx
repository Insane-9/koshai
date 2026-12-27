import { ArrowDownRight, ArrowUpRight } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";
import { cn } from "@/lib/cn";
import { Card } from "./card";

/** Standard page frame: eyebrow, title, description, actions, then content. */
export function PageHeader({
  eyebrow, title, description, actions, className, back,
}: { eyebrow?: ReactNode; title: ReactNode; description?: ReactNode; actions?: ReactNode; className?: string; back?: { href: string; label: string } }) {
  return (
    <header className={cn("mb-6 flex flex-wrap items-end justify-between gap-x-6 gap-y-3", className)}>
      <div className="min-w-0">
        {back && (
          <Link href={back.href} className="mb-2 inline-flex items-center gap-1 text-[13px] text-ink-3 hover:text-ink">
            <span aria-hidden="true">←</span> {back.label}
          </Link>
        )}
        {eyebrow && <div className="eyebrow mb-1.5">{eyebrow}</div>}
        <h1 className="display text-[30px] leading-[1.1] text-ink sm:text-[34px]">{title}</h1>
        {description && <p className="mt-1.5 max-w-2xl text-sm leading-relaxed text-ink-3">{description}</p>}
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </header>
  );
}

export function Page({ children, className, wide = false }: { children: ReactNode; className?: string; wide?: boolean }) {
  return <div className={cn("mx-auto w-full px-4 py-6 sm:px-6 lg:px-8 lg:py-8", wide ? "max-w-[1400px]" : "max-w-6xl", className)}>{children}</div>;
}

export function StatCard({
  label, value, hint, delta, deltaGoodWhen = "up", icon, children, className, href,
}: {
  label: ReactNode; value: ReactNode; hint?: ReactNode; delta?: number | null; deltaGoodWhen?: "up" | "down";
  icon?: ReactNode; children?: ReactNode; className?: string; href?: string;
}) {
  const good = delta === null || delta === undefined ? null : deltaGoodWhen === "up" ? delta >= 0 : delta <= 0;
  const body = (
    <Card className={cn("relative h-full overflow-hidden p-4 transition-shadow", href && "hover:shadow-md", className)}>
      <div className="flex items-center justify-between gap-2">
        <span className="eyebrow">{label}</span>
        {icon && <span className="text-ink-3">{icon}</span>}
      </div>
      <div className="num mt-2 text-[26px] font-medium leading-none tracking-tight text-ink">{value}</div>
      <div className="mt-2 flex min-h-5 items-center gap-2 text-xs text-ink-3">
        {delta !== null && delta !== undefined && Number.isFinite(delta) && (
          <span className={cn("inline-flex items-center gap-0.5 font-medium", good ? "text-pos" : "text-neg")}>
            {delta >= 0 ? <ArrowUpRight className="h-3.5 w-3.5" /> : <ArrowDownRight className="h-3.5 w-3.5" />}
            {Math.abs(delta).toFixed(1)}%
          </span>
        )}
        {hint && <span className="line-clamp-2">{hint}</span>}
      </div>
      {children && <div className="mt-3">{children}</div>}
    </Card>
  );
  return href ? <Link href={href} className="block rounded-[14px]">{body}</Link> : body;
}

/** Key/value rows for detail panes. */
export function DescriptionList({ items, className }: { items: { label: ReactNode; value: ReactNode }[]; className?: string }) {
  return (
    <dl className={cn("divide-y divide-line/70 text-sm", className)}>
      {items.map((item, i) => (
        <div key={i} className="flex items-start justify-between gap-6 py-2.5">
          <dt className="shrink-0 text-ink-3">{item.label}</dt>
          <dd className="min-w-0 text-right text-ink">{item.value}</dd>
        </div>
      ))}
    </dl>
  );
}

export function Section({ title, description, action, children, className }: { title: ReactNode; description?: ReactNode; action?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section className={cn("space-y-3", className)}>
      <div className="flex items-end justify-between gap-4">
        <div>
          <h2 className="text-[15px] font-semibold tracking-tight text-ink">{title}</h2>
          {description && <p className="text-[13px] text-ink-3">{description}</p>}
        </div>
        {action}
      </div>
      {children}
    </section>
  );
}
