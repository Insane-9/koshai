"use client";

import { useQuery } from "@tanstack/react-query";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import type { ReactNode } from "react";
import { Card } from "@/components/ui/card";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/overlay";
import { Page, PageHeader } from "@/components/ui/page";
import { Money } from "@/components/ui/table";
import { api } from "@/lib/api";

export interface TabDef { value: string; label: string; render: () => ReactNode }

/** A Money-section page whose tabs live in `?tab=` so every view can be linked and survives reload. */
export function TabbedPage({ title, description, tabs, strip }: { title: string; description: string; tabs: TabDef[]; strip?: ReactNode }) {
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const tab = tabs.find((t) => t.value === params.get("tab"))?.value ?? tabs[0]!.value;
  const setTab = (value: string) => router.push(value === tabs[0]!.value ? pathname : `${pathname}?tab=${value}`, { scroll: false });
  return (
    <Page>
      <PageHeader eyebrow="Money" title={title} description={description} />
      {strip}
      <Tabs value={tab} onValueChange={setTab}>
        <TabsList className="mb-5" aria-label={`${title} sections`}>{tabs.map((t) => <TabsTrigger key={t.value} value={t.value}>{t.label}</TabsTrigger>)}</TabsList>
        {tabs.map((t) => <TabsContent key={t.value} value={t.value} className="animate-rise outline-none">{tab === t.value ? t.render() : null}</TabsContent>)}
      </Tabs>
    </Page>
  );
}

interface WorkingCapital { receivables_minor: number; payables_minor: number; dso_days: string | null; dpo_days: string | null; window_days: number }

export function WorkingCapitalStrip({ side }: { side: "ar" | "ap" }) {
  const wc = useQuery({ queryKey: ["commerce", "working-capital"], queryFn: () => api.get<WorkingCapital>("/commerce/working-capital") });
  if (!wc.data) return null;
  const w = wc.data;
  const days = side === "ar" ? w.dso_days : w.dpo_days;
  return (
    <div className="mb-5 grid grid-cols-2 gap-3 sm:grid-cols-4">
      <Card className="p-4"><div className="eyebrow">{side === "ar" ? "Customers owe you" : "You owe vendors"}</div><div className="num mt-1 text-xl text-ink"><Money value={side === "ar" ? w.receivables_minor : w.payables_minor} /></div></Card>
      <Card className="p-4"><div className="eyebrow">{side === "ar" ? "Days to get paid (DSO)" : "Days to pay (DPO)"}</div><div className="num mt-1 text-xl text-ink">{days ? Number(days).toFixed(0) : "—"}</div><div className="text-xs text-ink-3">{days ? `Last ${w.window_days} days` : side === "ar" ? "Shows once your first invoice is 30 days old" : "Shows once your first bill is 30 days old"}</div></Card>
    </div>
  );
}
