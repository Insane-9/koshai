"use client";

import { Network } from "lucide-react";
import { Fragment, type ReactNode } from "react";
import { Callout, Card, EmptyState } from "@/components/ui/card";
import { DataState } from "@/components/ui/table";
import { cn } from "@/lib/cn";
import { inr, todayIST } from "@/lib/format";
import { EntityControl, PeriodControl } from "./controls";
import { IntegrityStrip } from "./integrity";
import { useEntityParam, usePeriodParam, useQueryState } from "./params";
import { fmtPeriod } from "./periods";
import { ReportPage } from "./report-shell";
import { Amount, ColHead, Num, StatementSkeleton, StatementTable, SumRow } from "./statement";
import type { CenterFigures, CenterNode, CostCenterTree } from "./types";
import { useReport } from "./use-report";

const Figures = ({ figures, direct }: { figures: CenterFigures; direct?: CenterFigures }) => (
  <>
    <Num><Amount value={figures.income_minor} dashZero /></Num>
    <Num><Amount value={figures.expense_minor} dashZero /></Num>
    <Num className="font-medium"><Amount value={figures.net_minor} dashZero /></Num>
    <Num className="text-ink-3">{direct ? <Amount value={direct.net_minor} dashZero /> : null}</Num>
  </>
);

function renderNode(node: CenterNode): ReactNode {
  return (
    <Fragment key={node.id}>
      <tr className="border-b border-line/60 hover:bg-surface-2/60">
        <th scope="row" className="px-3 py-2 pl-5 text-left font-normal">
          <span style={{ paddingLeft: node.depth * 18 }} className={cn("inline-flex flex-wrap items-baseline gap-x-2", node.children.length > 0 && "font-medium", node.status !== "active" && "text-ink-3")}>
            {node.code && <span className="num text-ink-3">{node.code}</span>}
            <span className="text-ink">{node.name}</span>
            <span className="text-xs capitalize text-ink-3">{node.kind.replace(/_/g, " ")}{node.status !== "active" ? ` · ${node.status}` : ""}</span>
          </span>
        </th>
        <Figures figures={node.rollup} direct={node.direct} />
      </tr>
      {node.children.map(renderNode)}
    </Fragment>
  );
}

export function CostCentersReport() {
  const periodState = usePeriodParam();
  const entity = useEntityParam();
  const { params } = useQueryState();
  const { period, error: periodError } = periodState;
  const report = useReport<CostCenterTree>("cost-centers", { date_from: period.from, date_to: period.to, entity_id: entity.entityId }, !periodError);
  const data = report.data;
  const stale = report.isPlaceholderData;
  const empty = !data || (data.tree.length === 0 && data.total.income_minor === 0 && data.total.expense_minor === 0);
  const checks = data?.checks;

  return (
    <ReportPage
      report="cost-centers"
      description="Profit and loss by team, department and location. Each row includes everything beneath it in the org tree; “Direct” is what was tagged to that node itself."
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
          {data && !empty && checks?.ties_to_profit_and_loss !== undefined && (
            <IntegrityStrip
              ok={checks.ties_to_profit_and_loss}
              title="Ties out"
              detail="cost centres + unassigned = net profit on the P&L"
              failTitle="Cost centres do not add up to the profit & loss"
              difference={checks.assigned_plus_unassigned_minor - (checks.profit_and_loss_net_minor ?? 0)}
              facts={[
                { label: "Cost centres", value: inr(checks.assigned_plus_unassigned_minor) },
                { label: "P&L net", value: inr(checks.profit_and_loss_net_minor ?? 0) },
              ]}
            />
          )}
          <Card data-print-flat className="overflow-hidden">
            <DataState
              loading={report.isPending}
              error={report.error}
              onRetry={() => void report.refetch()}
              skeleton={<StatementSkeleton />}
              empty={empty}
              emptyState={
                <EmptyState icon={<Network className="h-5 w-5" />} title="No cost centres with activity"
                  description="Build the org tree under Organisation and tag journal lines with a cost centre to see profit by team." />
              }
            >
              {data && (
                <div className={cn("transition-opacity", stale && "opacity-50")} aria-busy={stale}>
                  <StatementTable caption={`Cost-centre profit and loss, ${fmtPeriod(period)}`} minWidth={760}>
                    <thead>
                      <tr><ColHead>Cost centre</ColHead><ColHead num>Income</ColHead><ColHead num>Expenses</ColHead><ColHead num>Net (roll-up)</ColHead><ColHead num>Direct net</ColHead></tr>
                    </thead>
                    <tbody>
                      {data.tree.map(renderNode)}
                      <tr className="border-b border-line/60 text-ink-2">
                        <th scope="row" className="px-3 py-2 pl-5 text-left font-normal">Not assigned to a cost centre</th>
                        <Figures figures={data.unassigned} />
                      </tr>
                    </tbody>
                    <tfoot>
                      <SumRow kind="total" label="Total"><Figures figures={data.total} /></SumRow>
                    </tfoot>
                  </StatementTable>
                </div>
              )}
            </DataState>
          </Card>
          {data && !empty && <p className="text-xs text-ink-3">Closing entries are excluded. Lines tagged to a cost centre you cannot see are counted under “Not assigned”.</p>}
        </>
      )}
    </ReportPage>
  );
}
