"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, FileCheck2 } from "lucide-react";
import { useEffect, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { useKosh } from "@/components/kosh/kosh-context";
import { KoshBody, KoshHeaderActions, type KoshPanel } from "@/components/kosh/kosh-window";
import { Badge, Callout, Card, CardBody, CardHeader } from "@/components/ui/card";
import { Page, PageHeader } from "@/components/ui/page";
import { api, errorMessage } from "@/lib/api";
import { fmtDateTime } from "@/lib/format";
import { useSession } from "@/lib/session";

interface BriefRow {
  id: string;
  as_of: string;
  fiscal_year_label: string;
  open_findings_count: number;
  unverified_rules_cnt: number;
  created_at: string;
}

export default function CopilotPage() {
  const { can } = useSession();
  const qc = useQueryClient();
  const { setInline } = useKosh();
  const [panel, setPanel] = useState<KoshPanel>(null);
  // The conversation lives on this page, so the floating window steps aside.
  useEffect(() => { setInline(true); return () => setInline(false); }, [setInline]);

  const briefs = useQuery({
    queryKey: ["copilot-briefs"],
    queryFn: () => api.get<{ items: BriefRow[] }>("/copilot/briefs"),
  });

  const generateBrief = useMutation({
    mutationFn: () => api.post<BriefRow>("/copilot/briefs"),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["copilot-briefs"] });
      toast.success("Pre-Audit Review Brief generated");
    },
    onError: (e) => toast.error(errorMessage(e)),
  });

  return (
    <Page>
      <PageHeader
        eyebrow="Advisor"
        title="CA Copilot"
        description="SQL-grounded answers on your books and Indian tax/labour regulations."
        actions={
          can("copilot.brief") && (
            <Button variant="primary" icon={<FileCheck2 className="h-4 w-4" />} loading={generateBrief.isPending} onClick={() => generateBrief.mutate()}>
              Compile Pre-Audit Brief
            </Button>
          )
        }
      />

      <Callout className="mb-6" tone="info" title="Chartered Accountants Act, 1949 advisory boundary">
        KoshAI provides decision support and pre-audit checks only. It does not issue statutory audit reports, tax certifications, or UDINs.
      </Callout>

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-[minmax(0,1fr)_320px]">
        <Card className="flex h-[min(760px,calc(100dvh-330px))] min-h-[440px] flex-col">
          <CardHeader title="Talk to Mira" description="Ask a question or log a transaction. Every rupee figure is checked against your books."
            action={<div className="flex gap-1"><KoshHeaderActions panel={panel} onPanel={setPanel} /></div>} />
          <KoshBody panel={panel} onPanel={setPanel} />
        </Card>

        <Card>
          <CardHeader title="Pre-Audit Briefs" description="Snapshots for your Chartered Accountant." />
          <CardBody className="space-y-2.5">
            {(briefs.data?.items ?? []).length === 0 ? (
              <p className="text-[13px] text-ink-3">No briefs compiled yet.</p>
            ) : (
              (briefs.data?.items ?? []).map((b) => (
                <div key={b.id} className="rounded-[10px] border border-line bg-surface-2/50 p-3 text-[13px]">
                  <div className="flex items-center justify-between font-medium text-ink">
                    <span>{b.fiscal_year_label}</span>
                    <Badge tone={b.unverified_rules_cnt > 0 ? "warn" : "pos"}>{b.unverified_rules_cnt} unverified</Badge>
                  </div>
                  <p className="mt-1 text-[12px] text-ink-3">
                    {fmtDateTime(b.created_at)} · {b.open_findings_count} open findings
                  </p>
                  <Button
                    size="sm"
                    className="mt-2"
                    icon={<Download className="h-3.5 w-3.5" />}
                    onClick={() => void api.download(`/copilot/briefs/${b.id}/pdf`, undefined, `ca-review-brief-${b.as_of}.pdf`).catch((e) => toast.error(errorMessage(e)))}
                  >
                    PDF
                  </Button>
                </div>
              ))
            )}
          </CardBody>
        </Card>
      </div>
    </Page>
  );
}
