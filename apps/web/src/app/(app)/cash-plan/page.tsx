"use client";

import Link from "next/link";
import { useState } from "react";
import { BalanceChart, isEmptyPlan, PlanActions, PlanAnswer, useCashPlan } from "@/components/commerce/cash-plan";
import { Card, CardBody, CardHeader } from "@/components/ui/card";
import { Segmented } from "@/components/ui/overlay";
import { Page, PageHeader } from "@/components/ui/page";
import { DataState, Money, Table, Td, Th, THead, Tr } from "@/components/ui/table";
import { fmtDate } from "@/lib/format";

export default function CashPlanPage() {
  const [days, setDays] = useState<"30" | "45" | "90">("45");
  const q = useCashPlan(Number(days));
  const plan = q.data;
  return (
    <Page>
      <PageHeader eyebrow="Money" title="Cash plan" description="Will your money last, and what to do today if it will not. Worked out from your bills, invoices, promises, salaries and taxes."
        actions={<Segmented value={days} onChange={setDays} options={[{ value: "30", label: "30 days" }, { value: "45", label: "45 days" }, { value: "90", label: "90 days" }]} />} />
      <DataState loading={q.isPending} error={q.error} onRetry={() => void q.refetch()} empty={false} emptyState={null}>
        {plan && (
          <div className="space-y-6">
            <Card><CardBody className="space-y-5 pt-5"><PlanAnswer plan={plan} />{!isEmptyPlan(plan) && <BalanceChart plan={plan} />}</CardBody></Card>
            {!isEmptyPlan(plan) && <Card><CardHeader title="What to do" description="The most useful first" /><div className="border-t border-line"><PlanActions plan={plan} /></div></Card>}
            {!isEmptyPlan(plan) && <section>
              <h2 className="mb-3 text-[16px] font-semibold text-ink">Every payment in this plan</h2>
              {plan.events.length === 0 ? <p className="text-sm text-ink-3">No bills, invoices, salaries or taxes fall in these days.</p> : (
                <Table>
                  <THead><tr><Th>Day</Th><Th>What</Th><Th num>Amount</Th></tr></THead>
                  <tbody>{plan.events.map((e, i) => (
                    <Tr key={i}>
                      <Td className="whitespace-nowrap">{fmtDate(e.on)}</Td>
                      <Td><div className="text-ink">{e.what}</div>{(e.note || !e.sure) && <div className="text-[13px] text-ink-3">{e.note ?? "Expected"}</div>}</Td>
                      <Td num className="whitespace-nowrap">{e.amount_minor > 0 && "+"}<Money value={e.amount_minor} /></Td>
                    </Tr>))}
                  </tbody>
                </Table>
              )}
            </section>}
            <section className="max-w-prose text-sm leading-relaxed text-ink-2">
              <h2 className="text-[15px] font-semibold text-ink">Not counted</h2>
              <ul className="mt-1.5 list-disc space-y-1 pl-5">{plan.left_out.map((x) => <li key={x}>{x}</li>)}</ul>
              <p className="mt-2">Rent, loans or anything else you know is coming can be added in <Link href="/reports/forecast" className="font-medium text-accent hover:underline">Forecast</Link>.</p>
            </section>
          </div>
        )}
      </DataState>
    </Page>
  );
}
