"use client";

import { Plug, Plus } from "lucide-react";
import { Suspense, useState, type ReactNode } from "react";
import { useUrlState } from "@/components/control/shared";
import { CatalogueTab, PluginsTab } from "@/components/workflows/plugins";
import { ProposalsTab, RunsTab } from "@/components/workflows/runs";
import { NewWorkflowDialog, WorkflowsTab } from "@/components/workflows/workflows";
import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/overlay";
import { Page, PageHeader } from "@/components/ui/page";
import { useSession } from "@/lib/session";

type TabValue = "workflows" | "runs" | "proposals" | "catalogue" | "plugins";

function Workflows() {
  const { can, session } = useSession();
  const url = useUrlState();
  const [creating, setCreating] = useState(false);
  const [installing, setInstalling] = useState(false);
  const readOnly = session?.role === "auditor";
  const mayManage = !readOnly && can("platform.workflows.manage");
  const mayPlugins = !readOnly && can("platform.plugins.manage");
  const requested = url.get("tab") ?? (url.get("run") ? "runs" : url.get("plugin") ? "plugins" : null);

  const tabs: { value: TabValue; label: string; render: () => ReactNode }[] = [
    { value: "workflows", label: "Workflows", render: () => <WorkflowsTab openId={url.get("workflow")} onOpen={(id) => url.set({ workflow: id })} onCreate={mayManage ? () => setCreating(true) : null} /> },
    { value: "runs", label: "Runs", render: () => <RunsTab openId={url.get("run")} onOpen={(id) => url.set({ run: id })} /> },
    { value: "proposals", label: "Journal proposals", render: () => <ProposalsTab /> },
    { value: "catalogue", label: "Events & actions", render: () => <CatalogueTab /> },
    ...(mayPlugins ? [{
      value: "plugins" as const, label: "Plugins",
      render: () => <PluginsTab openId={url.get("plugin")} onOpen={(id) => url.set({ plugin: id })} installing={installing} onInstallClose={() => setInstalling(false)} />,
    }] : []),
  ];
  const tab = tabs.find((t) => t.value === requested)?.value ?? "workflows";

  return (
    <Page>
      <PageHeader
        eyebrow="Control"
        title="Workflows & plugins"
        description="Automations that react to events in your books, and plugins that receive signed webhooks. Money only moves after a person confirms."
        actions={
          <>
            {mayPlugins && <Button icon={<Plug className="h-4 w-4" />} onClick={() => { url.set({ tab: "plugins", workflow: null, run: null }); setInstalling(true); }}>Install plugin</Button>}
            {mayManage && <Button variant="primary" icon={<Plus className="h-4 w-4" />} onClick={() => setCreating(true)}>New workflow</Button>}
          </>
        }
      />
      <Tabs value={tab} onValueChange={(v) => url.set({ tab: v === "workflows" ? null : v, workflow: null, run: null, plugin: null })}>
        <TabsList className="mb-5" aria-label="Workflow sections">
          {tabs.map((t) => <TabsTrigger key={t.value} value={t.value}>{t.label}</TabsTrigger>)}
        </TabsList>
        {tabs.map((t) => (
          <TabsContent key={t.value} value={t.value} className="animate-rise outline-none">{tab === t.value ? t.render() : null}</TabsContent>
        ))}
      </Tabs>
      {creating && (
        <NewWorkflowDialog onClose={() => setCreating(false)} onCreated={(id) => { setCreating(false); url.set({ tab: null, run: null, plugin: null, workflow: id }); }} />
      )}
    </Page>
  );
}

export default function WorkflowsPage() {
  return <Suspense><Workflows /></Suspense>;
}
