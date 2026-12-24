"use client";

import { ListTree, Scale } from "lucide-react";
import { Badge, Callout, Card, EmptyState } from "@/components/ui/card";
import { DataState } from "@/components/ui/table";
import { cn } from "@/lib/cn";
import { fmtDate, inr } from "@/lib/format";
import { SCHEDULE_III_BALANCE_SHEET, UNMAPPED_HEAD, type ScheduleGroup } from "@/lib/schedule-iii";
import { AsOfControl, ButtonLink, EntityControl } from "./controls";
import { IntegrityStrip } from "./integrity";
import { useAsOfParam, useEntityParam } from "./params";
import { ReportPage } from "./report-shell";
import { Amount, ColHead, LineRow, Num, SectionRow, StatementSkeleton, StatementTable, sumMinor, SumRow } from "./statement";
import type { ScheduleHead, ScheduleIII } from "./types";
import { useReport } from "./use-report";

interface Grouped { label: string; heads: ScheduleHead[]; standard: boolean }

/** Put the API's heads in the Act's order. Heads that are not on the Act's list for this side keep their own group, so nothing is hidden. */
function arrange(heads: ScheduleHead[], groups: ScheduleGroup[]): Grouped[] {
  const norm = (value: string) => value.trim().toLowerCase();
  const remaining = new Map(heads.map((h) => [norm(h.head), h]));
  const out: Grouped[] = [];
  for (const group of groups) {
    const found: ScheduleHead[] = [];
    for (const name of group.heads) {
      const hit = remaining.get(norm(name));
      if (hit) { found.push(hit); remaining.delete(norm(name)); }
    }
    if (found.length > 0) out.push({ label: group.label, heads: found, standard: true });
  }
  if (remaining.size > 0) out.push({ label: "Other heads", heads: [...remaining.values()], standard: false });
  return out;
}

const total = (heads: ScheduleHead[]) => sumMinor(heads.map((h) => h.amount_minor));
const accountsHref = (head: string) => (head === UNMAPPED_HEAD ? "/ledger/accounts" : `/ledger/accounts?q=${encodeURIComponent(head)}`);

function Part({ numeral, title, groups }: { numeral: string; title: string; groups: Grouped[] }) {
  return (
    <>
      <tbody>
        <tr data-print-heading className="border-b border-line bg-surface-2/80">
          <th scope="colgroup" colSpan={2} className="px-3 py-2 pl-5 text-left text-[13.5px] font-semibold text-ink">
            <span className="num mr-3 inline-block w-5 text-ink-3">{numeral}</span>{title}
          </th>
        </tr>
      </tbody>
      {groups.map((group, index) => (
        <tbody key={group.label}>
          <SectionRow cols={2} label={<><span className="num mr-2 text-ink-3">({index + 1})</span>{group.label}</>}
            note={group.standard ? undefined : "not on the Schedule III list for this side"} />
          {group.heads.map((head) => (
            <LineRow key={head.head} code="" href={accountsHref(head.head)}
              name={head.head === UNMAPPED_HEAD ? "Accounts without a Schedule III head" : head.head}
              hint={head.head === UNMAPPED_HEAD ? <Badge tone="warn">Needs mapping</Badge> : undefined}>
              <Num><Amount value={head.amount_minor} /></Num>
            </LineRow>
          ))}
          <SumRow kind="subtotal" label={`Total ${group.label.toLowerCase()}`}>
            <Num><Amount value={total(group.heads)} /></Num>
          </SumRow>
        </tbody>
      ))}
    </>
  );
}

export function ScheduleIIIReport() {
  const asOfState = useAsOfParam();
  const entity = useEntityParam();
  const { asOf } = asOfState;
  const report = useReport<ScheduleIII>("schedule-iii", { as_of: asOf, entity_id: entity.entityId });
  const data = report.data;
  const empty = !data || (data.assets.length === 0 && data.equity_and_liabilities.length === 0);
  const when = fmtDate(asOf);
  // The API returns heads without totals; these sums are the only arithmetic done on this screen.
  const totalAssets = data?.total_assets_minor ?? 0;
  const totalEquityAndLiabilities = data?.total_equity_and_liabilities_minor ?? 0;
  const unmapped = Boolean(data && [...data.assets, ...data.equity_and_liabilities].some((h) => h.head === UNMAPPED_HEAD));

  return (
    <ReportPage
      report="schedule-iii"
      description="The balance sheet regrouped under the line items of Schedule III (Division I) to the Companies Act 2013, using the head mapped to each account."
      periodLabel={`As of ${when}`}
      entityName={entity.entity?.name}
      printable={!empty && !report.isPlaceholderData}
      filters={<><AsOfControl state={asOfState} /><EntityControl state={entity} /></>}
    >
      {data && !empty && (
        <>
          <IntegrityStrip
            ok={data.checks.balanced}
            title="Balanced"
            detail="assets = liabilities + equity"
            failTitle="The balance sheet behind this view does not balance"
            difference={data.checks.difference_minor}
            facts={[
              { label: "Assets", value: inr(totalAssets) },
              { label: "Equity and liabilities", value: inr(totalEquityAndLiabilities) },
            ]}
          />
          <Callout tone="warn" icon={<Scale className="h-4 w-4 text-warn" />}
            title={<span className="flex flex-wrap items-center gap-2">Advisory view <Badge tone="warn">Unverified — confirm with your CA</Badge></span>}>
            {data.note}
          </Callout>
          {unmapped && (
            <Callout tone="info" title="Some accounts have no Schedule III head">
              Their balances are grouped under “Accounts without a Schedule III head”. Open the chart of accounts and set a head on each to place them properly.
            </Callout>
          )}
        </>
      )}

      <Card data-print-flat className="overflow-hidden">
        <DataState
          loading={report.isPending}
          error={report.error}
          onRetry={() => void report.refetch()}
          skeleton={<StatementSkeleton rows={10} />}
          empty={empty}
          emptyState={
            <EmptyState icon={<ListTree className="h-5 w-5" />} title={`No balances as of ${when}`}
              description="This view regroups the balance sheet, so it fills in as entries are posted."
              action={<ButtonLink href="/ledger">Open the Journal</ButtonLink>} />
          }
        >
          {data && (
            <div className={cn("transition-opacity", report.isPlaceholderData && "opacity-50")} aria-busy={report.isPlaceholderData}>
              <StatementTable caption={`Balance sheet as at ${when}, Schedule III grouping`} minWidth={480}>
                <thead>
                  <tr><ColHead>Particulars</ColHead><ColHead num>As at {when} (₹)</ColHead></tr>
                </thead>
                <Part numeral="I." title="Equity and liabilities" groups={arrange(data.equity_and_liabilities, SCHEDULE_III_BALANCE_SHEET.equity_and_liabilities)} />
                <tbody>
                  <SumRow kind="total" label="Total equity and liabilities"><Num><Amount value={totalEquityAndLiabilities} symbol /></Num></SumRow>
                </tbody>
                <Part numeral="II." title="Assets" groups={arrange(data.assets, SCHEDULE_III_BALANCE_SHEET.assets)} />
                <tbody>
                  <SumRow kind="total" label="Total assets"><Num><Amount value={totalAssets} symbol /></Num></SumRow>
                </tbody>
              </StatementTable>
            </div>
          )}
        </DataState>
      </Card>

      {data && !empty && (
        <p className="text-xs text-ink-3 print:hidden">
          Select a head to see the accounts mapped to it. “Reserves and surplus” includes current period earnings that have not yet been closed into retained earnings.
        </p>
      )}
    </ReportPage>
  );
}
