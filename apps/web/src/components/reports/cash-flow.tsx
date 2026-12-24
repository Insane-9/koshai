"use client";

import { ChevronRight, Waves } from "lucide-react";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Callout, Card, CardHeader, EmptyState } from "@/components/ui/card";
import { DataState } from "@/components/ui/table";
import { Waterfall } from "@/components/ui/waterfall";
import { cn } from "@/lib/cn";
import { fmtDate, inr, todayIST } from "@/lib/format";
import { EntityControl, PeriodControl } from "./controls";
import { IntegrityStrip } from "./integrity";
import { ledgerHref, useEntityParam, usePeriodParam, useQueryState } from "./params";
import { addDays, fmtPeriod } from "./periods";
import { ReportPage } from "./report-shell";
import { Amount, ColHead, LineRow, Num, StatementSkeleton, StatementTable, sumMinor, SumRow } from "./statement";
import type { CashFlow, CashFlowActivity } from "./types";
import { useReport } from "./use-report";

const SHORT: Record<CashFlowActivity["key"], string> = { operating: "Operating", investing: "Investing", financing: "Financing" };

export function CashFlowReport() {
  const periodState = usePeriodParam();
  const entity = useEntityParam();
  const { params } = useQueryState();
  const { period, error: periodError } = periodState;
  const [collapsed, setCollapsed] = useState<ReadonlySet<string>>(new Set());

  const report = useReport<CashFlow>("cash-flow", { date_from: period.from, date_to: period.to, entity_id: entity.entityId }, !periodError);
  const data = report.data;
  const activities = data?.activities ?? [];
  const lineCount = sumMinor(activities.map((a) => a.lines.length));
  const empty = !data || (lineCount === 0 && data.opening_cash_minor === 0 && data.closing_cash_minor === 0);
  const stale = report.isPlaceholderData;
  const allCollapsed = activities.every((a) => a.lines.length === 0 || collapsed.has(a.key));

  const toggle = (key: string) => setCollapsed((prev) => {
    const next = new Set(prev);
    if (next.has(key)) next.delete(key); else next.add(key);
    return next;
  });

  return (
    <ReportPage
      report="cash-flow"
      description="How the cash and bank balance moved over the period, by what the money was for. Direct method: every line is real cash in or out."
      periodLabel={fmtPeriod(period)}
      entityName={entity.entity?.name}
      printable={!empty && !stale && !periodError}
      carry={{ as_of: params.get("as_of") ?? (period.to === todayIST() ? null : period.to) }}
      filters={<><PeriodControl state={periodState} /><EntityControl state={entity} /></>}
    >
      {periodError ? (
        <Callout tone="neg" title="Check the dates">{periodError} Pick a start date on or before the end date.</Callout>
      ) : (
        <>
          {data && !empty && (
            <IntegrityStrip
              ok={data.checks.reconciles}
              title="Reconciled"
              detail="opening cash + net change = closing cash"
              failTitle="The cash flow does not reconcile to the cash balance"
              difference={data.checks.difference_minor}
              facts={[
                { label: "Opening", value: inr(data.opening_cash_minor) },
                { label: "Net change", value: inr(data.net_change_minor, { sign: "always" }) },
                { label: "Closing", value: inr(data.closing_cash_minor) },
              ]}
            />
          )}

          <DataState
            loading={report.isPending}
            error={report.error}
            onRetry={() => void report.refetch()}
            skeleton={<Card><StatementSkeleton rows={8} /></Card>}
            empty={empty}
            emptyState={
              <Card>
                <EmptyState icon={<Waves className="h-5 w-5" />} title="No cash movements in this period"
                  description={`No entry touched a cash or bank account between ${fmtDate(period.from)} and ${fmtDate(period.to)}, and there was no balance to carry. Try a wider period.`}
                  action={periodState.preset !== "fy_to_date" ? <Button onClick={() => periodState.setPreset("fy_to_date")}>Show FY to date</Button> : undefined} />
              </Card>
            }
          >
            {data && (
              <div className={cn("space-y-4 transition-opacity", stale && "opacity-50")} aria-busy={stale}>
                <Card data-print-flat data-print-keep>
                  <CardHeader title="Cash bridge" description="Opening balance, the net effect of each activity, and where cash ended up." />
                  <div className="px-3 pb-4 sm:px-5">
                    <Waterfall
                      label={`Cash bridge: opening ${inr(data.opening_cash_minor)}, ${activities.map((a) => `${SHORT[a.key] ?? a.label} ${inr(a.net_minor, { sign: "always" })}`).join(", ")}, closing ${inr(data.closing_cash_minor)}`}
                      runningLabel="Cash after"
                      steps={[
                        { label: "Opening", value: data.opening_cash_minor, kind: "total" },
                        ...activities.map((a) => ({ label: SHORT[a.key] ?? a.label, value: a.net_minor, kind: "delta" as const })),
                        { label: "Closing", value: data.closing_cash_minor, kind: "total" },
                      ]}
                    />
                    <div className="mt-1 flex flex-wrap gap-x-4 gap-y-1 text-xs text-ink-3">
                      <span className="flex items-center gap-1.5"><span className="h-2 w-2 rounded-[2px] bg-ink-2" aria-hidden="true" />Cash balance</span>
                      <span className="flex items-center gap-1.5"><span className="h-2 w-2 rounded-[2px] bg-pos" aria-hidden="true" />Net inflow (+)</span>
                      <span className="flex items-center gap-1.5"><span className="h-2 w-2 rounded-[2px] bg-neg" aria-hidden="true" />Net outflow (−)</span>
                    </div>
                  </div>
                </Card>

                <Card data-print-flat className="overflow-hidden">
                  <CardHeader title="Statement of cash flows" description="Each line is the account on the other side of a cash or bank entry."
                    className="print:hidden"
                    action={lineCount > 0 ? (
                      <Button size="sm" variant="ghost" onClick={() => setCollapsed(allCollapsed ? new Set() : new Set(activities.map((a) => a.key)))}>
                        {allCollapsed ? "Expand all" : "Collapse all"}
                      </Button>
                    ) : undefined} />
                  <StatementTable caption={`Statement of cash flows, ${fmtPeriod(period)}`} minWidth={640}>
                    <thead>
                      <tr><ColHead>Particulars</ColHead><ColHead num>Inflow</ColHead><ColHead num>Outflow</ColHead><ColHead num>Net (₹)</ColHead></tr>
                    </thead>
                    <tbody>
                      <SumRow kind="derived" label="Opening cash and bank balance" hint={`close of ${fmtDate(addDays(period.from, -1))}`}>
                        <Num /><Num /><Num><Amount value={data.opening_cash_minor} /></Num>
                      </SumRow>
                    </tbody>
                    {activities.map((activity) => {
                      const open = !collapsed.has(activity.key);
                      const has = activity.lines.length > 0;
                      return (
                        <tbody key={activity.key}>
                          <tr data-print-heading className="border-b border-line bg-surface-2/50 font-medium text-ink">
                            <th scope="row" className="px-3 py-2 pl-5 text-left [font-weight:inherit]">
                              {has ? (
                                <button type="button" onClick={() => toggle(activity.key)} aria-expanded={open}
                                  className="-ml-1.5 inline-flex items-center gap-1.5 rounded-[6px] px-1.5 py-0.5 text-left hover:bg-surface-3">
                                  <ChevronRight className={cn("h-3.5 w-3.5 shrink-0 text-ink-3 transition-transform print:hidden", open && "rotate-90")} aria-hidden="true" />
                                  {activity.label}
                                  <span className="text-xs font-normal text-ink-3 print:hidden">{activity.lines.length} {activity.lines.length === 1 ? "line" : "lines"}</span>
                                </button>
                              ) : (
                                <span className="pl-5">{activity.label} <span className="ml-1 text-xs font-normal text-ink-3">no cash movements</span></span>
                              )}
                            </th>
                            <Num><Amount value={activity.inflow_minor} dashZero /></Num>
                            <Num><Amount value={activity.outflow_minor} dashZero /></Num>
                            <Num><Amount value={activity.net_minor} dashZero={!has} /></Num>
                          </tr>
                          {/* Collapsed lines stay in the document so a printed statement is always complete. */}
                          {activity.lines.map((line) => (
                            <LineRow key={line.account_id} code={line.code} name={line.name} className={open ? undefined : "hidden print:table-row"}
                              href={ledgerHref(line.account_id, period, entity.entityId)}>
                              <Num className="text-ink-2"><Amount value={line.inflow_minor} dashZero /></Num>
                              <Num className="text-ink-2"><Amount value={line.outflow_minor} dashZero /></Num>
                              <Num><Amount value={line.net_minor} /></Num>
                            </LineRow>
                          ))}
                        </tbody>
                      );
                    })}
                    <tbody>
                      <SumRow kind="derived" label={data.net_change_minor < 0 ? "Net decrease in cash" : "Net increase in cash"}>
                        <Num /><Num /><Num><Amount value={data.net_change_minor} /></Num>
                      </SumRow>
                    </tbody>
                    <tfoot>
                      <SumRow kind="total" label="Closing cash and bank balance" hint={`close of ${fmtDate(period.to)}`}>
                        <Num /><Num /><Num><Amount value={data.closing_cash_minor} symbol /></Num>
                      </SumRow>
                    </tfoot>
                  </StatementTable>
                </Card>

                <p className="text-xs text-ink-3">
                  Activities follow each account&apos;s cash-flow category, which you can change in the chart of accounts. Transfers between your own cash and bank accounts cancel out and are not shown.
                </p>
              </div>
            )}
          </DataState>
        </>
      )}
    </ReportPage>
  );
}
