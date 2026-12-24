"use client";

import { BookOpenText, Scale } from "lucide-react";
import { Card, EmptyState } from "@/components/ui/card";
import { Segmented } from "@/components/ui/overlay";
import { DataState } from "@/components/ui/table";
import { ACCOUNT_TYPE_LABEL, ACCOUNT_TYPES } from "@/lib/accounts";
import { cn } from "@/lib/cn";
import { fmtDate, fyLabel, inr } from "@/lib/format";
import { AsOfControl, ButtonLink, ControlGroup, EntityControl } from "./controls";
import { ExportButton } from "./export-button";
import { IntegrityStrip } from "./integrity";
import { ledgerHref, useAsOfParam, useEntityParam, useQueryState, yearToDate } from "./params";
import { ReportPage } from "./report-shell";
import { Amount, ColHead, LineRow, Num, SectionRow, StatementSkeleton, StatementTable, SumRow } from "./statement";
import type { TrialBalance } from "./types";
import { useReport } from "./use-report";

type View = "balances" | "movements";

export function TrialBalanceReport() {
  const asOfState = useAsOfParam();
  const entity = useEntityParam();
  const { params, set } = useQueryState();
  const view: View = params.get("view") === "movements" ? "movements" : "balances";
  const { asOf } = asOfState;

  const report = useReport<TrialBalance>("trial-balance", { as_of: asOf, entity_id: entity.entityId });
  const data = report.data;
  const rows = data?.rows ?? [];
  const groups = ACCOUNT_TYPES
    .map((type) => ({ type, label: ACCOUNT_TYPE_LABEL[type], rows: rows.filter((r) => r.type === type) }))
    .filter((g) => g.rows.length > 0);
  const cols = view === "movements" ? 5 : 3;
  const drill = yearToDate(asOf);

  return (
    <ReportPage
      report="trial-balance"
      description="Closing balance of every account with activity, grouped by type. If the two columns agree, every entry behind them was posted in balance."
      periodLabel={`As of ${fmtDate(asOf)}`}
      entityName={entity.entity?.name}
      printable={rows.length > 0 && !report.isPlaceholderData}
      actions={<ExportButton path="trial-balance.csv" query={{ as_of: asOf, entity_id: entity.entityId }} filename={`trial-balance-${asOf}.csv`} disabled={rows.length === 0} />}
      filters={
        <>
          <AsOfControl state={asOfState} />
          <EntityControl state={entity} />
          <ControlGroup label="Columns">
            <Segmented<View> value={view} onChange={(next) => set({ view: next === "balances" ? null : next })}
              options={[{ value: "balances", label: "Closing balances" }, { value: "movements", label: "With movements" }]} />
          </ControlGroup>
        </>
      }
    >
      {data && rows.length > 0 && (
        <IntegrityStrip
          ok={data.checks.balanced}
          title="Balanced"
          detail="total debits equal total credits"
          failTitle="The trial balance does not balance"
          difference={data.checks.difference_minor}
          facts={[
            { label: "Debits", value: inr(data.total_debit_minor) },
            { label: "Credits", value: inr(data.total_credit_minor) },
          ]}
        />
      )}

      <Card data-print-flat className="overflow-hidden">
        <DataState
          loading={report.isPending}
          error={report.error}
          onRetry={() => void report.refetch()}
          skeleton={<StatementSkeleton />}
          empty={rows.length === 0}
          emptyState={
            <EmptyState icon={<Scale className="h-5 w-5" />} title={`Nothing posted up to ${fmtDate(asOf)}`}
              description="The trial balance lists accounts once they have entries. Pick a later date, or post your first entry from the Journal."
              action={<ButtonLink href="/ledger" icon={<BookOpenText className="h-4 w-4" />}>Open the Journal</ButtonLink>} />
          }
        >
          <div className={cn("transition-opacity", report.isPlaceholderData && "opacity-50")} aria-busy={report.isPlaceholderData}>
            <StatementTable caption={`Trial balance as of ${fmtDate(asOf)}`} minWidth={view === "movements" ? 860 : 560}>
              <thead>
                <tr>
                  <ColHead>Account</ColHead>
                  {view === "movements" && <><ColHead num>Debits to date</ColHead><ColHead num>Credits to date</ColHead></>}
                  <ColHead num>{view === "movements" ? "Closing debit" : "Debit"}</ColHead>
                  <ColHead num>{view === "movements" ? "Closing credit" : "Credit"}</ColHead>
                </tr>
              </thead>
              {groups.map((group) => (
                <tbody key={group.type}>
                  <SectionRow label={group.label} cols={cols} note={`${group.rows.length} ${group.rows.length === 1 ? "account" : "accounts"}`} />
                  {group.rows.map((row) => (
                    <LineRow key={row.account_id} code={row.code} name={row.name} href={ledgerHref(row.account_id, drill, entity.entityId)}>
                      {view === "movements" && (
                        <>
                          <Num className="text-ink-2"><Amount value={row.turnover_debit_minor} dashZero /></Num>
                          <Num className="text-ink-2"><Amount value={row.turnover_credit_minor} dashZero /></Num>
                        </>
                      )}
                      <Num><Amount value={row.debit_minor} dashZero /></Num>
                      <Num><Amount value={row.credit_minor} dashZero /></Num>
                    </LineRow>
                  ))}
                  <SumRow kind="subtotal" label={`Total ${group.label.toLowerCase()}`}>
                    {view === "movements" && (
                      <>
                        <Num><Amount value={data?.subtotals[group.type]?.turnover_debit_minor ?? 0} /></Num>
                        <Num><Amount value={data?.subtotals[group.type]?.turnover_credit_minor ?? 0} /></Num>
                      </>
                    )}
                    <Num><Amount value={data?.subtotals[group.type]?.debit_minor ?? 0} dashZero /></Num>
                    <Num><Amount value={data?.subtotals[group.type]?.credit_minor ?? 0} dashZero /></Num>
                  </SumRow>
                </tbody>
              ))}
              {data && (
                <tfoot>
                  <SumRow kind="total" label="Total">
                    {view === "movements" && <><Num /><Num /></>}
                    <Num><Amount value={data.total_debit_minor} symbol /></Num>
                    <Num><Amount value={data.total_credit_minor} symbol /></Num>
                  </SumRow>
                </tfoot>
              )}
            </StatementTable>
          </div>
        </DataState>
      </Card>

      {rows.length > 0 && (
        <p className="text-xs text-ink-3 print:hidden">
          Select an account to open its ledger for {fyLabel(asOf)} up to {fmtDate(asOf)}. Accounts with no entries are not listed.
        </p>
      )}
    </ReportPage>
  );
}
