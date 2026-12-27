"use client";

import { Flag } from "lucide-react";
import type { ReactNode } from "react";
import { cn } from "@/lib/cn";
import { openReport, type Report } from "@/lib/report";

/** A small "Report" button beside something the app said. */
export function ReportLink({ report, label = "Report", className }: { report: Report; label?: string; className?: string }) {
  return (
    <button type="button" onClick={() => openReport(report)} aria-label={label}
      className={cn("inline-flex items-center gap-1 text-[12px] font-normal text-ink-3 hover:text-ink hover:underline", className)}>
      <Flag className="h-3 w-3" aria-hidden="true" /> Report
    </button>
  );
}

/** An error message on the page, with a way to report it. */
export function Problem({ children, className }: { children: ReactNode; className?: string }) {
  if (!children) return null;
  return (
    <div className={className}>
      <span role="alert">{children}</span>
      {typeof children === "string" && <ReportLink className="ml-2" report={{ source: "error", shown: children }} />}
    </div>
  );
}
