"use client";

import { Problem } from "@/components/report/problem";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { FileSearch, FileSignature, Plus, Search, ShieldCheck, ShieldX } from "lucide-react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";
import { ContractSheet } from "@/components/contracts/contract-sheet";
import { NewContractDialog } from "@/components/contracts/new-contract";
import { STATUS_LABEL, type ContractRow, type ContractStatus, type VerifyResult } from "@/components/contracts/types";
import { Button } from "@/components/ui/button";
import { Badge, Callout, Card, EmptyState } from "@/components/ui/card";
import { Input, Select } from "@/components/ui/input";
import { Dialog } from "@/components/ui/overlay";
import { Page, PageHeader } from "@/components/ui/page";
import { DataState, Pagination, Table, Td, Th, THead, Tr } from "@/components/ui/table";
import { api, errorMessage, type Page as Paged } from "@/lib/api";
import { fmtDate, titleCase } from "@/lib/format";
import { useSession } from "@/lib/session";

const LIMIT = 50;
const STATUS_TONE: Record<ContractStatus, "neutral" | "pos" | "neg" | "warn" | "info"> = {
  draft: "neutral", ready: "info", sent: "warn", viewed: "warn", signed: "pos", declined: "neg", expired: "neg", withdrawn: "neutral",
};

function VerifyDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) {
  const [result, setResult] = useState<VerifyResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const check = async (file: File) => {
    setBusy(true);
    setError(null);
    setResult(null);
    try {
      const form = new FormData();
      form.append("file", file, file.name);
      setResult(await api.upload<VerifyResult>("/contracts/verify", form));
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Dialog open={open} onOpenChange={(next) => { if (!next) { setResult(null); setError(null); } onOpenChange(next); }} size="sm"
      title="Check a signed PDF" description="Is this file exactly the document that was signed here? Any change — even one character — makes the check fail.">
      <div className="space-y-4">
        <label className="flex cursor-pointer flex-col items-center gap-2 rounded-[12px] border border-dashed border-line-strong px-4 py-8 text-center text-sm text-ink-2 hover:border-ink-3">
          <FileSearch className="h-6 w-6 text-ink-3" />
          {busy ? "Checking…" : "Choose a PDF"}
          <input type="file" accept="application/pdf" className="sr-only" onChange={(e) => { const f = e.target.files?.[0]; e.target.value = ""; if (f) void check(f); }} />
        </label>
        {error && <Problem className="text-[13px] text-neg">{error}</Problem>}
        {result && (
          <Callout tone={result.match ? "pos" : "neg"} icon={result.match ? <ShieldCheck className="h-4 w-4" /> : <ShieldX className="h-4 w-4" />}
            title={result.match ? (result.matched_as === "completion_certificate" ? "Genuine completion certificate" : "Genuine signed document") : "No match"}>
            {result.detail}
            {result.contract && <span className="mt-1 block text-ink-3">{result.contract.reference} · {result.contract.title}</span>}
          </Callout>
        )}
      </div>
    </Dialog>
  );
}

function Contracts() {
  const { can } = useSession();
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const openId = params.get("open");
  const [q, setQ] = useState("");
  const [search, setSearch] = useState("");
  const [status, setStatus] = useState("");
  const [offset, setOffset] = useState(0);
  const [creating, setCreating] = useState(false);
  const [verifying, setVerifying] = useState(false);

  useEffect(() => {
    const t = setTimeout(() => { setSearch(q.trim()); setOffset(0); }, 250);
    return () => clearTimeout(t);
  }, [q]);

  const contracts = useQuery({
    queryKey: ["contracts", search, status, offset],
    queryFn: () => api.get<Paged<ContractRow>>("/contracts", { q: search, status, limit: LIMIT, offset }),
    placeholderData: keepPreviousData,
  });
  const setOpen = (id: string | null) => {
    const next = new URLSearchParams(params.toString());
    if (id) next.set("open", id); else next.delete("open");
    router.replace(next.size ? `${pathname}?${next}` : pathname, { scroll: false });
  };

  const rows = contracts.data?.items ?? [];
  const filtered = Boolean(search || status);

  return (
    <Page>
      <PageHeader eyebrow="People" title="Contracts & e-sign"
        description="Offer letters, employment agreements, advance and cost-recovery addenda, and NDAs — from locked templates, checked against Indian Contract Act §27, signed with an emailed one-time code."
        actions={<>
          <Button icon={<FileSearch className="h-4 w-4" />} onClick={() => setVerifying(true)}>Check a PDF</Button>
          {can("payroll.contracts.manage") && <Button variant="primary" icon={<Plus className="h-4 w-4" />} onClick={() => setCreating(true)}>New contract</Button>}
        </>} />

      <Callout className="mb-5" tone="warn" title="Templates ship unverified">
        The built-in wording is a careful starting point, not legal advice. Have qualified counsel review each template; record the review under the template to remove this label.
      </Callout>

      <Card>
        <div className="flex flex-wrap items-center gap-2 border-b border-line p-3">
          <div className="relative min-w-52 flex-1">
            <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-ink-3" />
            <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search title, signer or reference" aria-label="Search contracts" className="pl-9" maxLength={100} />
          </div>
          <Select value={status} onChange={(e) => { setStatus(e.target.value); setOffset(0); }} aria-label="Status" className="w-48">
            <option value="">All statuses</option>
            {(Object.keys(STATUS_LABEL) as ContractStatus[]).map((s) => <option key={s} value={s}>{STATUS_LABEL[s]}</option>)}
          </Select>
        </div>
        <DataState loading={contracts.isPending} error={contracts.error} onRetry={() => void contracts.refetch()} empty={rows.length === 0}
          emptyState={filtered ? <EmptyState icon={<Search className="h-5 w-5" />} title="No contracts match" /> : (
            <EmptyState icon={<FileSignature className="h-5 w-5" />} title="No contracts yet"
              description="Draft an offer letter from a template. The wording is checked before it can be sent, and the candidate signs with a code sent to their email."
              action={can("payroll.contracts.manage") ? <Button variant="primary" icon={<Plus className="h-4 w-4" />} onClick={() => setCreating(true)}>New contract</Button> : undefined} />
          )}>
          <Table>
            <THead><tr><Th>Reference</Th><Th>Title</Th><Th>Signer</Th><Th>Clause check</Th><Th>Status</Th><Th>Updated</Th></tr></THead>
            <tbody>
              {rows.map((c) => (
                <Tr key={c.id} interactive onClick={() => setOpen(c.id)} aria-label={`${c.title}, ${STATUS_LABEL[c.status]}`}>
                  <Td muted className="code whitespace-nowrap text-[12.5px]">{c.reference}</Td>
                  <Td><span className="text-ink">{c.title}</span><span className="block text-xs text-ink-3">{titleCase(c.category)}</span></Td>
                  <Td>{c.counterparty_name}</Td>
                  <Td><Badge tone={c.linter_status === "pass" ? "pos" : c.linter_status === "warning" ? "warn" : "neg"}>{c.linter_status === "pass" ? "Clear" : c.linter_status === "warning" ? "Review" : "Blocked"}</Badge></Td>
                  <Td><Badge tone={STATUS_TONE[c.status]} dot>{STATUS_LABEL[c.status]}</Badge></Td>
                  <Td muted className="whitespace-nowrap">{fmtDate(c.signed_at ?? c.sent_at ?? c.created_at)}</Td>
                </Tr>
              ))}
            </tbody>
          </Table>
          <Pagination total={contracts.data?.total ?? 0} limit={LIMIT} offset={offset} onChange={setOffset} />
        </DataState>
      </Card>

      <ContractSheet contractId={openId} onClose={() => setOpen(null)} />
      <NewContractDialog open={creating} onOpenChange={setCreating} onCreated={(id) => setOpen(id)} />
      <VerifyDialog open={verifying} onOpenChange={setVerifying} />
    </Page>
  );
}

export default function ContractsPage() {
  return <Suspense><Contracts /></Suspense>;
}
