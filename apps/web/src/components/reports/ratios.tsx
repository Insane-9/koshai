"use client";

import { Gauge } from "lucide-react";
import { Card, EmptyState } from "@/components/ui/card";
import { DataState } from "@/components/ui/table";
import { cn } from "@/lib/cn";
import { fmtDate, inr } from "@/lib/format";
import { AsOfControl, EntityControl } from "./controls";
import { useAsOfParam, useEntityParam } from "./params";
import { fmtPeriod } from "./periods";
import { ReportPage } from "./report-shell";
import type { Ratio, Ratios } from "./types";
import { useReport } from "./use-report";

const UNIT: Record<Ratio["unit"], string> = { x: "×", percent: "%", days: " days", months: " months" };
const REASON: Record<string, string> = {
  denominator_is_zero: "Not available yet: there is nothing to divide by.",
  denominator_is_negative: "Not meaningful: the figure it divides by is below zero.",
  insufficient_history: "Needs more months of history.",
  revenue_did_not_grow: "Not meaningful: revenue did not grow in the window.",
  nothing_recorded: "Nothing is recorded in your books yet.",
  not_burning_cash: "Not burning cash — there is no runway to measure.",
};

function RatioCard({ ratio }: { ratio: Ratio }) {
  return (
    <Card data-print-flat data-print-keep className="flex flex-col p-4">
      <div className="eyebrow">{ratio.label}</div>
      <div className={cn("num mt-2 text-[26px] font-medium leading-none tracking-tight", ratio.value === null ? "text-ink-3" : "text-ink")}>
        {ratio.value === null ? "—" : <>{ratio.value}<span className="text-[15px] text-ink-3">{UNIT[ratio.unit] ?? ""}</span></>}
      </div>
      {ratio.value === null && <p className="mt-2 text-xs text-ink-2">{REASON[ratio.reason ?? ""] ?? "Not available for this period."}</p>}
      <p className="mt-2 flex-1 text-xs leading-relaxed text-ink-3">{ratio.formula}</p>
      <dl className="mt-3 space-y-1 border-t border-line/70 pt-2.5 text-xs">
        <div className="flex justify-between gap-3"><dt className="text-ink-3">Numerator</dt><dd className="num whitespace-nowrap text-ink">{inr(ratio.numerator_minor)}</dd></div>
        <div className="flex justify-between gap-3"><dt className="text-ink-3">Denominator</dt><dd className="num whitespace-nowrap text-ink">{inr(ratio.denominator_minor)}</dd></div>
      </dl>
    </Card>
  );
}

export function RatiosReport() {
  const asOfState = useAsOfParam();
  const entity = useEntityParam();
  const report = useReport<Ratios>("ratios", { as_of: asOfState.asOf, entity_id: entity.entityId });
  const data = report.data;
  const items = data?.ratios ?? [];

  return (
    <ReportPage
      report="ratios"
      description="The ratios lenders, investors and boards ask for. Nothing is a black box: each card shows its formula and the two figures it divides."
      periodLabel={data ? `As of ${fmtDate(data.as_of)} · period ${fmtPeriod({ from: data.period.date_from, to: data.period.date_to })}` : `As of ${fmtDate(asOfState.asOf)}`}
      entityName={entity.entity?.name}
      printable={items.length > 0 && !report.isPlaceholderData}
      filters={<><AsOfControl state={asOfState} /><EntityControl state={entity} /></>}
    >
      <DataState
        loading={report.isPending}
        error={report.error}
        onRetry={() => void report.refetch()}
        skeleton={<div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">{Array.from({ length: 6 }).map((_, i) => <Card key={i} className="h-40 p-4"><div className="skeleton h-3 w-24" /><div className="skeleton mt-4 h-7 w-20" /></Card>)}</div>}
        empty={items.length === 0}
        emptyState={<Card><EmptyState icon={<Gauge className="h-5 w-5" />} title="No ratios yet" description="Ratios appear once the books have entries." /></Card>}
      >
        <div className={cn("grid gap-3 transition-opacity sm:grid-cols-2 lg:grid-cols-3", report.isPlaceholderData && "opacity-50")} aria-busy={report.isPlaceholderData}>
          {items.map((ratio) => <RatioCard key={ratio.key} ratio={ratio} />)}
        </div>
        {data && (
          <p className="text-xs text-ink-3">
            Margins and day counts use the period {fmtPeriod({ from: data.period.date_from, to: data.period.date_to })} ({data.period.days} days); balance figures are as of {fmtDate(data.as_of)}. {data.note}
          </p>
        )}
      </DataState>
    </ReportPage>
  );
}
