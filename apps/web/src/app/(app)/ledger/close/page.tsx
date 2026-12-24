"use client";

import { Plus, RefreshCw } from "lucide-react";
import { Suspense, useState, type ReactNode } from "react";
import { FxTab } from "@/components/close/fx";
import { OpeningTab } from "@/components/close/opening";
import { NewFiscalYearDialog, PeriodSheet, PeriodsTab, YearSheet } from "@/components/close/periods";
import { useUrlState } from "@/components/control/shared";
import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/overlay";
import { Page, PageHeader } from "@/components/ui/page";
import { useSession } from "@/lib/session";

type TabValue = "periods" | "opening" | "fx";

function Close() {
  const { can, session } = useSession();
  const url = useUrlState();
  const [creatingYear, setCreatingYear] = useState(false);
  const [addingRate, setAddingRate] = useState(false);
  const readOnly = session?.role === "auditor";
  const mayPeriods = !readOnly && can("ledger.periods.manage");
  const mayRates = !readOnly && can("ledger.accounts.manage");
  const mayOpening = !readOnly && can("ledger.journal.create");

  const tabs: { value: TabValue; label: string; render: () => ReactNode }[] = [
    {
      value: "periods", label: "Periods & year-end",
      render: () => <PeriodsTab onOpenPeriod={(id) => url.set({ period: id, year: null })} onOpenYear={(id) => url.set({ year: id, period: null })} onCreate={mayPeriods ? () => setCreatingYear(true) : null} />,
    },
    { value: "opening", label: "Opening balances", render: () => <OpeningTab canPost={mayOpening} /> },
    { value: "fx", label: "FX rates", render: () => <FxTab canManage={mayRates} adding={addingRate} onAddClose={() => setAddingRate(false)} /> },
  ];
  const tab = tabs.find((t) => t.value === url.get("tab"))?.value ?? "periods";

  return (
    <Page>
      <PageHeader
        eyebrow="Books"
        title="Periods & close"
        description="Close periods against a checklist, close the fiscal year into retained earnings, bring in opening balances and keep FX rates."
        actions={
          <>
            {mayRates && tab === "fx" && <Button icon={<RefreshCw className="h-4 w-4" />} onClick={() => setAddingRate(true)}>Record FX rate</Button>}
            {mayPeriods && <Button variant="primary" icon={<Plus className="h-4 w-4" />} onClick={() => setCreatingYear(true)}>New fiscal year</Button>}
          </>
        }
      />
      <Tabs value={tab} onValueChange={(v) => url.set({ tab: v === "periods" ? null : v, period: null, year: null })}>
        <TabsList className="mb-5" aria-label="Close sections">
          {tabs.map((t) => <TabsTrigger key={t.value} value={t.value}>{t.label}</TabsTrigger>)}
        </TabsList>
        {tabs.map((t) => (
          <TabsContent key={t.value} value={t.value} className="animate-rise outline-none">{tab === t.value ? t.render() : null}</TabsContent>
        ))}
      </Tabs>
      <PeriodSheet periodId={url.get("period")} onClose={() => url.set({ period: null })} canManage={mayPeriods} />
      <YearSheet yearId={url.get("year")} onClose={() => url.set({ year: null })} canManage={mayPeriods} />
      {creatingYear && <NewFiscalYearDialog onClose={() => setCreatingYear(false)} />}
    </Page>
  );
}

export default function ClosePage() {
  return <Suspense><Close /></Suspense>;
}
