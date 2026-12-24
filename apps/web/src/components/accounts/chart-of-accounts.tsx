"use client";

import { Plus } from "lucide-react";
import { useState } from "react";
import { useQueryState } from "@/components/reports/params";
import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/overlay";
import { Page, PageHeader } from "@/components/ui/page";
import type { Account } from "@/lib/accounts";
import { useSession } from "@/lib/session";
import { AccountsTab } from "./accounts-tab";
import { DimensionsTab } from "./dimensions-tab";

type Tab = "accounts" | "dimensions";

export function ChartOfAccounts() {
  const { can, session } = useSession();
  const { params, set } = useQueryState();
  const tab: Tab = params.get("tab") === "dimensions" ? "dimensions" : "accounts";
  // Auditors read; the API enforces this as well.
  const canManage = can("ledger.accounts.manage") && session?.role !== "auditor";
  const [newAccount, setNewAccount] = useState<{ type?: Account["type"] } | null>(null);
  const [newDimension, setNewDimension] = useState(false);

  return (
    <Page>
      <PageHeader
        eyebrow="Books"
        title="Chart of accounts"
        description="Every account the books post to, with its live balance. System accounts drive automated postings; add your own alongside them, and use dimensions to track projects, SKUs and jobs."
        actions={canManage ? (
          tab === "accounts"
            ? <Button variant="primary" icon={<Plus className="h-4 w-4" />} onClick={() => setNewAccount({})}>New account</Button>
            : <Button variant="primary" icon={<Plus className="h-4 w-4" />} onClick={() => setNewDimension(true)}>New dimension</Button>
        ) : undefined}
      />
      <Tabs value={tab} onValueChange={(next) => set({ tab: next === "accounts" ? null : next })}>
        <TabsList className="mb-4">
          <TabsTrigger value="accounts">Accounts</TabsTrigger>
          <TabsTrigger value="dimensions">Dimensions</TabsTrigger>
        </TabsList>
        <TabsContent value="accounts" className="outline-none">
          <AccountsTab canManage={canManage} creating={newAccount} onCreate={(type) => setNewAccount({ type })} onCreateClose={() => setNewAccount(null)} />
        </TabsContent>
        <TabsContent value="dimensions" className="outline-none">
          <DimensionsTab canManage={canManage} creating={newDimension} onCreate={() => setNewDimension(true)} onCreateClose={() => setNewDimension(false)} />
        </TabsContent>
      </Tabs>
    </Page>
  );
}
