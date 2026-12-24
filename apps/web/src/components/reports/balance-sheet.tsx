"use client";

import { Info, Landmark } from "lucide-react";
import type { ReactNode } from "react";
import { Card, EmptyState } from "@/components/ui/card";
import { DataState } from "@/components/ui/table";
import { Tooltip } from "@/components/ui/tooltip";
import { cn } from "@/lib/cn";
import { fmtDate, fyLabel, inr } from "@/lib/format";
import { AsOfControl, ButtonLink, EntityControl } from "./controls";
import { IntegrityStrip } from "./integrity";
import { ledgerHref, useAsOfParam, useEntityParam, yearToDate } from "./params";
import { ReportPage } from "./report-shell";
import { Amount, ColHead, LineRow, Num, SectionRow, StatementSkeleton, StatementTable, SumRow } from "./statement";
import type { BalanceGroupKey, BalanceSheet } from "./types";
import { useReport } from "./use-report";

const GROUP_LABEL: Record<BalanceGroupKey, string> = {
  non_current_assets: "Non-current assets",
  current_assets: "Current assets",
  equity: "Equity",
  non_current_liabilities: "Non-current liabilities",
  current_liabilities: "Current liabilities",
};

function Group({ sheet, group, href }: { sheet: BalanceSheet; group: BalanceGroupKey; href: (accountId: string) => string }) {
  const lines = sheet.groups[group];
  const label = GROUP_LABEL[group];
  if (lines.length === 0) {
    return (
      <tbody>
        <tr className="border-b border-line/60 text-ink-3">
          <th scope="row" className="px-3 py-2 pl-5 text-left font-normal">{label}</th>
          <Num><Amount value={0} dashZero /></Num>
        </tr>
      </tbody>
    );
  }
  return (
    <tbody>
      <SectionRow label={label} cols={2} />
      {lines.map((line) => (
        <LineRow key={line.account_id ?? line.name} code={line.account_id ? line.code : ""} name={line.name}
          href={line.account_id ? href(line.account_id) : null}
          hint={line.account_id ? undefined : (
            <Tooltip content="Income less expenses that have not yet been closed into retained earnings. Closing the financial year moves this figure there.">
              <button type="button" aria-label="About current period earnings" className="inline-flex translate-y-0.5 rounded-full text-ink-3 hover:text-ink print:hidden"><Info className="h-3.5 w-3.5" /></button>
            </Tooltip>
          )}>
          <Num><Amount value={line.amount_minor} /></Num>
        </LineRow>
      ))}
      <SumRow kind="subtotal" label={`Total ${label.toLowerCase()}`}>
        <Num><Amount value={sheet.totals[group]} /></Num>
      </SumRow>
    </tbody>
  );
}

/** One side of the sheet. The grand total sits in the card's footer so both sides end on the same line. */
function Side({ title, caption, total, totalLabel, children }: { title: string; caption: string; total: number; totalLabel: string; children: ReactNode }) {
  return (
    <Card data-print-flat data-print-keep className="flex flex-col overflow-hidden">
      <div className="flex-1">
        <StatementTable caption={caption} minWidth={340}>
          <thead>
            <tr><ColHead>{title}</ColHead><ColHead num>Amount (₹)</ColHead></tr>
          </thead>
          {children}
        </StatementTable>
      </div>
      <div className="flex items-baseline justify-between gap-4 border-t-2 border-ink/70 bg-surface-2/60 px-5 py-2.5 text-[14px] font-semibold text-ink">
        <span>{totalLabel}</span>
        <span className="border-b-[3px] border-double border-ink/70 pb-0.5"><Amount value={total} symbol /></span>
      </div>
    </Card>
  );
}

export function BalanceSheetReport() {
  const asOfState = useAsOfParam();
  const entity = useEntityParam();
  const { asOf } = asOfState;
  const report = useReport<BalanceSheet>("balance-sheet", { as_of: asOf, entity_id: entity.entityId });
  const sheet = report.data;
  const empty = !sheet || Object.values(sheet.groups).every((lines) => lines.length === 0);
  const drill = yearToDate(asOf);
  const href = (accountId: string) => ledgerHref(accountId, drill, entity.entityId);
  const when = fmtDate(asOf);

  return (
    <ReportPage
      report="balance-sheet"
      description="What the business owns, what it owes, and the owners' stake on a single date. The two sides must always agree."
      periodLabel={`As of ${when}`}
      entityName={entity.entity?.name}
      printable={!empty && !report.isPlaceholderData}
      filters={<><AsOfControl state={asOfState} /><EntityControl state={entity} /></>}
    >
      {sheet && !empty && (
        <IntegrityStrip
          ok={sheet.checks.balanced}
          title="Balanced"
          detail="assets = liabilities + equity"
          failTitle="The balance sheet does not balance"
          difference={sheet.checks.difference_minor}
          facts={[
            { label: "Assets", value: inr(sheet.total_assets_minor) },
            { label: "Liabilities", value: inr(sheet.total_liabilities_minor) },
            { label: "Equity", value: inr(sheet.total_equity_minor) },
          ]}
        />
      )}

      <DataState
        loading={report.isPending}
        error={report.error}
        onRetry={() => void report.refetch()}
        skeleton={<div className="grid gap-4 lg:grid-cols-2"><Card><StatementSkeleton rows={7} /></Card><Card><StatementSkeleton rows={7} /></Card></div>}
        empty={empty}
        emptyState={
          <Card>
            <EmptyState icon={<Landmark className="h-5 w-5" />} title={`No balances as of ${when}`}
              description="The balance sheet fills in as entries are posted. Opening balances can be brought in from Periods & close."
              action={<ButtonLink href="/ledger">Open the Journal</ButtonLink>} />
          </Card>
        }
      >
        {sheet && (
          <div className={cn("grid items-stretch gap-4 transition-opacity lg:grid-cols-2", report.isPlaceholderData && "opacity-50")} aria-busy={report.isPlaceholderData}>
            <Side title="Assets" caption={`Assets as of ${when}`} total={sheet.total_assets_minor} totalLabel="Total assets">
              <Group sheet={sheet} group="non_current_assets" href={href} />
              <Group sheet={sheet} group="current_assets" href={href} />
            </Side>
            {/* The API returns liabilities and equity totals separately; their sum is the only figure added here. */}
            <Side title="Equity and liabilities" caption={`Equity and liabilities as of ${when}`}
              total={sheet.total_equity_and_liabilities_minor} totalLabel="Total equity and liabilities">
              <Group sheet={sheet} group="equity" href={href} />
              <Group sheet={sheet} group="non_current_liabilities" href={href} />
              <Group sheet={sheet} group="current_liabilities" href={href} />
              <tbody>
                <SumRow kind="derived" label="Total liabilities">
                  <Num><Amount value={sheet.total_liabilities_minor} /></Num>
                </SumRow>
              </tbody>
            </Side>
          </div>
        )}
      </DataState>

      {sheet && !empty && (
        <p className="text-xs text-ink-3 print:hidden">
          Select an account to open its ledger for {fyLabel(asOf)} up to {when}. Contra accounts such as accumulated depreciation appear in brackets.
        </p>
      )}
    </ReportPage>
  );
}
