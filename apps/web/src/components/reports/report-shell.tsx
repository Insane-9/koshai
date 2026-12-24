"use client";

import { Printer } from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useEffect, useState, type ReactNode } from "react";
import { flushSync } from "react-dom";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Page, PageHeader } from "@/components/ui/page";
import { tabLink, tabStrip } from "@/components/ui/overlay";
import { cn } from "@/lib/cn";
import { fmtDateTime } from "@/lib/format";
import { useSession } from "@/lib/session";
import { ALL_REPORTS, type ReportDefinition } from "./registry";
import "./print.css";

/** Filters that make sense on every report and so follow the reader from one to the next. */
const CARRIED = ["period", "from", "to", "as_of", "entity"] as const;

function Switcher({ current, carry }: { current: ReportDefinition; carry?: Record<string, string | null> }) {
  const params = useSearchParams();
  const query = new URLSearchParams();
  for (const key of CARRIED) {
    const value = params.get(key);
    if (value) query.set(key, value);
  }
  for (const [key, value] of Object.entries(carry ?? {})) {
    if (value) query.set(key, value); else query.delete(key);
  }
  const suffix = query.size ? `?${query}` : "";
  return (
    <nav aria-label="Reports" className={cn(tabStrip, "mb-4 print:hidden")}>
      {ALL_REPORTS.map((report) => {
        const active = report.key === current.key;
        return (
          <Link key={report.key} href={`${report.href}${suffix}`} aria-current={active ? "page" : undefined}
            // On a phone the strip scrolls sideways: bring the current statement into view.
            ref={active ? (element) => { element?.scrollIntoView({ block: "nearest", inline: "center" }); } : undefined}
            className={tabLink(active)}>
            {report.short}
          </Link>
        );
      })}
    </nav>
  );
}

interface ReportPageProps {
  /** Key of the report in the registry. */
  report: string;
  description: ReactNode;
  /** The filter bar's controls (hidden on paper). */
  filters: ReactNode;
  /** "1 Apr 2026 – 23 Dec 2026" or "As of 23 Dec 2026": printed under the title. */
  periodLabel: string;
  /** Printed beside the workspace name when the statement is for one legal entity. */
  entityName?: string | null;
  /** Disable Print until there is a statement to print. */
  printable?: boolean;
  /** Extra query parameters for links to the other statements (e.g. this period's end as their `as_of`). */
  carry?: Record<string, string | null>;
  actions?: ReactNode;
  /** The statement itself — the only thing that reaches the printer. */
  children: ReactNode;
}

/**
 * Shared chrome for every report: header, statement switcher, filter bar and a print root
 * that carries its own letterhead (workspace, title, period, when and by whom it was produced).
 */
export function ReportPage({ report, description, filters, periodLabel, entityName, printable = true, carry, actions, children }: ReportPageProps) {
  const { session } = useSession();
  const definition = ALL_REPORTS.find((r) => r.key === report) ?? ALL_REPORTS[0]!;
  const [printedAt, setPrintedAt] = useState(() => fmtDateTime(new Date()));

  // Stamp the page at the moment it is printed — whether from the button or the browser's own menu.
  useEffect(() => {
    const stamp = () => flushSync(() => setPrintedAt(fmtDateTime(new Date())));
    window.addEventListener("beforeprint", stamp);
    return () => window.removeEventListener("beforeprint", stamp);
  }, []);

  return (
    <Page>
      <PageHeader
        eyebrow="Reports"
        title={definition.title}
        description={description}
        back={{ href: "/reports", label: "All reports" }}
        actions={
          <>
            {actions}
            <Button icon={<Printer className="h-4 w-4" />} disabled={!printable} onClick={() => window.print()}>Print</Button>
          </>
        }
      />
      <Switcher current={definition} carry={carry} />
      <Card className="mb-4 flex flex-wrap items-end gap-x-4 gap-y-3 p-3 print:hidden">{filters}</Card>

      <div data-print-root className="space-y-4">
        <header className="hidden border-b border-line-strong pb-3 print:block">
          <div className="flex items-baseline justify-between gap-6">
            <div className="text-[11pt] font-semibold text-ink">{session?.workspace?.name}{entityName ? ` — ${entityName}` : ""}</div>
            <div className="text-[8pt] text-ink-3">KoshAI</div>
          </div>
          <h1 className="display mt-1 text-[20pt] leading-tight text-ink">{definition.title}</h1>
          <div className="mt-0.5 text-[10pt] text-ink-2">{periodLabel} · Amounts in Indian rupees (₹)</div>
          <div className="mt-1 text-[8pt] text-ink-3">Generated {printedAt} IST{session?.user.full_name ? ` by ${session.user.full_name}` : ""} from the sealed ledger.</div>
        </header>
        {children}
      </div>
    </Page>
  );
}
