import { ShieldAlert, ShieldCheck, TriangleAlert } from "lucide-react";
import { Callout } from "@/components/ui/card";
import { cn } from "@/lib/cn";
import type { LintReport } from "./types";

/** The §27 linter verdict. Blocking findings explain the law and how to fix the wording. */
export function LintFindings({ report, compact = false }: { report: LintReport | null | undefined; compact?: boolean }) {
  if (!report) return null;
  if (report.findings.length === 0) {
    return (
      <Callout tone="pos" icon={<ShieldCheck className="h-4 w-4" />} title="No clause problems found">
        The wording passed the Indian Contract Act §27 checks. This is an automated check, not legal advice.
      </Callout>
    );
  }
  return (
    <div className="space-y-2">
      {report.blocks > 0 && !compact && (
        <Callout tone="neg" icon={<ShieldAlert className="h-4 w-4" />} title="This document cannot be sent for signature">
          It contains wording that is not lawful in an Indian employment document. Nobody can override this — change the wording.
        </Callout>
      )}
      <ul className="space-y-2">
        {report.findings.map((f, i) => {
          const block = f.severity === "block";
          return (
            <li key={`${f.rule_id}-${i}`} className={cn("rounded-[10px] border p-3 text-[13px]", block ? "border-neg/30 bg-neg-soft" : "border-warn/30 bg-warn-soft")}>
              <div className="flex items-start gap-2">
                {block ? <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-neg" /> : <TriangleAlert className="mt-0.5 h-4 w-4 shrink-0 text-warn" />}
                <div className="min-w-0 space-y-1">
                  <p className="font-semibold text-ink">{f.title} <span className="font-normal text-ink-3">· {block ? "blocks sending" : "review with counsel"}</span></p>
                  {f.excerpt && <p className="italic text-ink-2">“{f.excerpt}”</p>}
                  <p className="text-ink-2">{f.explanation}</p>
                  {f.remedy && <p className="text-ink-2"><span className="font-medium text-ink">Fix: </span>{f.remedy}</p>}
                  {f.legal_basis && <p className="text-xs text-ink-3">{f.legal_basis}</p>}
                </div>
              </div>
            </li>
          );
        })}
      </ul>
    </div>
  );
}
