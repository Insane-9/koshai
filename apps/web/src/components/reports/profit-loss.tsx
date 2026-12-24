"use client";

import { TrendingUp } from "lucide-react";
import { Fragment } from "react";
import { Button } from "@/components/ui/button";
import { Callout, Card, EmptyState } from "@/components/ui/card";
import { Select } from "@/components/ui/input";
import { StatCard } from "@/components/ui/page";
import { DataState } from "@/components/ui/table";
import { cn } from "@/lib/cn";
import { errorMessage } from "@/lib/api";
import { fmtDate, inr, inrCompact, pct, todayIST } from "@/lib/format";
import { Control, EntityControl, PeriodControl } from "./controls";
import { ledgerHref, useEntityParam, usePeriodParam, useQueryState } from "./params";
import { fmtPeriod, previousPeriod, samePeriodLastYear, type Period } from "./periods";
import { ReportPage } from "./report-shell";
import { Amount, ColHead, LineRow, Num, SectionRow, share, StatementSkeleton, StatementTable, SumRow } from "./statement";
import type { PnlSection, PnlSectionKey, PnlSummary, ProfitAndLoss, StatementLine } from "./types";
import { useReport } from "./use-report";

type Compare = "" | "previous" | "last_year";
const COMPARE_LABEL: Record<Exclude<Compare, "">, string> = { previous: "Previous period", last_year: "Same period last year" };

/** Whether a bigger number is good news (income) or bad news (cost). Only tints the change column. */
const INCOME_SECTIONS: PnlSectionKey[] = ["revenue", "other_income"];

/** The statement's reading order: the API's sections with its derived lines called out between them. */
type Step =
  | { section: PnlSectionKey; total: string }
  | { derived: keyof PnlSummary; label: string; lossLabel?: string; final?: boolean };
const LAYOUT: Step[] = [
  { section: "revenue", total: "Total revenue" },
  { section: "cogs", total: "Total cost of revenue" },
  { derived: "gross_profit_minor", label: "Gross profit", lossLabel: "Gross loss" },
  { section: "payroll", total: "Total people costs" },
  { section: "opex", total: "Total operating expenses" },
  { derived: "ebitda_minor", label: "EBITDA" },
  { section: "depreciation", total: "Total depreciation and amortisation" },
  { derived: "operating_profit_minor", label: "Operating profit (EBIT)", lossLabel: "Operating loss (EBIT)" },
  { section: "interest", total: "Total finance costs" },
  { section: "other_income", total: "Total other income" },
  { section: "other_expense", total: "Total other expenses" },
  { derived: "net_profit_minor", label: "Net profit", lossLabel: "Net loss", final: true },
];

interface MergedLine { account_id: string | null; code: string; name: string; current: number; previous: number }

/** Line up the two periods account by account; an account may appear in only one of them. */
function mergeLines(current: StatementLine[], previous: StatementLine[]): MergedLine[] {
  const byKey = new Map<string, MergedLine>();
  for (const line of current) byKey.set(line.account_id ?? line.code, { account_id: line.account_id, code: line.code, name: line.name, current: line.amount_minor, previous: 0 });
  for (const line of previous) {
    const key = line.account_id ?? line.code;
    const existing = byKey.get(key);
    if (existing) existing.previous = line.amount_minor;
    else byKey.set(key, { account_id: line.account_id, code: line.code, name: line.name, current: 0, previous: line.amount_minor });
  }
  return [...byKey.values()].sort((a, b) => a.code.localeCompare(b.code));
}

/** Percentage change against the comparison figure. Display only. */
function change(current: number, previous: number): number | null {
  return previous === 0 ? null : ((current - previous) / Math.abs(previous)) * 100;
}

function ChangeCells({ current, previous, goodWhen }: { current: number; previous: number; goodWhen: "up" | "down" }) {
  const delta = current - previous;
  const percent = change(current, previous);
  const good = delta === 0 ? null : (delta > 0) === (goodWhen === "up");
  const tone = good === null ? "text-ink-3" : good ? "text-pos" : "text-neg";
  return (
    <>
      <Num className="text-ink-2">{delta === 0 ? <span className="text-ink-3">—</span> : inr(delta, { symbol: false, sign: "always" })}</Num>
      <Num className={tone}>
        {percent === null
          ? <span className="text-ink-3">{current === 0 ? "—" : "new"}</span>
          : `${percent > 0 ? "+" : percent < 0 ? "−" : ""}${Math.abs(percent).toFixed(1)}%`}
      </Num>
    </>
  );
}

const hasLines = (report: ProfitAndLoss | undefined) => Boolean(report?.sections.some((s) => s.lines.length > 0));

export function ProfitLossReport() {
  const periodState = usePeriodParam();
  const entity = useEntityParam();
  const { params, set } = useQueryState();
  const { period, error: periodError } = periodState;
  const rawCompare = params.get("compare");
  const compare: Compare = rawCompare === "previous" || rawCompare === "last_year" ? rawCompare : "";
  const basis: Period | null = compare === "previous" ? previousPeriod(period) : compare === "last_year" ? samePeriodLastYear(period) : null;

  const report = useReport<ProfitAndLoss>("profit-loss", { date_from: period.from, date_to: period.to, entity_id: entity.entityId }, !periodError);
  const prior = useReport<ProfitAndLoss>("profit-loss", { date_from: basis?.from, date_to: basis?.to, entity_id: entity.entityId }, !periodError && basis !== null);

  const data = report.data;
  const priorData = basis && prior.data && !prior.isPlaceholderData ? prior.data : undefined;
  const comparing = Boolean(priorData);
  const cols = comparing ? 6 : 3;
  const revenue = data?.summary.revenue_minor ?? 0;
  const priorSections = new Map<string, PnlSection>((priorData?.sections ?? []).map((s) => [s.key, s]));
  const sections = new Map<string, PnlSection>((data?.sections ?? []).map((s) => [s.key, s]));
  // Sections this screen does not know yet are still shown, just before the bottom line.
  const known = new Set(LAYOUT.flatMap((step) => ("section" in step ? [step.section] : [])));
  const extra = (data?.sections ?? []).filter((s) => !known.has(s.key));
  const empty = !hasLines(data) && !hasLines(priorData);
  const stale = report.isPlaceholderData;

  const renderSection = (section: PnlSection, totalLabel: string) => {
    const before = priorSections.get(section.key);
    const lines = mergeLines(section.lines, before?.lines ?? []);
    const goodWhen = INCOME_SECTIONS.includes(section.key) ? "up" : "down";
    if (lines.length === 0) {
      return (
        <tr key={section.key} className="border-b border-line/60 text-ink-3">
          <th scope="row" className="px-3 py-2 pl-5 text-left font-normal">{section.label}</th>
          <Num><Amount value={0} dashZero /></Num><Num>—</Num>
          {comparing && <><Num><Amount value={0} dashZero /></Num><Num>—</Num><Num>—</Num></>}
        </tr>
      );
    }
    return (
      <Fragment key={section.key}>
        <SectionRow label={section.label} cols={cols} />
        {lines.map((line) => (
          <LineRow key={line.account_id ?? line.code} code={line.code} name={line.name}
            href={line.account_id ? ledgerHref(line.account_id, period, entity.entityId) : null}>
            <Num><Amount value={line.current} dashZero={comparing} /></Num>
            <Num className="text-ink-3">{pct(share(line.current, revenue))}</Num>
            {comparing && (
              <>
                <Num className="text-ink-2"><Amount value={line.previous} dashZero /></Num>
                <ChangeCells current={line.current} previous={line.previous} goodWhen={goodWhen} />
              </>
            )}
          </LineRow>
        ))}
        <SumRow kind="subtotal" label={totalLabel}>
          <Num><Amount value={section.total_minor} /></Num>
          <Num className="font-normal text-ink-3">{pct(share(section.total_minor, revenue))}</Num>
          {comparing && (
            <>
              <Num><Amount value={before?.total_minor ?? 0} /></Num>
              <ChangeCells current={section.total_minor} previous={before?.total_minor ?? 0} goodWhen={goodWhen} />
            </>
          )}
        </SumRow>
      </Fragment>
    );
  };

  const kpis: { label: string; key: keyof PnlSummary; margin?: string }[] = [
    { label: "Revenue", key: "revenue_minor" },
    { label: "Gross profit", key: "gross_profit_minor", margin: "gross margin" },
    { label: "EBITDA", key: "ebitda_minor", margin: "EBITDA margin" },
    { label: "Net profit", key: "net_profit_minor", margin: "net margin" },
  ];

  return (
    <ReportPage
      report="profit-loss"
      description="Income and expenses for the period, with the results a founder watches — gross profit, EBITDA, operating and net profit — and each as a share of revenue."
      periodLabel={`${fmtPeriod(period)}${basis && comparing ? ` · compared with ${fmtPeriod(basis)}` : ""}`}
      entityName={entity.entity?.name}
      printable={Boolean(data) && !empty && !stale && !periodError}
      carry={{ as_of: params.get("as_of") ?? (period.to === todayIST() ? null : period.to) }}
      filters={
        <>
          <PeriodControl state={periodState} />
          <Control label="Compare with">
            {(id) => (
              <Select id={id} value={compare} onChange={(e) => set({ compare: e.target.value || null })} className="w-52">
                <option value="">No comparison</option>
                <option value="previous">{COMPARE_LABEL.previous}</option>
                <option value="last_year">{COMPARE_LABEL.last_year}</option>
              </Select>
            )}
          </Control>
          <EntityControl state={entity} />
        </>
      }
    >
      {periodError ? (
        <Callout tone="neg" title="Check the dates">{periodError} Pick a start date on or before the end date.</Callout>
      ) : (
        <>
          {data && !empty && (
            <div className={cn("grid grid-cols-2 gap-3 lg:grid-cols-4 print:hidden", stale && "opacity-50")}>
              {kpis.map((kpi) => {
                const value = data.summary[kpi.key];
                const margin = share(value, revenue);
                return (
                  <StatCard key={kpi.key} label={kpi.label}
                    value={<span title={inr(value)} className={cn(value < 0 && "text-neg")}>{inrCompact(value)}</span>}
                    delta={priorData ? change(value, priorData.summary[kpi.key]) : undefined}
                    hint={kpi.margin
                      ? (margin === null ? "No revenue in this period" : `${pct(margin)} ${kpi.margin}`)
                      : priorData ? `vs ${inrCompact(priorData.summary.revenue_minor)}` : `Expenses ${inrCompact(data.summary.total_expense_minor)}`} />
                );
              })}
            </div>
          )}

          {basis && prior.error && (
            <Callout tone="warn" title="The comparison period could not be loaded">
              {errorMessage(prior.error)}{" "}
              <Button variant="link" size="sm" onClick={() => void prior.refetch()}>Try again</Button>
            </Callout>
          )}

          <Card data-print-flat className="overflow-hidden">
            <DataState
              loading={report.isPending}
              error={report.error}
              onRetry={() => void report.refetch()}
              skeleton={<StatementSkeleton rows={11} />}
              empty={empty}
              emptyState={
                <EmptyState icon={<TrendingUp className="h-5 w-5" />} title="No income or expenses in this period"
                  description={`Nothing was posted to an income or expense account between ${fmtDate(period.from)} and ${fmtDate(period.to)}. Try a wider period.`}
                  action={periodState.preset !== "fy_to_date" ? <Button onClick={() => periodState.setPreset("fy_to_date")}>Show FY to date</Button> : undefined} />
              }
            >
              {data && (
                <div className={cn("transition-opacity", stale && "opacity-50")} aria-busy={stale}>
                  <StatementTable caption={`Profit and loss, ${fmtPeriod(period)}`} minWidth={comparing ? 900 : 560}>
                    <thead>
                      <tr>
                        <ColHead>Particulars</ColHead>
                        <ColHead num>{comparing ? <PeriodHead label="This period" period={period} /> : "Amount (₹)"}</ColHead>
                        <ColHead num>% of revenue</ColHead>
                        {comparing && basis && (
                          <>
                            <ColHead num><PeriodHead label={COMPARE_LABEL[compare as Exclude<Compare, "">]} period={basis} /></ColHead>
                            <ColHead num>Change (₹)</ColHead>
                            <ColHead num>Change</ColHead>
                          </>
                        )}
                      </tr>
                    </thead>
                    <tbody>
                      {LAYOUT.map((step) => {
                        if ("section" in step) {
                          const section = sections.get(step.section);
                          return section ? renderSection(section, step.total) : null;
                        }
                        const value = data.summary[step.derived];
                        const before = priorData?.summary[step.derived] ?? 0;
                        const cells = (
                          <>
                            <Num><Amount value={value} symbol={step.final} /></Num>
                            <Num>{pct(share(value, revenue))}</Num>
                            {comparing && (
                              <>
                                <Num><Amount value={before} symbol={step.final} /></Num>
                                <ChangeCells current={value} previous={before} goodWhen="up" />
                              </>
                            )}
                          </>
                        );
                        const label = value < 0 && step.lossLabel ? step.lossLabel : step.label;
                        return (
                          <Fragment key={step.derived}>
                            {step.final && extra.map((section) => renderSection(section, `Total ${section.label.toLowerCase()}`))}
                            <SumRow kind={step.final ? "total" : "derived"} label={label}>{cells}</SumRow>
                          </Fragment>
                        );
                      })}
                    </tbody>
                  </StatementTable>
                </div>
              )}
            </DataState>
          </Card>

          {data && !empty && (
            <p className="text-xs text-ink-3">
              Year-end closing entries are excluded, so a closed year still shows its income and expenses.
              {basis && !comparing && !prior.error && " Loading the comparison period…"}
              <span className="print:hidden"> Select an account to see the entries behind its figure.</span>
            </p>
          )}
        </>
      )}
    </ReportPage>
  );
}

function PeriodHead({ label, period }: { label: string; period: Period }) {
  return (
    <span className="inline-flex flex-col items-end leading-tight">
      <span>{label}</span>
      <span className="text-[10.5px] font-normal normal-case tracking-normal">{fmtPeriod(period)}</span>
    </span>
  );
}
