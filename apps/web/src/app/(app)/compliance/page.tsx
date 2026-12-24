"use client";

import { useQuery } from "@tanstack/react-query";
import { AlertTriangle, Calendar, CheckCircle2 } from "lucide-react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";
import { RuleBadge } from "@/components/commerce/shared";
import { CompleteDialog, FactsSummary, ProfileButton, StatusPill } from "@/components/copilot/compliance";
import { CorpusBrowser } from "@/components/copilot/corpus";
import { Simulator } from "@/components/copilot/simulator";
import type { CalendarItem, CalendarResponse } from "@/components/copilot/types";
import { Button } from "@/components/ui/button";
import { Badge, Callout, Card, CardBody, CardHeader, EmptyState } from "@/components/ui/card";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/overlay";
import { Page, PageHeader } from "@/components/ui/page";
import { DataState, Table, Td, Th, THead, Tr } from "@/components/ui/table";
import { api } from "@/lib/api";
import { fmtDate } from "@/lib/format";
import { useSession } from "@/lib/session";

interface RedFlag {
  severity: string;
  code: string;
  title: string;
  detail: string;
}

const TABS = ["calendar", "flags", "simulate", "corpus"] as const;
type Tab = (typeof TABS)[number];

export default function CompliancePage() {
  const { can } = useSession();
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const tab: Tab = TABS.find((t) => t === params.get("tab")) ?? "calendar";
  const setTab = (value: string) => router.push(value === "calendar" ? pathname : `${pathname}?tab=${value}`, { scroll: false });

  const canAsk = can("copilot.ask");
  const canManage = can("copilot.brief");
  const calendar = useQuery({ queryKey: ["compliance", "calendar"], queryFn: () => api.get<CalendarResponse>("/copilot/calendar") });
  const flags = useQuery({ queryKey: ["compliance", "flags"], queryFn: () => api.get<{ items: RedFlag[] }>("/copilot/red-flags"), enabled: canAsk || can("audit.read") });
  const [completing, setCompleting] = useState<CalendarItem | null>(null);

  const calItems = calendar.data?.items ?? [];
  const flagItems = flags.data?.items ?? [];
  const overdue = calItems.filter((c) => c.status === "overdue").length;

  return (
    <Page>
      <PageHeader
        eyebrow="Advisor"
        title="Compliance"
        description="Statutory due dates for your business, pre-audit red flags, what-if scenarios, and the Indian rules behind them."
        actions={canManage && <ProfileButton />}
      />

      <Callout className="mb-6" tone="warn" title="Statutory dates and rates ship unverified">
        Confirm filing deadlines and which regime applies (Income-tax Act 1961 or 2025, the Labour Codes) with your Chartered Accountant.
      </Callout>

      <Tabs value={tab} onValueChange={setTab}>
        <TabsList className="mb-5" aria-label="Compliance sections">
          <TabsTrigger value="calendar">Due dates{overdue > 0 ? ` · ${overdue} overdue` : ""}</TabsTrigger>
          <TabsTrigger value="flags">Red flags ({flagItems.length})</TabsTrigger>
          {canAsk && <TabsTrigger value="simulate">What if</TabsTrigger>}
          {canAsk && <TabsTrigger value="corpus">Regulatory corpus</TabsTrigger>}
        </TabsList>

        <TabsContent value="calendar" className="space-y-4 outline-none">
          {calendar.data && (
            <Card>
              <CardHeader title="What the calendar assumes" description="Wrong? Fix it in the compliance profile — every due date below follows from these facts." action={canManage ? <ProfileButton /> : undefined} />
              <CardBody><FactsSummary facts={calendar.data.facts} /></CardBody>
            </Card>
          )}
          <Card>
            <DataState
              loading={calendar.isPending}
              error={calendar.error}
              onRetry={() => calendar.refetch()}
              empty={calItems.length === 0}
              emptyState={<EmptyState icon={<Calendar className="h-6 w-6" />} title="No filings in this window" description="Due dates come from the compliance rules on file for your entity type, turnover and headcount." />}
            >
              <Table>
                <THead>
                  <tr><Th>Filing</Th><Th>Period</Th><Th>Due</Th><Th>Status</Th><Th>Rule</Th><Th className="w-0" /></tr>
                </THead>
                <tbody>
                  {calItems.map((c) => (
                    <Tr key={c.key}>
                      <Td>
                        <div className="font-medium text-ink">{c.title}</div>
                        <div className="text-xs text-ink-3">{c.authority}{c.form ? ` · ${c.form}` : ""}</div>
                        {c.applicability === "to_confirm" && c.reasons.length > 0 && <div className="mt-1 text-xs text-warn">{c.reasons.join(" ")}</div>}
                      </Td>
                      <Td muted className="whitespace-nowrap">{c.period}</Td>
                      <Td className="whitespace-nowrap">{fmtDate(c.due_date)}</Td>
                      <Td>
                        <div className="flex flex-wrap gap-1.5">
                          <StatusPill item={c} />
                          {c.applicability === "to_confirm" && <Badge tone="warn">To confirm</Badge>}
                        </div>
                      </Td>
                      <Td><RuleBadge rule={c.citation} label={c.form ?? undefined} /></Td>
                      <Td>
                        {canManage && c.status !== "completed" && (
                          <Button size="sm" icon={<CheckCircle2 className="h-3.5 w-3.5" />} onClick={() => setCompleting(c)}>Mark filed</Button>
                        )}
                      </Td>
                    </Tr>
                  ))}
                </tbody>
              </Table>
            </DataState>
          </Card>
          {calendar.data && calendar.data.not_applicable.length > 0 && (
            <details className="rounded-[12px] border border-line bg-surface p-4 text-[13px]">
              <summary className="cursor-pointer font-medium text-ink">{calendar.data.not_applicable.length} filings don’t apply to you</summary>
              <ul className="mt-2 space-y-1 text-ink-2">
                {calendar.data.not_applicable.map((n) => <li key={n.rule_key}><span className="text-ink">{n.title}</span> — {n.reasons.join(" ")}</li>)}
              </ul>
            </details>
          )}
          {calendar.data && <p className="text-xs text-ink-3">{calendar.data.note} {calendar.data.advisory_notice}</p>}
        </TabsContent>

        <TabsContent value="flags" className="outline-none">
          <Card>
            <DataState
              loading={flags.isPending && flags.fetchStatus !== "idle"}
              error={flags.error}
              onRetry={() => flags.refetch()}
              empty={flagItems.length === 0}
              emptyState={<EmptyState icon={<AlertTriangle className="h-6 w-6" />} title="No active red flags" description="The pre-audit scan checks suspense, negative cash, personal-looking expenses, founder loans and large cash payments. Open audit findings and BEC alerts also appear here." />}
            >
              <Table>
                <THead>
                  <tr><Th>Severity</Th><Th>Flag</Th><Th>Detail</Th></tr>
                </THead>
                <tbody>
                  {flagItems.map((f, idx) => (
                    <Tr key={`${f.code}-${idx}`}>
                      <Td><Badge className="capitalize" tone={f.severity === "high" || f.severity === "critical" ? "neg" : "warn"}>{f.severity}</Badge></Td>
                      <Td className="font-medium text-ink">{f.title}</Td>
                      <Td muted>{f.detail}</Td>
                    </Tr>
                  ))}
                </tbody>
              </Table>
            </DataState>
          </Card>
        </TabsContent>

        {canAsk && <TabsContent value="simulate" className="outline-none">{tab === "simulate" && <Simulator />}</TabsContent>}
        {canAsk && <TabsContent value="corpus" className="outline-none">{tab === "corpus" && <CorpusBrowser />}</TabsContent>}
      </Tabs>

      <CompleteDialog item={completing} onOpenChange={(o) => !o && setCompleting(null)} />
    </Page>
  );
}
