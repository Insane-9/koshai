"use client";

import { useQueryClient } from "@tanstack/react-query";
import { BookOpenText } from "lucide-react";
import { AccountSelect } from "@/components/account-select";
import { EntrySheet } from "@/components/ledger/entry-sheet";
import { Badge, Callout, Card, EmptyState } from "@/components/ui/card";
import { DataState, Pagination } from "@/components/ui/table";
import { ACCOUNT_TYPE_LABEL, useAccounts } from "@/lib/accounts";
import { cn } from "@/lib/cn";
import { fmtDate, titleCase } from "@/lib/format";
import { Control, EntityControl, PeriodControl } from "./controls";
import { ExportButton } from "./export-button";
import { useEntityParam, usePeriodParam, useQueryState } from "./params";
import { addDays, fmtPeriod } from "./periods";
import { ReportPage } from "./report-shell";
import { Amount, Balance, ColHead, Num, StatementSkeleton, StatementTable, SumRow } from "./statement";
import type { GeneralLedger } from "./types";
import { useReport } from "./use-report";

const LIMIT = 100;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export function GeneralLedgerReport() {
  const queryClient = useQueryClient();
  const periodState = usePeriodParam();
  const entity = useEntityParam();
  const { params, set } = useQueryState();
  const accounts = useAccounts();
  const { period, error: periodError } = periodState;

  const rawAccount = params.get("account") ?? "";
  const accountId = UUID.test(rawAccount) ? rawAccount : "";
  const rawOffset = Number(params.get("offset"));
  const offset = Number.isInteger(rawOffset) && rawOffset > 0 ? rawOffset : 0;
  const rawEntry = params.get("entry") ?? "";
  const entryId = UUID.test(rawEntry) ? rawEntry : null;

  const report = useReport<GeneralLedger>(
    "general-ledger",
    { account_id: accountId, date_from: period.from, date_to: period.to, entity_id: entity.entityId, limit: LIMIT, offset },
    Boolean(accountId) && !periodError,
  );
  // Never show one account's lines under another account's name while the next one loads.
  const data = report.data && report.data.account.id === accountId ? report.data : undefined;
  const loading = report.isPending || (Boolean(report.data) && !data && report.isFetching);
  const stale = report.isPlaceholderData;
  const rows = data?.rows ?? [];
  const total = data?.total ?? 0;
  const firstPage = offset === 0;
  const lastPage = offset + rows.length >= total;
  const inactive = Boolean(data && accounts.data && !accounts.data.items.some((a) => a.id === data.account.id));
  const title = data ? `${data.account.code} · ${data.account.name}` : "";

  const openEntry = (id: string | null) => set({ entry: id });

  return (
    <ReportPage
      report="general-ledger"
      description="Every posting to one account, in order, with the balance after each. Open any line to see its voucher and the hash that seals it."
      periodLabel={data ? `${title} · ${fmtPeriod(period)}` : fmtPeriod(period)}
      entityName={entity.entity?.name}
      printable={Boolean(data) && !stale && !periodError}
      actions={<ExportButton path="general-ledger.csv" filename={`general-ledger-${period.from}-to-${period.to}.csv`} disabled={!accountId || Boolean(periodError)}
        query={{ date_from: period.from, date_to: period.to, account_id: accountId, entity_id: entity.entityId }} />}
      filters={
        <>
          <Control label="Account" className="w-full sm:w-72">
            {(id) => (
              <AccountSelect id={id} value={accountId} onChange={(e) => set({ account: e.target.value || null, offset: null, entry: null })} />
            )}
          </Control>
          <PeriodControl state={periodState} />
          <EntityControl state={entity} />
        </>
      }
    >
      {periodError ? (
        <Callout tone="neg" title="Check the dates">{periodError} Pick a start date on or before the end date.</Callout>
      ) : !accountId ? (
        <Card>
          <EmptyState icon={<BookOpenText className="h-5 w-5" />} title="Choose an account"
            description="Pick an account above to see its entries with a running balance. You can also get here by selecting any figure on a statement." />
        </Card>
      ) : (
        <Card data-print-flat className="overflow-hidden">
          <DataState
            loading={loading}
            error={report.error}
            onRetry={() => void report.refetch()}
            skeleton={<StatementSkeleton rows={10} />}
            empty={false}
            emptyState={null}
          >
            {data && (
              <div className={cn("transition-opacity", stale && "opacity-50")} aria-busy={stale}>
                <div className="flex flex-wrap items-end justify-between gap-x-8 gap-y-3 border-b border-line px-5 py-4">
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <h2 className="text-[16px] font-semibold tracking-tight text-ink"><span className="num mr-2 font-normal text-ink-3">{data.account.code}</span>{data.account.name}</h2>
                      {inactive && <Badge tone="neutral">Inactive</Badge>}
                    </div>
                    <div className="mt-0.5 text-[13px] text-ink-3">
                      {ACCOUNT_TYPE_LABEL[data.account.type]} · {titleCase(data.account.subtype)} · {total} {total === 1 ? "entry" : "entries"} in this period
                    </div>
                  </div>
                  <dl className="flex gap-8 text-right">
                    <div>
                      <dt className="eyebrow">Opening</dt>
                      <dd className="mt-0.5 text-[15px] font-medium text-ink"><Balance type={data.account.type} value={data.opening_balance_minor} /></dd>
                    </div>
                    <div>
                      <dt className="eyebrow">Closing</dt>
                      <dd className="mt-0.5 text-[15px] font-semibold text-ink"><Balance type={data.account.type} value={data.closing_balance_minor} /></dd>
                    </div>
                  </dl>
                </div>

                <StatementTable caption={`General ledger for ${title}, ${fmtPeriod(period)}`} minWidth={760}>
                  <thead>
                    <tr>
                      <ColHead className="w-28">Date</ColHead><ColHead className="w-16">Entry</ColHead><ColHead>Narration</ColHead>
                      <ColHead num>Debit</ColHead><ColHead num>Credit</ColHead><ColHead num>Balance</ColHead>
                    </tr>
                  </thead>
                  <tbody>
                    {firstPage && (
                      <tr className="border-b border-line bg-surface-2/50 text-ink-2">
                        <td className="whitespace-nowrap px-3 py-2 pl-5">{fmtDate(period.from)}</td>
                        <td />
                        <th scope="row" className="px-3 py-2 text-left font-medium">Opening balance <span className="ml-1 text-xs font-normal text-ink-3">close of {fmtDate(addDays(period.from, -1))}</span></th>
                        <Num /><Num />
                        <Num className="font-medium"><Balance type={data.account.type} value={data.opening_balance_minor} /></Num>
                      </tr>
                    )}
                    {rows.length === 0 && (
                      <tr className="border-b border-line/60">
                        <td colSpan={6} className="px-5 py-8 text-center text-sm text-ink-3">No entries were posted to this account between {fmtDate(period.from)} and {fmtDate(period.to)}.</td>
                      </tr>
                    )}
                    {rows.map((row) => (
                      <tr key={row.id} tabIndex={0} aria-label={`Entry ${row.seq}, ${fmtDate(row.entry_date)}: ${row.narration}. Open voucher.`}
                        className="cursor-pointer border-b border-line/60 transition-colors hover:bg-surface-2/60 focus-visible:bg-surface-2"
                        onClick={() => openEntry(row.entry_id)}
                        onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openEntry(row.entry_id); } }}>
                        <td className="whitespace-nowrap px-3 py-2 pl-5 align-baseline text-ink-2">{fmtDate(row.entry_date)}</td>
                        <td className="num px-3 py-2 align-baseline text-ink-3">#{row.seq}</td>
                        <td className="px-3 py-2 align-baseline">
                          <span className="text-ink">{row.narration}</span>
                          {row.entry_type !== "standard" && <Badge tone={row.entry_type === "reversal" ? "warn" : "neutral"} className="ml-2 align-middle">{titleCase(row.entry_type)}</Badge>}
                          {row.memo && <div className="mt-0.5 text-xs text-ink-3">{row.memo}</div>}
                        </td>
                        <Num><Amount value={row.debit_minor} dashZero /></Num>
                        <Num><Amount value={row.credit_minor} dashZero /></Num>
                        <Num className={cn(row.balance_minor < 0 && "text-neg")}><Balance type={data.account.type} value={row.balance_minor} /></Num>
                      </tr>
                    ))}
                  </tbody>
                  {lastPage && (
                    <tfoot>
                      <SumRow kind="total" label={<span className="whitespace-nowrap font-normal text-ink-2">{fmtDate(period.to)}</span>}>
                        <td />
                        <td className="px-3 py-2 text-left">Closing balance</td>
                        <Num /><Num />
                        <Num className={cn(data.closing_balance_minor < 0 && "text-neg")}><Balance type={data.account.type} value={data.closing_balance_minor} /></Num>
                      </SumRow>
                    </tfoot>
                  )}
                </StatementTable>
                {total > LIMIT && (
                  <p className="hidden px-5 py-2 text-[8.5pt] text-ink-3 print:block">
                    Entries {offset + 1}–{offset + rows.length} of {total}. This page of the ledger only; print the remaining pages for the full period.
                  </p>
                )}
                <div className="print:hidden"><Pagination total={total} limit={LIMIT} offset={offset} onChange={(next) => set({ offset: next || null })} /></div>
              </div>
            )}
          </DataState>
        </Card>
      )}

      {data && (
        <p className="text-xs text-ink-3 print:hidden">
          Balances carry their side: Dr for debit, Cr for credit. A balance on the unusual side for this kind of account is shown in red.
        </p>
      )}

      <EntrySheet entryId={entryId} onClose={() => openEntry(null)}
        onNavigate={(id) => {
          // The sheet navigates after posting a reversal: the ledger on screen has changed.
          void queryClient.invalidateQueries({ queryKey: ["reports"] });
          openEntry(id);
        }} />
    </ReportPage>
  );
}
