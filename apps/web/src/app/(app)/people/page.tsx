"use client";

import { HandCoins, Plus } from "lucide-react";
import { Suspense, useState, type ReactNode } from "react";
import { useUrlState } from "@/components/control/shared";
import { AdvancesTab, NewAdvanceDialog } from "@/components/people/advances";
import { ClaimsTab, NewClaimDialog } from "@/components/people/claims";
import { PolicyTab } from "@/components/people/policy";
import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/overlay";
import { Page, PageHeader } from "@/components/ui/page";
import { useSession } from "@/lib/session";

type TabValue = "claims" | "advances" | "policy";

function People() {
  const { can, session } = useSession();
  const url = useUrlState();
  const [creating, setCreating] = useState<"claim" | "advance" | null>(null);
  const readOnly = session?.role === "auditor";
  const mayClaim = !readOnly && (can("payroll.claims.manage") || can("payroll.self"));
  const mayAdvance = !readOnly && can("payroll.advances.manage");
  // Deep links from notifications (`/people?advance=<id>`) open the right tab.
  const requested = url.get("tab") ?? (url.get("advance") ? "advances" : null);

  const tabs: { value: TabValue; label: string; render: () => ReactNode }[] = [
    {
      value: "claims", label: "Expense claims",
      render: () => <ClaimsTab openId={url.get("claim")} onOpen={(id) => url.set({ claim: id })} onCreate={mayClaim ? () => setCreating("claim") : null} />,
    },
    {
      value: "advances", label: "Salary advances",
      render: () => <AdvancesTab openId={url.get("advance")} onOpen={(id) => url.set({ advance: id })} onCreate={mayAdvance ? () => setCreating("advance") : null} />,
    },
    { value: "policy", label: "Claim policy", render: () => <PolicyTab /> },
  ];
  const tab = tabs.find((t) => t.value === requested)?.value ?? "claims";

  return (
    <Page>
      <PageHeader
        eyebrow="People"
        title="Claims & advances"
        description="Employee expense reimbursements, and interest-free salary advances recovered through payroll."
        actions={
          <>
            {mayAdvance && <Button icon={<HandCoins className="h-4 w-4" />} onClick={() => setCreating("advance")}>New advance</Button>}
            {mayClaim && <Button variant="primary" icon={<Plus className="h-4 w-4" />} onClick={() => setCreating("claim")}>New claim</Button>}
          </>
        }
      />
      <Tabs value={tab} onValueChange={(v) => url.set({ tab: v === "claims" ? null : v, claim: null, advance: null })}>
        <TabsList className="mb-5" aria-label="People sections">
          {tabs.map((t) => <TabsTrigger key={t.value} value={t.value}>{t.label}</TabsTrigger>)}
        </TabsList>
        {tabs.map((t) => (
          <TabsContent key={t.value} value={t.value} className="animate-rise outline-none">{tab === t.value ? t.render() : null}</TabsContent>
        ))}
      </Tabs>
      {creating === "claim" && (
        <NewClaimDialog onClose={() => setCreating(null)} onCreated={(id) => { setCreating(null); url.set({ tab: null, advance: null, claim: id }); }} />
      )}
      {creating === "advance" && (
        <NewAdvanceDialog onClose={() => setCreating(null)} onCreated={(id) => { setCreating(null); url.set({ tab: "advances", claim: null, advance: id }); }} />
      )}
    </Page>
  );
}

export default function PeoplePage() {
  return <Suspense><People /></Suspense>;
}
