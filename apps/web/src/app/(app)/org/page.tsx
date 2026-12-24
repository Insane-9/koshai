"use client";

import { MailPlus } from "lucide-react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { Suspense, useState, type ReactNode } from "react";
import { EntitiesTab } from "@/components/org/entities";
import { Overview } from "@/components/org/overview";
import { InviteDialog, PeopleTab } from "@/components/org/people";
import { RolesTab } from "@/components/org/roles";
import { StructureTab } from "@/components/org/structure";
import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/overlay";
import { Page, PageHeader } from "@/components/ui/page";
import { useSession } from "@/lib/session";

type TabValue = "overview" | "people" | "structure" | "entities" | "roles";

function Organisation() {
  const { can, session } = useSession();
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const [inviting, setInviting] = useState(false);

  const navigate = (changes: Record<string, string | null>) => {
    const next = new URLSearchParams(params.toString());
    for (const [key, value] of Object.entries(changes)) { if (value === null) next.delete(key); else next.set(key, value); }
    router.push(next.size ? `${pathname}?${next}` : pathname, { scroll: false });
  };
  const openTab = (value: string) => navigate({ tab: value === "overview" ? null : value, view: null });
  const invite = () => setInviting(true);

  const tabs: { value: TabValue; label: string; render: () => ReactNode }[] = [
    { value: "overview", label: "Overview", render: () => <Overview onOpenTab={openTab} onInvite={invite} /> },
    { value: "people", label: "People", render: () => <PeopleTab onInvite={invite} /> },
    {
      value: "structure", label: "Structure",
      render: () => <StructureTab view={params.get("view") === "reporting" ? "reporting" : "units"} onViewChange={(v) => navigate({ view: v === "units" ? null : v })} />,
    },
    { value: "entities", label: "Entities", render: () => <EntitiesTab /> },
    { value: "roles", label: "Roles", render: () => <RolesTab /> },
  ];
  const tab = tabs.find((t) => t.value === params.get("tab"))?.value ?? "overview";

  return (
    <Page>
      <PageHeader
        eyebrow="Control"
        title="Organisation"
        description={`Who works in ${session?.workspace?.name ?? "this workspace"}, what they may do, and how the business is laid out.`}
        actions={can("org.members.manage") ? <Button variant="primary" icon={<MailPlus className="h-4 w-4" />} onClick={invite}>Invite</Button> : undefined}
      />
      <Tabs value={tab} onValueChange={openTab}>
        <TabsList className="mb-5" aria-label="Organisation sections">
          {tabs.map((t) => <TabsTrigger key={t.value} value={t.value}>{t.label}</TabsTrigger>)}
        </TabsList>
        {tabs.map((t) => (
          <TabsContent key={t.value} value={t.value} className="animate-rise outline-none">{tab === t.value ? t.render() : null}</TabsContent>
        ))}
      </Tabs>
      {inviting && <InviteDialog onClose={() => setInviting(false)} />}
    </Page>
  );
}

export default function OrganisationPage() {
  return <Suspense><Organisation /></Suspense>;
}
