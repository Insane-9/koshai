"use client";

import { Telescope } from "lucide-react";
import { Badge, Callout, Card, CardHeader, EmptyState } from "@/components/ui/card";
import { Select } from "@/components/ui/input";
import { StatCard } from "@/components/ui/page";
import { Dashboard } from "@/components/dashboard/dashboard";
import type { DashboardWidget } from "@/components/dashboard/grid";
import { DataState } from "@/components/ui/table";
import { cn } from "@/lib/cn";
import { fmtDate, fmtMonth, inr, inrCompact } from "@/lib/format";
import { AsOfControl, Control, EntityControl } from "./controls";
import { useAsOfParam, useEntityParam, useQueryState } from "./params";
import { ReportPage } from "./report-shell";
import { Amount, ColHead, Num, StatementSkeleton, StatementTable, SumRow } from "./statement";
import type { Burn, Forecast } from "./types";
import { useReport } from "./use-report";

const HORIZONS = [6, 12, 18, 24];

export function ForecastReport() {
  const asOfState = useAsOfParam();
  const entity = useEntityParam();
  const { params, set } = useQueryState();
  const rawMonths = Number(params.get("months"));
  const months = HORIZONS.includes(rawMonths) ? rawMonths : 12;
  const query = { as_of: asOfState.asOf, entity_id: entity.entityId };
  const burn = useReport<Burn>("burn", query);
  const forecast = useReport<Forecast>("forecast", { ...query, months });
  const b = burn.data;
  const f = forecast.data;
  const stale = forecast.isPlaceholderData || burn.isPlaceholderData;
  const rows = f?.months ?? [];
  const runway = !b || b.runway_status === "nothing_recorded" ? "—" : b.runway_status === "not_burning_cash" ? "Not burning" : b.runway_status === "out_of_cash" ? "Out of cash" : `${b.runway_months} mo`;

  return (
    <ReportPage
      report="forecast"
      description="How fast cash is being spent, how long it lasts, and a rolling projection built from the trailing average of your actuals plus known future items."
      periodLabel={`As of ${fmtDate(asOfState.asOf)} · next ${months} months`}
      entityName={entity.entity?.name}
      printable={rows.length > 0 && !stale}
      filters={
        <>
          <AsOfControl state={asOfState} />
          <Control label="Horizon">
            {(id) => (
              <Select id={id} value={months} onChange={(e) => set({ months: e.target.value === "12" ? null : e.target.value })} className="w-36">
                {HORIZONS.map((h) => <option key={h} value={h}>{h} months</option>)}
              </Select>
            )}
          </Control>
          <EntityControl state={entity} />
        </>
      }
    >
      {burn.error ? (
        <Callout tone="warn" title="Burn and runway could not be loaded">{burn.error instanceof Error ? burn.error.message : "Try again."}</Callout>
      ) : (
        <div className={cn(stale && "opacity-50")} data-print-keep>
          <Dashboard id="forecast" name="Forecast summary" widgets={[
            { id: "cash", title: "Cash and bank", aliases: ["cash", "bank balance"], size: "quarter", render: ({ title }) => <StatCard label={title} value={<span title={inr(b?.cash_minor)}>{b ? inrCompact(b.cash_minor) : "—"}</span>} hint={`as of ${fmtDate(asOfState.asOf)}`} /> },
            { id: "gross-burn", title: "Gross burn / month", aliases: ["gross burn"], size: "quarter", render: ({ title }) => <StatCard label={title} value={<span title={inr(b?.gross_burn_minor)}>{b ? inrCompact(b.gross_burn_minor) : "—"}</span>} hint="average cash paid out" /> },
            { id: "net-burn", title: "Net burn / month", aliases: ["net burn", "burn"], size: "quarter", render: ({ title }) => <StatCard label={title} value={<span title={inr(b?.net_burn_minor)}>{b ? inrCompact(b.net_burn_minor) : "—"}</span>} hint="after cash received" /> },
            { id: "runway", title: "Runway", aliases: ["months left"], size: "quarter", render: ({ title }) => <StatCard label={title} value={<span className={cn(b?.runway_status === "out_of_cash" && "text-neg")}>{runway}</span>} hint={b?.runway_status === "nothing_recorded" ? "Nothing recorded yet" : b ? `${b.method.window_months}-month average${b.method.partial_month ? ", month to date" : ""}` : undefined} /> },
          ] satisfies DashboardWidget[]} />
        </div>
      )}

      {f && f.cash_out_month && (
        <Callout tone="neg" title={`Cash runs out in ${fmtMonth(f.cash_out_month)} on this projection`}>
          At the current pace the balance turns negative {f.months_until_cash_out === 0 ? "this month" : `in ${f.months_until_cash_out} ${f.months_until_cash_out === 1 ? "month" : "months"}`}. Financing is never forecast; add a committed round as a known item.
        </Callout>
      )}

      <Card data-print-flat className="overflow-hidden">
        <CardHeader title={<span className="flex flex-wrap items-center gap-2">Projection <Badge tone="warn">Estimate — not ledger data</Badge></span>}
          description={f ? `${f.assumptions.method}. Baseline: ${f.assumptions.baseline_window_months} month${f.assumptions.baseline_window_months === 1 ? "" : "s"} of actuals.` : undefined} />
        <DataState
          loading={forecast.isPending}
          error={forecast.error}
          onRetry={() => void forecast.refetch()}
          skeleton={<StatementSkeleton />}
          empty={rows.length === 0}
          emptyState={<EmptyState icon={<Telescope className="h-5 w-5" />} title="Nothing to project yet" description="The forecast needs at least some posted income or expenses to average." />}
        >
          {f && (
            <div className={cn("transition-opacity", stale && "opacity-50")} aria-busy={stale}>
              <StatementTable caption={`Forecast for the next ${months} months`} minWidth={820}>
                <thead>
                  <tr><ColHead>Month</ColHead><ColHead num>Revenue</ColHead><ColHead num>Expenses</ColHead><ColHead num>Net profit</ColHead><ColHead num>Net cash flow</ColHead><ColHead num>Closing cash</ColHead></tr>
                </thead>
                <tbody>
                  {rows.map((m) => (
                    <tr key={m.month} className={cn("border-b border-line/60", m.closing_cash_minor < 0 && "bg-neg-soft/40")}>
                      <th scope="row" className="whitespace-nowrap px-3 py-2 pl-5 text-left font-normal text-ink">{fmtMonth(m.month)}</th>
                      <Num><Amount value={m.revenue_minor} dashZero /></Num>
                      <Num><Amount value={m.total_expense_minor} dashZero /></Num>
                      <Num><Amount value={m.net_profit_minor} /></Num>
                      <Num><Amount value={m.net_cash_flow_minor} /></Num>
                      <Num className="font-medium"><Amount value={m.closing_cash_minor} /></Num>
                    </tr>
                  ))}
                </tbody>
                <tfoot>
                  <SumRow kind="total" label={`${months}-month total`}>
                    <Num><Amount value={f.totals.revenue_minor} /></Num>
                    <Num><Amount value={f.totals.total_expense_minor} /></Num>
                    <Num><Amount value={f.totals.net_profit_minor} /></Num>
                    <Num><Amount value={f.totals.net_cash_flow_minor} /></Num>
                    <Num><Amount value={f.closing_cash_minor} symbol /></Num>
                  </SumRow>
                </tfoot>
              </StatementTable>
            </div>
          )}
        </DataState>
      </Card>

      {f && rows.length > 0 && (
        <Card data-print-flat data-print-keep className="p-5">
          <h2 className="text-[15px] font-semibold tracking-tight text-ink">Assumptions</h2>
          {f.assumptions.insufficient_history && <p className="mt-1 text-[13px] text-warn">There is less than one complete month of history, so the baseline is thin. Treat these figures with care.</p>}
          <ul className="mt-2 list-disc space-y-1 pl-5 text-[13px] leading-relaxed text-ink-2">
            {f.assumptions.rules.map((rule) => <li key={rule}>{rule}</li>)}
          </ul>
          {f.assumptions.known_items.length > 0 && (
            <>
              <h3 className="mt-4 text-[13px] font-semibold text-ink">Known items included</h3>
              <ul className="mt-1 divide-y divide-line/70 text-[13px]">
                {f.assumptions.known_items.map((item) => (
                  <li key={item.id} className="flex flex-wrap items-baseline justify-between gap-x-4 py-1.5">
                    <span className="text-ink">{item.name} <span className="text-xs capitalize text-ink-3">{item.kind.replace(/_/g, " ")} · {item.recurrence} from {fmtMonth(item.start_month)}</span></span>
                    <span className="num whitespace-nowrap text-ink">{inr(item.amount_minor)}</span>
                  </li>
                ))}
              </ul>
            </>
          )}
        </Card>
      )}
    </ReportPage>
  );
}
