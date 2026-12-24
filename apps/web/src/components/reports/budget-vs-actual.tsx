"use client";

import { Target } from "lucide-react";
import { Badge, Card, EmptyState } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Segmented } from "@/components/ui/overlay";
import { DataState } from "@/components/ui/table";
import { cn } from "@/lib/cn";
import { bps, fmtDate, fmtMonth, todayIST } from "@/lib/format";
import { Control, ControlGroup, EntityControl } from "./controls";
import { ledgerHref, useEntityParam, useQueryState } from "./params";
import { monthEnd } from "./periods";
import { ReportPage } from "./report-shell";
import { Amount, ColHead, LineRow, Num, SectionRow, StatementSkeleton, StatementTable, SumRow } from "./statement";
import type { BudgetAccountRow, BudgetCenterRow, BudgetVsActual, VarianceCell, VariancePair } from "./types";
import { useReport } from "./use-report";

type GroupBy = "account" | "cost_center";
const COLS = 9;

/** Budget, actual and variance exactly as the API computed them; the status word carries the meaning, the colour only helps. */
function Cells({ cell }: { cell: VarianceCell }) {
  const tone = cell.status === "favourable" ? "text-pos" : cell.status === "unfavourable" ? "text-neg" : "text-ink-3";
  return (
    <>
      <Num className="text-ink-2"><Amount value={cell.budget_minor} dashZero /></Num>
      <Num><Amount value={cell.actual_minor} dashZero /></Num>
      <Num className={tone}><Amount value={cell.variance_minor} dashZero className={tone} /></Num>
      <Num className={cn("text-xs", tone)}>{cell.variance_bps === null ? "—" : bps(cell.variance_bps)}</Num>
    </>
  );
}
const Pair = ({ pair }: { pair: VariancePair }) => <><Cells cell={pair.month} /><Cells cell={pair.ytd} /></>;
const statusBadge = (cell: VarianceCell) => cell.status === "on_budget" ? null
  : <Badge tone={cell.status === "favourable" ? "pos" : "neg"}>{cell.status === "favourable" ? "Favourable" : "Unfavourable"}</Badge>;

export function BudgetVsActualReport() {
  const entity = useEntityParam();
  const { params, set } = useQueryState();
  const today = todayIST();
  const rawMonth = params.get("month") ?? "";
  const month = /^\d{4}-(0[1-9]|1[0-2])$/.test(rawMonth) ? rawMonth : today.slice(0, 7);
  const groupBy: GroupBy = params.get("group") === "cost_center" ? "cost_center" : "account";
  const report = useReport<BudgetVsActual>("budget-vs-actual", { month: `${month}-01`, group_by: groupBy, entity_id: entity.entityId });
  const data = report.data && report.data.group_by === groupBy ? report.data : undefined;
  const rows = data?.rows ?? [];
  const stale = report.isPlaceholderData;
  const drill = data ? { from: data.ytd_from, to: data.ytd_to } : { from: `${month}-01`, to: monthEnd(`${month}-01`) };
  const accountRows = (type: "income" | "expense") => (rows as BudgetAccountRow[]).filter((r) => r.type === type);

  return (
    <ReportPage
      report="budget-vs-actual"
      description="Actual income and expenses against the budget for one month and for the financial year up to it. Variance is actual minus budget."
      periodLabel={data ? `${fmtMonth(`${month}-01`)} · ${data.fiscal_year.label} to ${fmtDate(data.ytd_to)}` : fmtMonth(`${month}-01`)}
      entityName={entity.entity?.name}
      printable={rows.length > 0 && !stale}
      filters={
        <>
          <Control label="Month">
            {(id) => <Input id={id} type="month" value={month} className="num w-44" onChange={(e) => { if (e.target.value) set({ month: e.target.value === today.slice(0, 7) ? null : e.target.value }); }} />}
          </Control>
          <ControlGroup label="Group by">
            <Segmented<GroupBy> value={groupBy} onChange={(next) => set({ group: next === "account" ? null : next })}
              options={[{ value: "account", label: "Account" }, { value: "cost_center", label: "Cost centre" }]} />
          </ControlGroup>
          <EntityControl state={entity} />
        </>
      }
    >
      <Card data-print-flat className="overflow-hidden">
        <DataState
          loading={report.isPending || (!data && report.isFetching)}
          error={report.error}
          onRetry={() => void report.refetch()}
          skeleton={<StatementSkeleton />}
          empty={rows.length === 0}
          emptyState={
            <EmptyState icon={<Target className="h-5 w-5" />} title="Nothing budgeted or spent yet"
              description={`No budget and no income or expense entries exist for the financial year up to ${fmtMonth(`${month}-01`)}. Set budgets to see how actuals compare.`} />
          }
        >
          {data && (
            <div className={cn("transition-opacity", stale && "opacity-50")} aria-busy={stale}>
              <StatementTable caption={`Budget versus actual, ${fmtMonth(`${month}-01`)}`} minWidth={1040}>
                <thead>
                  <tr>
                    <th rowSpan={2} scope="col" className="border-b border-line px-3 py-2 pl-5 text-left align-bottom text-[11.5px] font-semibold uppercase tracking-wider text-ink-3">{groupBy === "account" ? "Account" : "Cost centre"}</th>
                    <th colSpan={4} scope="colgroup" className="border-b border-l border-line px-3 py-1.5 text-center text-[11.5px] font-semibold uppercase tracking-wider text-ink-2">{fmtMonth(`${month}-01`)}</th>
                    <th colSpan={4} scope="colgroup" className="border-b border-l border-line px-3 py-1.5 text-center text-[11.5px] font-semibold uppercase tracking-wider text-ink-2">Year to date</th>
                  </tr>
                  <tr>
                    {[0, 1].map((i) => <ColHeads key={i} />)}
                  </tr>
                </thead>
                {groupBy === "account" ? (["income", "expense"] as const).map((type) => accountRows(type).length > 0 && (
                  <tbody key={type}>
                    <SectionRow label={type === "income" ? "Income" : "Expenses"} cols={COLS} />
                    {accountRows(type).map((row) => (
                      <LineRow key={row.account_id} code={row.code} name={row.name} href={ledgerHref(row.account_id, drill, entity.entityId)} hint={statusBadge(row.ytd)}>
                        <Pair pair={row} />
                      </LineRow>
                    ))}
                    <SumRow kind="subtotal" label={type === "income" ? "Total income" : "Total expenses"}><Pair pair={data.totals[type]} /></SumRow>
                  </tbody>
                )) : (
                  <tbody>
                    {(rows as BudgetCenterRow[]).map((row) => (
                      <LineRow key={row.cost_center_id ?? "none"} code={row.code ?? ""} name={row.name} hint={<>{row.kind && <span className="mr-2 capitalize">{row.kind.replace(/_/g, " ")}</span>}{statusBadge(row.net.ytd)}</>}>
                        <Pair pair={row.net} />
                      </LineRow>
                    ))}
                  </tbody>
                )}
                <tfoot>
                  <SumRow kind="total" label="Net result" hint={groupBy === "cost_center" ? "income less expenses" : undefined}><Pair pair={data.totals.net} /></SumRow>
                </tfoot>
              </StatementTable>
            </div>
          )}
        </DataState>
      </Card>
      {data && rows.length > 0 && (
        <p className="text-xs text-ink-3">
          Favourable means income or net result above budget, or expenses below it. {data.method.variance_bps ? "Variance % is variance ÷ budget; blank when nothing was budgeted. " : ""}
          Closing entries are excluded.{groupBy === "cost_center" && " Cost-centre rows show the net result (income less expenses)."}
        </p>
      )}
    </ReportPage>
  );
}

function ColHeads() {
  return <><ColHead num className="border-l border-line">Budget</ColHead><ColHead num>Actual</ColHead><ColHead num>Variance</ColHead><ColHead num>%</ColHead></>;
}
