"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Play } from "lucide-react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";
import { BenfordTab, DetectorsTab } from "@/components/audit/detectors";
import { EngagementsTab, NewEngagementDialog } from "@/components/audit/engagements";
import { ExplorerTab, SamplingTab } from "@/components/audit/explorer";
import { FindingsTab, SummaryCards } from "@/components/audit/findings";
import { LifecycleTab } from "@/components/audit/lifecycle";
import { auditKeys } from "@/components/audit/types";
import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/overlay";
import { Page, PageHeader } from "@/components/ui/page";
import { api, errorMessage } from "@/lib/api";
import { useSession } from "@/lib/session";

interface RunResult { findings_new?: number; status?: string }

const TABS = [
  { value: "findings", label: "Findings" },
  { value: "detectors", label: "Detectors" },
  { value: "benford", label: "Benford" },
  { value: "log", label: "Audit log" },
  { value: "sampling", label: "Sampling" },
  { value: "engagements", label: "Auditor access" },
  { value: "lifecycle", label: "Export & deletion" },
] as const;
type Tab = (typeof TABS)[number]["value"];

export default function AuditPage() {
  const { can, session } = useSession();
  const qc = useQueryClient();
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const manage = can("audit.manage") && session?.role !== "auditor";
  const visible = TABS.filter((t) => (t.value === "lifecycle" ? can("trust.read") || can("trust.manage") : true));
  const tab: Tab = visible.find((t) => t.value === params.get("tab"))?.value ?? "findings";
  const openId = params.get("id");
  const go = (next: Tab, id?: string | null) => {
    const q = new URLSearchParams();
    if (next !== "findings") q.set("tab", next);
    if (id) q.set("id", id);
    const s = q.toString();
    router.push(s ? `${pathname}?${s}` : pathname, { scroll: false });
  };
  const [creating, setCreating] = useState(false);

  const scan = useMutation({
    mutationFn: () => api.post<RunResult>("/audit/runs", {}),
    onSuccess: (r) => {
      void qc.invalidateQueries({ queryKey: auditKeys.all });
      toast.success("Audit scan finished", { description: r.findings_new !== undefined ? `${r.findings_new} new finding${r.findings_new === 1 ? "" : "s"}` : undefined });
    },
    onError: (e) => toast.error(errorMessage(e)),
  });

  return (
    <Page>
      <PageHeader
        eyebrow="Control"
        title="Audit"
        description="Continuous checks on the books, a tamper-evident audit log, sampling for your auditor, and time-boxed auditor access."
        actions={manage && <Button variant="primary" icon={<Play className="h-4 w-4" />} loading={scan.isPending} onClick={() => scan.mutate()}>Run scan</Button>}
      />
      <SummaryCards />
      <Tabs value={tab} onValueChange={(v) => go(v as Tab)}>
        <TabsList className="mb-5" aria-label="Audit sections">
          {visible.map((t) => <TabsTrigger key={t.value} value={t.value}>{t.label}</TabsTrigger>)}
        </TabsList>
        <TabsContent value="findings" className="outline-none">{tab === "findings" && <FindingsTab openId={openId} onOpen={(id) => go("findings", id)} />}</TabsContent>
        <TabsContent value="detectors" className="outline-none">{tab === "detectors" && <DetectorsTab />}</TabsContent>
        <TabsContent value="benford" className="outline-none">{tab === "benford" && <BenfordTab />}</TabsContent>
        <TabsContent value="log" className="space-y-4 outline-none">{tab === "log" && <ExplorerTab />}</TabsContent>
        <TabsContent value="sampling" className="outline-none">{tab === "sampling" && <SamplingTab />}</TabsContent>
        <TabsContent value="engagements" className="outline-none">
          {tab === "engagements" && <EngagementsTab openId={openId} onOpen={(id) => go("engagements", id)} onCreate={manage ? () => setCreating(true) : null} />}
        </TabsContent>
        <TabsContent value="lifecycle" className="outline-none">{tab === "lifecycle" && <LifecycleTab />}</TabsContent>
      </Tabs>
      {creating && <NewEngagementDialog onClose={() => setCreating(false)} onCreated={(id) => { setCreating(false); go("engagements", id); }} />}
    </Page>
  );
}
