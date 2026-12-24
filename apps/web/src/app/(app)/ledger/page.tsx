"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { BookOpenText, Clock, Plus, Search, ShieldAlert, ShieldCheck } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";
import { toast } from "sonner";
import { EntrySheet } from "@/components/ledger/entry-sheet";
import { JournalForm } from "@/components/ledger/journal-form";
import { ENTRY_TYPES, type JournalRow, type Proposal, type VerifyReport } from "@/components/ledger/types";
import { Button } from "@/components/ui/button";
import { Badge, Card, EmptyState } from "@/components/ui/card";
import { Input, Select } from "@/components/ui/input";
import { Page, PageHeader } from "@/components/ui/page";
import { DataState, Money, Pagination, Table, Td, Th, THead, Tr } from "@/components/ui/table";
import { api, errorMessage, type Page as Paged } from "@/lib/api";
import { fmtDate, titleCase } from "@/lib/format";
import { useSession } from "@/lib/session";

const LIMIT = 50;

function Journal() {
  const { can } = useSession();
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const [q, setQ] = useState("");
  const [search, setSearch] = useState("");
  const [type, setType] = useState("");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [offset, setOffset] = useState(0);
  // `?new=1` (command palette, shortcuts) opens the form on arrival.
  const [formOpen, setFormOpen] = useState(() => params.get("new") === "1");
  const [verifying, setVerifying] = useState(false);
  const entryId = params.get("entry");

  // Debounce the search box. Every filter change goes back to the first page.
  useEffect(() => {
    const t = setTimeout(() => { setSearch(q.trim()); setOffset(0); }, 250);
    return () => clearTimeout(t);
  }, [q]);
  const filter = <T,>(setter: (value: T) => void) => (value: T) => { setter(value); setOffset(0); };

  const journals = useQuery({
    queryKey: ["journals", search, type, from, to, offset],
    queryFn: () => api.get<Paged<JournalRow>>("/ledger/journals", { q: search, entry_type: type, date_from: from, date_to: to, limit: LIMIT, offset }),
    placeholderData: keepPreviousData,
  });
  const pending = useQuery({
    queryKey: ["proposals", "pending"],
    queryFn: () => api.get<{ items: Proposal[] }>("/ledger/proposals", { status: "pending" }),
  });

  const setEntry = (id: string | null) => {
    const next = new URLSearchParams(params.toString());
    next.delete("new");
    if (id) next.set("entry", id); else next.delete("entry");
    router.replace(next.size ? `${pathname}?${next}` : pathname, { scroll: false });
  };

  const verify = async () => {
    setVerifying(true);
    try {
      const report = await api.get<VerifyReport>("/ledger/verify");
      if (report.ok) {
        toast.success("Ledger verified", { description: `${report.ledger.independent.checked} entries re-hashed twice — in the database and independently. Every seal matches.`, icon: <ShieldCheck className="h-4 w-4 text-pos" /> });
      } else {
        toast.error("Ledger integrity check failed", { description: `First mismatch at entry #${report.ledger.independent.first_bad_seq ?? report.ledger.database.first_bad_seq}. A security event has been recorded — open Audit.`, duration: 15_000, icon: <ShieldAlert className="h-4 w-4" /> });
      }
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setVerifying(false);
    }
  };

  const rows = journals.data?.items ?? [];
  const total = journals.data?.total ?? 0;
  const filtered = Boolean(search || type || from || to);
  const pendingCount = pending.data?.items.length ?? 0;

  return (
    <Page>
      <PageHeader
        eyebrow="Books"
        title="Journal"
        description="Every posted entry, newest first. Entries are append-only and sealed into a hash chain."
        actions={
          <>
            <Button icon={<ShieldCheck className="h-4 w-4" />} loading={verifying} onClick={() => void verify()}>Verify chain</Button>
            {can("ledger.journal.create") && <Button variant="primary" icon={<Plus className="h-4 w-4" />} onClick={() => setFormOpen(true)}>New entry</Button>}
          </>
        }
      />

      {pendingCount > 0 && (
        <Link href="/approvals" className="mb-4 flex items-center gap-3 rounded-[12px] border border-warn/30 bg-warn-soft px-4 py-3 text-[13.5px] text-ink hover:brightness-[0.98]">
          <Clock className="h-4 w-4 text-warn" />
          <span><strong className="font-semibold">{pendingCount} {pendingCount === 1 ? "entry is" : "entries are"} waiting for approval</strong> and not yet in the books.</span>
          <span className="ml-auto font-medium text-accent">Review →</span>
        </Link>
      )}

      <Card>
        <div className="flex flex-wrap items-center gap-2 border-b border-line p-3">
          <div className="relative min-w-52 flex-1">
            <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-ink-3" />
            <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search narration" aria-label="Search narration" className="pl-9" maxLength={100} />
          </div>
          <Select value={type} onChange={(e) => filter(setType)(e.target.value)} aria-label="Entry type" className="w-44">
            <option value="">All types</option>
            {ENTRY_TYPES.map((t) => <option key={t} value={t}>{titleCase(t)}</option>)}
          </Select>
          <Input type="date" value={from} onChange={(e) => filter(setFrom)(e.target.value)} aria-label="From date" className="w-40" />
          <Input type="date" value={to} onChange={(e) => filter(setTo)(e.target.value)} aria-label="To date" className="w-40" />
        </div>

        <DataState
          loading={journals.isPending}
          error={journals.error}
          onRetry={() => void journals.refetch()}
          empty={rows.length === 0}
          emptyState={
            filtered ? (
              <EmptyState icon={<Search className="h-5 w-5" />} title="No entries match" description="Try a wider date range or a different search." />
            ) : (
              <EmptyState icon={<BookOpenText className="h-5 w-5" />} title="Your ledger is empty"
                description="Capture an expense by voice, or post your first journal entry. Opening balances can be brought in from Periods & close."
                action={can("ledger.journal.create") ? <Button variant="primary" icon={<Plus className="h-4 w-4" />} onClick={() => setFormOpen(true)}>New entry</Button> : undefined} />
            )
          }
        >
          <Table>
            <THead>
              <tr><Th className="w-16">#</Th><Th className="w-28">Date</Th><Th>Narration</Th><Th>Source</Th><Th num>Amount</Th></tr>
            </THead>
            <tbody>
              {rows.map((row) => (
                <Tr key={row.id} interactive onClick={() => setEntry(row.id)} aria-label={`Entry ${row.seq}: ${row.narration}`}>
                  <Td num muted className="text-left">{row.seq}</Td>
                  <Td className="whitespace-nowrap text-ink-2">{fmtDate(row.entry_date)}</Td>
                  <Td>
                    <span className={row.is_reversed ? "text-ink-3 line-through decoration-ink-3/50" : "text-ink"}>{row.narration}</span>
                    <span className="ml-2 inline-flex gap-1.5 align-middle">
                      {row.entry_type !== "standard" && <Badge tone={row.entry_type === "reversal" ? "warn" : "neutral"}>{titleCase(row.entry_type)}</Badge>}
                      {row.is_reversed && <Badge tone="neg">Reversed</Badge>}
                    </span>
                  </Td>
                  <Td muted className="whitespace-nowrap">{row.source_type ? titleCase(row.source_type) : "—"}{row.created_by_name ? ` · ${row.created_by_name.split(" ")[0]}` : ""}</Td>
                  <Td num><Money value={row.total_minor} /></Td>
                </Tr>
              ))}
            </tbody>
          </Table>
          <Pagination total={total} limit={LIMIT} offset={offset} onChange={setOffset} />
        </DataState>
      </Card>

      <EntrySheet entryId={entryId} onClose={() => setEntry(null)} onNavigate={setEntry} />
      <JournalForm open={formOpen && can("ledger.journal.create")} onOpenChange={(open) => { setFormOpen(open); if (!open && params.get("new")) setEntry(entryId); }} onPosted={setEntry} />
    </Page>
  );
}

export default function LedgerPage() {
  return <Suspense><Journal /></Suspense>;
}
