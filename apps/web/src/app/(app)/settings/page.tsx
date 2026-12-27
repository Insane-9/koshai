"use client";

import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { Suspense } from "react";
import { AboutTab } from "@/components/settings/about";
import { AdminTab } from "@/components/settings/admin";
import { AssistantTab } from "@/components/settings/assistant";
import { ProfileTab } from "@/components/settings/profile";
import { SecurityTab } from "@/components/settings/security";
import { SessionsTab } from "@/components/settings/sessions";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/overlay";
import { Page, PageHeader } from "@/components/ui/page";
import { useSession } from "@/lib/session";

const TABS = [
  { value: "profile", label: "Profile" },
  { value: "security", label: "Security" },
  { value: "sessions", label: "Sessions" },
  { value: "assistant", label: "Assistant" },
  { value: "about", label: "About" },
  { value: "admin", label: "Admin" }, // only for whoever runs this server
] as const;
type TabValue = (typeof TABS)[number]["value"];

function Settings() {
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const requested = params.get("tab");
  const { session } = useSession();
  const tabs = TABS.filter((t) => t.value !== "admin" || session?.is_operator);
  const tab: TabValue = tabs.find((t) => t.value === requested)?.value ?? "profile";

  const setTab = (value: string) => {
    const next = new URLSearchParams(params.toString());
    if (value === "profile") next.delete("tab"); else next.set("tab", value);
    router.push(next.size ? `${pathname}?${next}` : pathname, { scroll: false });
  };

  return (
    <Page className="max-w-5xl">
      <PageHeader eyebrow="Account" title="Settings" description="Your profile, how you sign in, the devices signed in as you, and what KoshAI and Mira stand for." />
      <Tabs value={tab} onValueChange={setTab}>
        <TabsList className="mb-5" aria-label="Settings sections">
          {tabs.map((t) => <TabsTrigger key={t.value} value={t.value}>{t.label}</TabsTrigger>)}
        </TabsList>
        <TabsContent value="profile" className="animate-rise outline-none"><ProfileTab /></TabsContent>
        <TabsContent value="security" className="animate-rise outline-none"><SecurityTab /></TabsContent>
        <TabsContent value="sessions" className="animate-rise outline-none"><SessionsTab /></TabsContent>
        <TabsContent value="assistant" className="animate-rise outline-none"><AssistantTab /></TabsContent>
        <TabsContent value="about" className="animate-rise outline-none"><AboutTab /></TabsContent>
        {session?.is_operator && <TabsContent value="admin" className="animate-rise outline-none"><AdminTab /></TabsContent>}
      </Tabs>
    </Page>
  );
}

export default function SettingsPage() {
  return <Suspense><Settings /></Suspense>;
}
