"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ExternalLink, ScrollText, Search, ShieldCheck } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Badge, Callout, Card, EmptyState } from "@/components/ui/card";
import { Field, Input, Select, Textarea } from "@/components/ui/input";
import { Segmented, Sheet } from "@/components/ui/overlay";
import { DescriptionList } from "@/components/ui/page";
import { DataState, Table, Td, Th, THead, Tr } from "@/components/ui/table";
import { api, errorMessage } from "@/lib/api";
import { fmtDate, fmtDateTime } from "@/lib/format";
import { useSession } from "@/lib/session";
import type { ChunkDetail, CorpusChunk } from "./types";

const STATUS_TONE: Record<string, "pos" | "warn" | "neg" | "neutral" | "info"> = {
  verified: "pos",
  attested: "info",
  disputed: "neg",
  unverified: "warn",
  stale: "warn",
  superseded: "neutral",
};

const STATUS_LABEL: Record<string, string> = {
  attested: "Confirmed by your CA",
  disputed: "Disputed by your CA",
};

export function ChunkStatus({ status }: { status: string }) {
  return <Badge tone={STATUS_TONE[status] ?? "warn"}>{STATUS_LABEL[status] ?? status.charAt(0).toUpperCase() + status.slice(1)}</Badge>;
}

/** Versioned Indian acts and rules the copilot grounds its answers in, with per-workspace CA attestations. */
export function CorpusBrowser() {
  const [q, setQ] = useState("");
  const [search, setSearch] = useState("");
  const [regime, setRegime] = useState("");
  const [open, setOpen] = useState<string | null>(null);

  const corpus = useQuery({
    queryKey: ["compliance", "corpus", { search, regime }],
    queryFn: () => api.get<{ items: CorpusChunk[]; total: number }>("/copilot/corpus", { q: search || undefined, regime: regime || undefined }),
  });
  // The regime filter lists what the unfiltered corpus holds, so it doesn't collapse once filtered.
  const all = useQuery({ queryKey: ["compliance", "corpus", "regimes"], queryFn: () => api.get<{ items: CorpusChunk[] }>("/copilot/corpus") });
  const regimes = [...new Map((all.data?.items ?? []).map((c) => [c.regime, c.regime_label])).entries()].sort((a, b) => a[1].localeCompare(b[1]));
  const items = corpus.data?.items ?? [];

  return (
    <Card>
      <form
        className="flex flex-wrap items-end gap-2 border-b border-line p-3"
        onSubmit={(e) => {
          e.preventDefault();
          setSearch(q.trim());
        }}
      >
        <div className="relative min-w-[220px] flex-1">
          <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-ink-3" aria-hidden="true" />
          <Input aria-label="Search the corpus" className="pl-9" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search: gratuity, ITC, advance tax…" />
        </div>
        <Select aria-label="Regime" className="w-56" value={regime} onChange={(e) => setRegime(e.target.value)}>
          <option value="">All regimes</option>
          {regimes.map(([code, label]) => <option key={code} value={code}>{label}</option>)}
        </Select>
        <Button type="submit">Search</Button>
        {(search || regime) && <Button type="button" variant="ghost" onClick={() => { setQ(""); setSearch(""); setRegime(""); }}>Clear</Button>}
      </form>
      <DataState
        loading={corpus.isPending}
        error={corpus.error}
        onRetry={() => corpus.refetch()}
        empty={items.length === 0}
        emptyState={<EmptyState icon={<ScrollText className="h-6 w-6" />} title={search || regime ? "Nothing matches" : "No corpus entries"} description={search || regime ? "Try a different word or regime." : "Versioned Indian acts and rules appear here."} />}
      >
        <Table>
          <THead>
            <tr><Th>Regime</Th><Th>Provision</Th><Th>Section</Th><Th>In force</Th><Th>Status</Th></tr>
          </THead>
          <tbody>
            {items.map((c) => (
              <Tr key={c.id} interactive onClick={() => setOpen(c.id)}>
                <Td muted>{c.regime_label}</Td>
                <Td className="font-medium text-ink">
                  <button type="button" className="text-left hover:underline" onClick={(e) => { e.stopPropagation(); setOpen(c.id); }}>{c.title}</button>
                </Td>
                <Td muted>{c.section_ref}</Td>
                <Td className="whitespace-nowrap">{fmtDate(c.effective_from)}{c.effective_to ? ` – ${fmtDate(c.effective_to)}` : " onwards"}</Td>
                <Td>
                  <div className="flex flex-wrap gap-1.5">
                    <ChunkStatus status={c.effective_status} />
                    {c.conflicting_rulings && <Badge tone="warn">Conflicting rulings</Badge>}
                  </div>
                </Td>
              </Tr>
            ))}
          </tbody>
        </Table>
      </DataState>
      <ChunkSheet id={open} onOpenChange={(o) => !o && setOpen(null)} />
    </Card>
  );
}

function ChunkSheet({ id, onOpenChange }: { id: string | null; onOpenChange: (open: boolean) => void }) {
  const { can } = useSession();
  const chunk = useQuery({ queryKey: ["compliance", "corpus", "chunk", id], queryFn: () => api.get<ChunkDetail>(`/copilot/corpus/${id}`), enabled: id !== null });
  const c = chunk.data;
  return (
    <Sheet open={id !== null} onOpenChange={onOpenChange} title={c?.title ?? "Provision"} description={c ? `${c.act_or_rule} · ${c.section_ref}` : undefined} width="lg">
      {!c ? (
        <p className="text-sm text-ink-3">{chunk.error ? errorMessage(chunk.error) : "Loading…"}</p>
      ) : (
        <div className="space-y-5">
          <div className="flex flex-wrap gap-1.5">
            <ChunkStatus status={c.effective_status} />
            {c.conflicting_rulings && <Badge tone="warn">Conflicting rulings</Badge>}
            {!c.is_current && <Badge tone="neutral">Older version</Badge>}
          </div>
          <p className="whitespace-pre-wrap text-[13.5px] leading-relaxed text-ink">{c.content}</p>
          {c.notes && <p className="text-xs text-ink-3">{c.notes}</p>}
          <DescriptionList
            items={[
              { label: "Authority", value: c.authority },
              { label: "Applies in", value: c.jurisdiction_state === "IN" ? "All of India" : c.jurisdiction_state },
              { label: "In force", value: `${fmtDate(c.effective_from)}${c.effective_to ? ` – ${fmtDate(c.effective_to)}` : " onwards"}` },
              { label: "Version", value: c.version },
              { label: "Source", value: c.source_url ? <a className="inline-flex items-center gap-1 text-accent hover:underline" href={c.source_url} target="_blank" rel="noopener noreferrer">{c.source_ref ?? c.source_url}<ExternalLink className="h-3 w-3" aria-hidden="true" /></a> : c.source_ref ?? "—" },
            ]}
          />
          <section>
            <h3 className="mb-2 text-[13px] font-medium text-ink">Reviews by your CA</h3>
            {c.attestations.length === 0 ? (
              <p className="text-[13px] text-ink-3">No one in this workspace has reviewed this provision yet.</p>
            ) : (
              <ul className="space-y-2">
                {c.attestations.map((a) => (
                  <li key={a.id} className="rounded-[10px] border border-line bg-surface-2/50 p-3 text-[13px]">
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-medium text-ink">{a.reviewer_name} <span className="font-normal text-ink-3">· M.No. {a.icai_membership_no}</span></span>
                      <Badge tone={a.status === "confirmed" ? "pos" : "neg"}>{a.status}</Badge>
                    </div>
                    <p className="mt-1 text-xs text-ink-3">{fmtDateTime(a.created_at)} · version {a.chunk_version}{a.chunk_version !== c.version ? " (older text)" : ""}</p>
                    {a.note && <p className="mt-1 text-ink-2">{a.note}</p>}
                  </li>
                ))}
              </ul>
            )}
          </section>
          {can("copilot.corpus.manage") && c.is_current && <AttestForm chunk={c} />}
        </div>
      )}
    </Sheet>
  );
}

function AttestForm({ chunk }: { chunk: ChunkDetail }) {
  const qc = useQueryClient();
  const [status, setStatus] = useState<"confirmed" | "disputed">("confirmed");
  const [name, setName] = useState("");
  const [membership, setMembership] = useState("");
  const [note, setNote] = useState("");
  const badNo = membership !== "" && !/^\d{5,6}$/.test(membership);
  const needsNote = status === "disputed" && note.trim().length === 0;
  const valid = name.trim().length >= 2 && /^\d{5,6}$/.test(membership) && !needsNote;

  const attest = useMutation({
    mutationFn: () => api.post(`/copilot/corpus/${chunk.id}/attestations`, { status, reviewer_name: name.trim(), icai_membership_no: membership, note: note.trim() || null }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["compliance", "corpus"] });
      toast.success(status === "confirmed" ? "Provision confirmed" : "Provision disputed");
      setName(""); setMembership(""); setNote("");
    },
    onError: (e) => toast.error(errorMessage(e)),
  });

  return (
    <form
      className="space-y-3 rounded-[12px] border border-line p-4"
      onSubmit={(e) => {
        e.preventDefault();
        if (valid) attest.mutate();
      }}
    >
      <h3 className="flex items-center gap-2 text-[13px] font-medium text-ink"><ShieldCheck className="h-4 w-4" aria-hidden="true" />Record a CA review</h3>
      <Callout tone="info" title="Applies to this workspace only">
        A confirmation lets the copilot treat this text as checked for your answers. It does not change the shared corpus, and it needs your authenticator code.
      </Callout>
      <Segmented<"confirmed" | "disputed"> value={status} onChange={setStatus} size="sm" options={[{ value: "confirmed", label: "Confirm" }, { value: "disputed", label: "Dispute" }]} />
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Chartered Accountant">{(p) => <Input {...p} value={name} maxLength={160} onChange={(e) => setName(e.target.value)} />}</Field>
        <Field label="ICAI membership no." error={badNo ? "5 or 6 digits" : undefined}>{(p) => <Input {...p} inputMode="numeric" value={membership} maxLength={6} onChange={(e) => setMembership(e.target.value.trim())} />}</Field>
      </div>
      <Field label="Note" optional={status === "confirmed"} hint={status === "disputed" ? "Say what is wrong so the copilot can flag it." : undefined}>
        {(p) => <Textarea {...p} rows={2} value={note} maxLength={2000} onChange={(e) => setNote(e.target.value)} />}
      </Field>
      <div className="flex justify-end">
        <Button type="submit" variant={status === "confirmed" ? "primary" : "danger"} loading={attest.isPending} disabled={!valid}>
          {status === "confirmed" ? "Confirm provision" : "Dispute provision"}
        </Button>
      </div>
    </form>
  );
}
