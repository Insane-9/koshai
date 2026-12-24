"use client";

import { useQuery } from "@tanstack/react-query";
import { ShieldOff } from "lucide-react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { Suspense } from "react";
import { Delegations } from "@/components/approvals/delegations";
import { Policies } from "@/components/approvals/policies";
import { Inbox, RequestList } from "@/components/approvals/request-list";
import { RequestSheet } from "@/components/approvals/request-sheet";
import { approvalKeys, type InboxRow } from "@/components/approvals/types";
import { Card, EmptyState } from "@/components/ui/card";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/overlay";
import { Page, PageHeader } from "@/components/ui/page";
import { api } from "@/lib/api";
import { useSession } from "@/lib/session";

const TABS = [
  { value: "inbox", label: "Inbox", permission: "approvals.read" },
  { value: "submitted", label: "Submitted by me", permission: "approvals.read" },
  { value: "all", label: "All", permission: "approvals.read" },
  { value: "policies", label: "Policies", permission: "org.read" },
  { value: "delegations", label: "Delegations", permission: "approvals.read" },
] as const;
type TabValue = (typeof TABS)[number]["value"];

function Approvals() {
  const { can } = useSession();
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const allowed = can("approvals.read");
  const tabs = TABS.filter((tab) => can(tab.permission));
  const requested = params.get("tab");
  const tab: TabValue = tabs.find((t) => t.value === requested)?.value ?? "inbox";
  const requestId = params.get("request");

  // Same query as the Inbox tab (shared cache): drives the count on the tab.
  const inbox = useQuery({
    queryKey: approvalKeys.inbox,
    queryFn: () => api.get<{ items: InboxRow[]; total: number }>("/approvals", { view: "inbox" }),
    enabled: allowed,
    refetchInterval: 60_000,
  });
  const waiting = inbox.data?.items.length ?? 0;

  const navigate = (patch: Record<string, string | null>, mode: "push" | "replace") => {
    const next = new URLSearchParams(params.toString());
    for (const [key, value] of Object.entries(patch)) {
      if (value === null) next.delete(key); else next.set(key, value);
    }
    const url = next.size ? `${pathname}?${next}` : pathname;
    if (mode === "push") router.push(url, { scroll: false }); else router.replace(url, { scroll: false });
  };
  const setTab = (value: string) => navigate({ tab: value === "inbox" ? null : value }, "push");
  const openRequest = (id: string | null) => navigate({ request: id }, "replace");

  if (!allowed) {
    return (
      <Page>
        <PageHeader eyebrow="Control" title="Approvals" />
        <Card>
          <EmptyState icon={<ShieldOff className="h-5 w-5" />} title="You do not have access to approvals"
            description="Your role cannot view approval requests. Ask a workspace owner or admin if you need it." />
        </Card>
      </Page>
    );
  }

  return (
    <Page>
      <PageHeader
        eyebrow="Control"
        title="Approvals"
        description="Nothing reaches the books on one person’s say-so. Review what is waiting on you, follow what you submitted, and set who signs what."
      />

      <Tabs value={tab} onValueChange={setTab}>
        <TabsList className="mb-5" aria-label="Approvals sections">
          {tabs.map((t) => (
            <TabsTrigger key={t.value} value={t.value}>
              {t.label}
              {t.value === "inbox" && waiting > 0 && (
                <span className="num ml-1.5 inline-flex h-[18px] min-w-[18px] items-center justify-center rounded-full bg-accent px-1 text-[10.5px] font-semibold text-accent-ink">
                  {waiting > 99 ? "99+" : waiting}<span className="sr-only"> waiting on you</span>
                </span>
              )}
            </TabsTrigger>
          ))}
        </TabsList>

        <TabsContent value="inbox" className="animate-rise outline-none">
          <Inbox onOpen={openRequest} onShowAll={() => setTab("all")} />
        </TabsContent>
        <TabsContent value="submitted" className="animate-rise outline-none">
          <RequestList view="submitted" onOpen={openRequest} />
        </TabsContent>
        <TabsContent value="all" className="animate-rise outline-none">
          <RequestList view="all" onOpen={openRequest} />
        </TabsContent>
        {can("org.read") && (
          <TabsContent value="policies" className="animate-rise outline-none">
            <Policies />
          </TabsContent>
        )}
        <TabsContent value="delegations" className="animate-rise outline-none">
          <Delegations />
        </TabsContent>
      </Tabs>

      <RequestSheet requestId={requestId} onClose={() => openRequest(null)} />
    </Page>
  );
}

export default function ApprovalsPage() {
  return <Suspense><Approvals /></Suspense>;
}
