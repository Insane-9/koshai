"use client";

import { ArrowRight, ShieldAlert, ShieldCheck } from "lucide-react";
import Link from "next/link";
import { Card } from "@/components/ui/card";
import { Page, PageHeader, Section } from "@/components/ui/page";
import { fmtDate, fyLabel, fyStart, todayIST } from "@/lib/format";
import { MANAGEMENT_REPORTS, STATEMENTS, type ReportDefinition } from "./registry";
import type { BalanceSheet, CashFlow, TrialBalance } from "./types";
import { useReport } from "./use-report";

/** `true` ties out, `false` does not, `null` not known (loading, failed, or the report carries no proof). */
type Proof = boolean | null;

function ReportCard({ report, proof, scope }: { report: ReportDefinition; proof: Proof; scope: string }) {
  const Icon = report.icon;
  return (
    <Link href={report.href} className="group block rounded-[14px]">
      <Card className="flex h-full flex-col p-5 transition-shadow group-hover:shadow-md">
        <div className="flex items-start justify-between gap-3">
          <span className="flex h-10 w-10 items-center justify-center rounded-[10px] border border-line bg-surface-2 text-ink-2 transition-colors group-hover:border-accent-line group-hover:bg-accent-soft group-hover:text-accent">
            <Icon className="h-5 w-5" strokeWidth={1.8} aria-hidden="true" />
          </span>
          <ArrowRight className="mt-1 h-4 w-4 text-ink-3 transition-transform group-hover:translate-x-0.5 group-hover:text-ink" aria-hidden="true" />
        </div>
        <h3 className="mt-4 text-[16px] font-semibold tracking-tight text-ink">{report.title}</h3>
        <p className="mt-1 flex-1 text-[13.5px] leading-relaxed text-ink-3">{report.purpose}</p>
        <p className="mt-4 flex items-start gap-1.5 border-t border-line/70 pt-3 text-[12.5px] leading-snug">
          {!report.proof ? (
            <span className="text-ink-3">{report.note}</span>
          ) : proof === false ? (
            <><ShieldAlert className="mt-px h-4 w-4 shrink-0 text-neg" aria-hidden="true" /><span className="font-medium text-neg">Does not tie out — open to review</span></>
          ) : (
            <>
              <ShieldCheck className={proof ? "mt-px h-4 w-4 shrink-0 text-pos" : "mt-px h-4 w-4 shrink-0 text-ink-3"} aria-hidden="true" />
              <span className="text-ink-2">{report.proof}{proof && <span className="text-ink-3"> · verified {scope}</span>}</span>
            </>
          )}
        </p>
      </Card>
    </Link>
  );
}

export function ReportsHub() {
  const today = todayIST();
  const year = { from: fyStart(today), to: today };
  // The same requests the statements make when opened with their default filters, so the
  // proof shown here is the proof the reader will see — and the statement opens instantly.
  const trial = useReport<TrialBalance>("trial-balance", { as_of: today, entity_id: "" });
  const sheet = useReport<BalanceSheet>("balance-sheet", { as_of: today, entity_id: "" });
  const cash = useReport<CashFlow>("cash-flow", { date_from: year.from, date_to: year.to, entity_id: "" });

  const proofs: Record<string, { proof: Proof; scope: string }> = {
    "trial-balance": { proof: trial.data?.checks.balanced ?? null, scope: "today" },
    "balance-sheet": { proof: sheet.data?.checks.balanced ?? null, scope: "today" },
    "schedule-iii": { proof: sheet.data?.checks.balanced ?? null, scope: "today" },
    "cash-flow": { proof: cash.data?.checks.reconciles ?? null, scope: `for ${fyLabel(today)} to date` },
  };
  const card = (report: ReportDefinition) => (
    <ReportCard key={report.key} report={report} proof={proofs[report.key]?.proof ?? null} scope={proofs[report.key]?.scope ?? ""} />
  );

  return (
    <Page>
      <PageHeader
        eyebrow="Books"
        title="Reports"
        description={`Statements drawn straight from the sealed ledger, as of ${fmtDate(today)}. Nothing is estimated or cached, and each statement carries its own proof that it ties out.`}
      />
      <Section title="Financial statements" description="Every figure drills down to the entries behind it.">
        <div className="stagger grid gap-4 sm:grid-cols-2 lg:grid-cols-3">{STATEMENTS.map(card)}</div>
      </Section>
      {MANAGEMENT_REPORTS.length > 0 && (
        <Section title="Management reports" description="Budgets, cost centres, forecasts and ratios." className="mt-8">
          <div className="stagger grid gap-4 sm:grid-cols-2 lg:grid-cols-3">{MANAGEMENT_REPORTS.map(card)}</div>
        </Section>
      )}
    </Page>
  );
}
