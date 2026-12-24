"use client";

import { ShieldOff } from "lucide-react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { Suspense, type ReactNode } from "react";
import { ApiKeysTab } from "@/components/trust/api-keys";
import { IncidentsTab } from "@/components/trust/incidents";
import { SecurityEventsTab } from "@/components/trust/security-events";
import { OrgSessionsTab } from "@/components/trust/org-sessions";
import { TrustOverview } from "@/components/trust/overview";
import { Card, EmptyState } from "@/components/ui/card";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/overlay";
import { Page, PageHeader } from "@/components/ui/page";
import { useSession } from "@/lib/session";

/**
 * The console's tabs. To add one (Incidents, Access log, Connectors…), append an entry: it is
 * linked as `/trust?tab=<value>` and rendered only when the viewer holds `permission`.
 */
const TABS: { value: string; label: string; permission: string; render: () => ReactNode }[] = [
  { value: "overview", label: "Overview", permission: "trust.read", render: () => <TrustOverview /> },
  { value: "sessions", label: "Sessions", permission: "trust.read", render: () => <OrgSessionsTab /> },
  { value: "keys", label: "API keys", permission: "trust.read", render: () => <ApiKeysTab /> },
  { value: "events", label: "Security events", permission: "trust.read", render: () => <SecurityEventsTab /> },
  { value: "incidents", label: "Incidents", permission: "trust.read", render: () => <IncidentsTab /> },
];

function Trust() {
  const { can, session } = useSession();
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const tabs = TABS.filter((tab) => can(tab.permission));
  const requested = params.get("tab");
  const tab = tabs.find((t) => t.value === requested)?.value ?? "overview";

  const setTab = (value: string) => {
    const next = new URLSearchParams(params.toString());
    if (value === "overview") next.delete("tab"); else next.set("tab", value);
    router.push(next.size ? `${pathname}?${next}` : pathname, { scroll: false });
  };

  if (!can("trust.read")) {
    return (
      <Page>
        <PageHeader eyebrow="Control" title="Trust & security" />
        <Card>
          <EmptyState icon={<ShieldOff className="h-5 w-5" />} title="You do not have access to the trust console"
            description="Workspace sessions and API keys are visible to owners, admins and finance managers. Your own sign-in security lives in Settings." />
        </Card>
      </Page>
    );
  }

  return (
    <Page>
      <PageHeader
        eyebrow="Control"
        title="Trust & security"
        description={`Who and what can reach ${session?.workspace?.name ?? "this workspace"} right now — people, devices and machine keys — and the means to cut any of them off.`}
      />
      <Tabs value={tab} onValueChange={setTab}>
        <TabsList className="mb-5" aria-label="Trust console sections">
          {tabs.map((t) => <TabsTrigger key={t.value} value={t.value}>{t.label}</TabsTrigger>)}
        </TabsList>
        {tabs.map((t) => (
          <TabsContent key={t.value} value={t.value} className="animate-rise outline-none">{t.render()}</TabsContent>
        ))}
      </Tabs>
    </Page>
  );
}

export default function TrustPage() {
  return <Suspense><Trust /></Suspense>;
}
