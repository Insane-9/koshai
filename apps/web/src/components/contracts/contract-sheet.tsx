"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Ban, CheckCircle2, Copy, Download, FileCheck2, RefreshCw, Send } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Badge, Callout, Skeleton } from "@/components/ui/card";
import { ConfirmDialog } from "@/components/ui/confirm";
import { Field, Textarea } from "@/components/ui/input";
import { Sheet } from "@/components/ui/overlay";
import { DescriptionList } from "@/components/ui/page";
import { api, errorMessage } from "@/lib/api";
import { cn } from "@/lib/cn";
import { fmtDate, fmtDateTime, shortHash, titleCase } from "@/lib/format";
import { useSession } from "@/lib/session";
import { LintFindings } from "./lint-findings";
import { EVENT_LABEL, STATUS_LABEL, type ContractDetail, type LintReport } from "./types";

function Hash({ label, hex }: { label: string; hex: string | null }) {
  if (!hex) return null;
  return (
    <div className="flex items-center justify-between gap-3 py-1.5 text-[12.5px]">
      <span className="text-ink-3">{label}</span>
      <button type="button" title={hex} className="code inline-flex items-center gap-1.5 text-ink-2 hover:text-ink"
        onClick={() => navigator.clipboard.writeText(hex).then(() => toast.success("Fingerprint copied"))}>
        {shortHash(hex, 10)} <Copy className="h-3 w-3" />
      </button>
    </div>
  );
}

function useContractAction(contractId: string | null, path: string, success: string, done: (next: ContractDetail) => void) {
  return useMutation({
    mutationFn: (body?: unknown) => api.post<ContractDetail>(`/contracts/${contractId}/${path}`, body),
    onSuccess: (next) => { done(next); toast.success(success); },
    onError: (e) => toast.error(errorMessage(e)),
  });
}

/** One contract: its wording, the linter's verdict, the signing trail, and the next step. */
export function ContractSheet({ contractId, onClose }: { contractId: string | null; onClose: () => void }) {
  const { can } = useSession();
  const queryClient = useQueryClient();
  const manage = can("payroll.contracts.manage");
  const [withdrawing, setWithdrawing] = useState(false);
  const [reason, setReason] = useState("");

  const detail = useQuery({ queryKey: ["contract", contractId], queryFn: () => api.get<ContractDetail>(`/contracts/${contractId}`), enabled: Boolean(contractId) });
  const c = detail.data;

  const refresh = (next?: ContractDetail) => {
    if (next) queryClient.setQueryData(["contract", contractId], next);
    else void queryClient.invalidateQueries({ queryKey: ["contract", contractId] });
    void queryClient.invalidateQueries({ queryKey: ["contracts"] });
  };
  const finalize = useContractAction(contractId, "finalize", "Final PDF generated and fingerprinted", refresh);
  const send = useContractAction(contractId, "send", "Sent — the signer has been emailed a link", refresh);
  const withdraw = useContractAction(contractId, "withdraw", "Contract withdrawn", refresh);
  const relint = useMutation({
    mutationFn: () => api.post<LintReport>(`/contracts/${contractId}/lint`),
    onSuccess: () => refresh(),
    onError: (e) => toast.error(errorMessage(e)),
  });

  const download = (which: "pdf" | "certificate") =>
    api.download(`/contracts/${contractId}/${which}`, undefined, `${c?.reference ?? "contract"}${which === "pdf" ? "" : "-certificate"}.pdf`)
      .catch((e) => toast.error(errorMessage(e)));

  const blocked = (c?.lint.blocks ?? 0) > 0;
  const open = c && ["sent", "viewed"].includes(c.status);

  return (
    <>
      <Sheet open={Boolean(contractId)} onOpenChange={(next) => !next && onClose()} width="lg"
        title={c ? c.title : "Contract"}
        description={c ? `${c.reference} · ${c.counterparty_name}${c.counterparty_email ? ` · ${c.counterparty_email}` : ""}` : undefined}
        footer={c && manage ? (
          <div className="flex w-full flex-wrap items-center gap-2">
            {["draft", "ready", "sent", "viewed"].includes(c.status) && (
              <Button variant="ghost" icon={<Ban className="h-4 w-4" />} onClick={() => setWithdrawing(true)}>Withdraw</Button>
            )}
            <div className="ml-auto flex gap-2">
              {c.status === "draft" && <Button icon={<RefreshCw className="h-4 w-4" />} loading={relint.isPending} onClick={() => relint.mutate()}>Re-check</Button>}
              {c.status === "draft" && <Button variant="primary" icon={<FileCheck2 className="h-4 w-4" />} disabled={blocked} loading={finalize.isPending} onClick={() => finalize.mutate(undefined)}>Generate final PDF</Button>}
              {c.status === "ready" && <Button variant="primary" icon={<Send className="h-4 w-4" />} disabled={!c.counterparty_email} loading={send.isPending} onClick={() => send.mutate({ provider: "internal_otp" })}>Send for signature</Button>}
            </div>
          </div>
        ) : undefined}>
        {detail.isPending && <div className="space-y-3"><Skeleton className="h-6 w-1/2" /><Skeleton className="h-40 w-full" /></div>}
        {detail.error && <Callout tone="neg" title="Could not load this contract">{errorMessage(detail.error)}</Callout>}
        {c && (
          <div className="space-y-6">
            <div className="flex flex-wrap items-center gap-2">
              <Badge tone={c.status === "signed" ? "pos" : c.status === "draft" || c.status === "ready" ? "neutral" : ["declined", "expired", "withdrawn"].includes(c.status) ? "neg" : "warn"} dot>{STATUS_LABEL[c.status]}</Badge>
              <Badge tone={c.verification_status === "counsel_reviewed" ? "pos" : "warn"}>{c.verification_status === "counsel_reviewed" ? "Counsel reviewed" : "Unverified template"}</Badge>
              <Badge tone="neutral">{c.template.title ?? titleCase(c.template_key)} · v{c.template.version}</Badge>
            </div>

            {c.review_banner && <Callout tone="warn">{c.review_banner}</Callout>}
            {c.status === "ready" && !c.counterparty_email && <Callout tone="warn">Add the signer&apos;s email address before sending.</Callout>}
            {open && <Callout tone="info">Waiting for {c.counterparty_name}. The link expires on {fmtDate(c.expires_at)}.</Callout>}
            {c.close_reason && ["declined", "withdrawn", "expired"].includes(c.status) && <Callout tone="neutral" title="Reason">{c.close_reason}</Callout>}

            {(c.status === "draft" || c.lint.findings.length > 0) && (
              <section className="space-y-2">
                <h3 className="text-[13.5px] font-semibold text-ink">Clause check</h3>
                <LintFindings report={c.lint} />
              </section>
            )}

            {c.signature && (
              <section className="rounded-[12px] border border-pos/30 bg-pos-soft p-4">
                <h3 className="flex items-center gap-2 text-[13.5px] font-semibold text-ink"><CheckCircle2 className="h-4 w-4 text-pos" /> Signed by {c.signature.signer_name}</h3>
                <DescriptionList className="mt-2" items={[
                  { label: "When", value: fmtDateTime(c.signature.signed_at) },
                  { label: "Email confirmed", value: c.signature.signer_email },
                  { label: "Method", value: c.signature.provider === "aadhaar_esp" ? "Aadhaar eSign" : "Email link + one-time code" },
                  ...(c.certificate_id ? [{ label: "Certificate", value: <span className="code">{c.certificate_id}</span> }] : []),
                ]} />
              </section>
            )}

            <section className="space-y-1">
              <h3 className="text-[13.5px] font-semibold text-ink">Document</h3>
              {c.pdf_sha256 ? (
                <div className="rounded-[12px] border border-line bg-surface-2/50 px-4 py-2">
                  <Hash label="Document fingerprint (SHA-256)" hex={c.pdf_sha256} />
                  <Hash label="Certificate fingerprint" hex={c.certificate_sha256} />
                  <div className="flex flex-wrap gap-2 py-2">
                    <Button size="sm" icon={<Download className="h-3.5 w-3.5" />} onClick={() => void download("pdf")}>Document PDF</Button>
                    {c.certificate_sha256 && <Button size="sm" icon={<Download className="h-3.5 w-3.5" />} onClick={() => void download("certificate")}>Completion certificate</Button>}
                  </div>
                </div>
              ) : <p className="text-[13px] text-ink-3">The final PDF is generated when the draft passes the clause check.</p>}
            </section>

            <section>
              <h3 className="mb-2 text-[13.5px] font-semibold text-ink">Wording</h3>
              <ol className="space-y-3">
                {c.clauses.map((clause, i) => (
                  <li key={clause.id} className="text-[13px] leading-relaxed">
                    <div className="flex items-center gap-2 font-medium text-ink">
                      {i + 1}. {clause.title}
                      {(clause.kind === "custom" || clause.kind === "additional") && <Badge tone="info">Your clause</Badge>}
                    </div>
                    <p className="mt-0.5 whitespace-pre-line text-ink-2">{clause.text}</p>
                  </li>
                ))}
              </ol>
            </section>

            <section>
              <h3 className="mb-2 text-[13.5px] font-semibold text-ink">Trail</h3>
              <ol className="relative space-y-3 border-l border-line pl-4">
                {c.events.map((e, i) => (
                  <li key={i} className="text-[13px]">
                    <span className={cn("absolute -left-[5px] mt-1.5 h-2.5 w-2.5 rounded-full", e.kind === "signed" ? "bg-pos" : ["email_mismatch", "otp_failed", "declined"].includes(e.kind) ? "bg-warn" : "bg-line-strong")} />
                    <div className="text-ink">{EVENT_LABEL[e.kind] ?? titleCase(e.kind)}</div>
                    <div className="text-xs text-ink-3">{fmtDateTime(e.at)}{e.actor_kind === "signer" ? " · signer" : ""}{e.ip ? ` · ${e.ip}` : ""}</div>
                  </li>
                ))}
              </ol>
            </section>
          </div>
        )}
      </Sheet>

      <ConfirmDialog open={withdrawing} onOpenChange={setWithdrawing} title={`Withdraw ${c?.title ?? "this contract"}?`}
        description={open ? "The signing link stops working immediately. This cannot be undone." : "The draft is closed and cannot be sent."}
        confirmLabel="Withdraw" busy={withdraw.isPending}
        onConfirm={() => withdraw.mutate({ reason: reason.trim() || null }, { onSuccess: () => { setWithdrawing(false); setReason(""); } })}>
        <Field label="Reason" optional>{(p) => <Textarea {...p} value={reason} onChange={(e) => setReason(e.target.value)} maxLength={1000} rows={2} />}</Field>
      </ConfirmDialog>
    </>
  );
}
