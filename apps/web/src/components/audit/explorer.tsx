"use client";

import { keepPreviousData, useMutation, useQuery } from "@tanstack/react-query";
import { Dices, Download, FileSearch, ShieldCheck, ShieldX } from "lucide-react";
import { useEffect, useState } from "react";
import { toast } from "sonner";
import { EntrySheet } from "@/components/ledger/entry-sheet";
import { Fact } from "@/components/org/shared";
import { Button } from "@/components/ui/button";
import { Callout, Card, CardHeader, EmptyState } from "@/components/ui/card";
import { Field, Input, Select } from "@/components/ui/input";
import { Sheet } from "@/components/ui/overlay";
import { PlainFacts } from "@/components/ui/plain-facts";
import { DataState, Money, Pagination, Table, Td, Th, THead, Tr } from "@/components/ui/table";
import { api, errorMessage, type Page as Paged } from "@/lib/api";
import { fmtDate, fmtDateTime, shortHash, todayIST } from "@/lib/format";
import { LogList } from "./findings";
import { auditKeys, humanKey, type ChainReport, type LogRow, type Sample } from "./types";

const LIMIT = 50;

export function ChainCheck() {
  const verify = useMutation({ mutationFn: () => api.get<ChainReport>("/audit/verify-chains"), onError: (e) => toast.error(errorMessage(e)) });
  const r = verify.data;
  return (
    <Card>
      <CardHeader title="Tamper check" description="Recomputes the ledger and audit-log hash chains from the first record, in the database and independently."
        action={<Button size="sm" icon={<ShieldCheck className="h-3.5 w-3.5" />} loading={verify.isPending} onClick={() => verify.mutate()}>Verify now</Button>} />
      {r && (
        <div className="grid gap-3 px-5 pb-5 sm:grid-cols-2">
          {([["Ledger", r.ledger], ["Audit log", r.audit_log]] as const).map(([label, c]) => (
            <Callout key={label} tone={c.ok ? "pos" : "neg"} icon={c.ok ? <ShieldCheck className="h-4 w-4" /> : <ShieldX className="h-4 w-4" />}
              title={`${label}: ${c.ok ? "intact" : "broken"}`}>
              {c.checked} records checked{c.ok ? "" : ` · first bad record #${c.first_bad_seq}${c.reason ? ` — ${c.reason}` : ""}`}
              {c.head_hash && <span className="code mt-0.5 block text-xs">head {shortHash(c.head_hash, 12)}</span>}
            </Callout>
          ))}
        </div>
      )}
    </Card>
  );
}

export function ExplorerTab() {
  const [typedPrefix, setTypedPrefix] = useState("");
  const [prefix, setPrefix] = useState("");
  const [subjectType, setSubjectType] = useState("");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [offset, setOffset] = useState(0);
  const [open, setOpen] = useState<LogRow | null>(null);
  const [exporting, setExporting] = useState(false);
  useEffect(() => {
    const t = setTimeout(() => { setPrefix(typedPrefix.trim()); setOffset(0); }, 300);
    return () => clearTimeout(t);
  }, [typedPrefix]);
  const query = { action_prefix: prefix, subject_type: subjectType, date_from: from, date_to: to };
  const list = useQuery({
    queryKey: auditKeys.log({ ...query, offset }),
    queryFn: () => api.get<Paged<LogRow>>("/audit/log", { ...query, limit: LIMIT, offset }),
    placeholderData: keepPreviousData,
  });
  const rows = list.data?.items ?? [];
  const exportCsv = async () => {
    setExporting(true);
    try { await api.download("/audit/log/export", query, "audit-log.csv"); } catch (e) { toast.error(errorMessage(e)); } finally { setExporting(false); }
  };
  return (
    <div className="space-y-5">
      <ChainCheck />
      <Card>
        <CardHeader title="Audit log" description="Every change anyone made, in order, each record sealed to the one before it."
          action={<Button size="sm" icon={<Download className="h-3.5 w-3.5" />} loading={exporting} onClick={() => void exportCsv()}>Export CSV</Button>} />
        <div className="flex flex-wrap items-end gap-2 border-y border-line px-5 py-3">
          <Input aria-label="Action starts with" className="w-48" placeholder="Action, e.g. ledger." value={typedPrefix} onChange={(e) => setTypedPrefix(e.target.value)} />
          <Select aria-label="Subject type" className="w-48" value={subjectType} onChange={(e) => { setSubjectType(e.target.value); setOffset(0); }}>
            <option value="">Any subject</option>
            {["journal_entry", "approval_request", "membership", "bill", "invoice", "payroll_run", "expense_claim", "salary_advance", "audit_finding", "workflow", "connector"].map((s) => <option key={s} value={s}>{humanKey(s)}</option>)}
          </Select>
          <Input aria-label="From date" type="date" className="w-40" value={from} onChange={(e) => { setFrom(e.target.value); setOffset(0); }} />
          <Input aria-label="To date" type="date" className="w-40" value={to} onChange={(e) => { setTo(e.target.value); setOffset(0); }} />
        </div>
        <DataState loading={list.isPending} error={list.error} onRetry={() => list.refetch()} empty={rows.length === 0}
          emptyState={<EmptyState icon={<FileSearch className="h-6 w-6" />} title="No records match" description="Clear a filter to see more." />}>
          <Table>
            <THead><tr><Th num>#</Th><Th>When</Th><Th>Who</Th><Th>Action</Th><Th>Subject</Th><Th>Seal</Th></tr></THead>
            <tbody>
              {rows.map((r) => (
                <Tr key={r.id} interactive onClick={() => setOpen(r)} aria-label={`Open audit record ${r.seq}`}>
                  <Td num muted>{r.seq}</Td>
                  <Td className="whitespace-nowrap">{fmtDateTime(r.at)}</Td>
                  <Td>{r.actor_name ?? humanKey(r.actor_kind)}</Td>
                  <Td><span className="code text-xs text-ink">{r.action}</span></Td>
                  <Td muted>{r.subject_type ? humanKey(r.subject_type) : "—"}</Td>
                  <Td><span className="code text-xs text-ink-3">{shortHash(r.hash)}</span></Td>
                </Tr>
              ))}
            </tbody>
          </Table>
          <Pagination total={list.data?.total ?? 0} limit={LIMIT} offset={offset} onChange={setOffset} />
        </DataState>
      </Card>
      <LogSheet row={open} onClose={() => setOpen(null)} />
    </div>
  );
}

function LogSheet({ row, onClose }: { row: LogRow | null; onClose: () => void }) {
  const history = useQuery({
    queryKey: auditKeys.subject(row?.subject_type ?? null, row?.subject_id ?? null),
    queryFn: () => api.get<Paged<LogRow>>(`/audit/log/subjects/${encodeURIComponent(row!.subject_type!)}/${encodeURIComponent(row!.subject_id!)}`),
    enabled: Boolean(row?.subject_type && row?.subject_id),
  });
  return (
    <Sheet open={Boolean(row)} onOpenChange={(o) => { if (!o) onClose(); }} title={row ? row.action : "Audit record"} description={row ? `#${row.seq} · ${fmtDateTime(row.at)}` : undefined}>
      {row && (
        <div className="space-y-5">
          <dl className="grid grid-cols-2 gap-4">
            <Fact label="Who">{row.actor_name ?? humanKey(row.actor_kind)}</Fact>
            <Fact label="From">{row.ip ?? "—"}</Fact>
            <Fact label="Subject">{row.subject_type ? humanKey(row.subject_type) : "—"}{row.subject_id && <span className="code block text-xs text-ink-3">{row.subject_id}</span>}</Fact>
            <Fact label="Request">{row.request_id ? <span className="code text-xs">{row.request_id}</span> : "—"}</Fact>
            <Fact label="Seal" className="col-span-2"><span className="code break-all text-xs">{row.hash}</span></Fact>
          </dl>
          {row.detail && Object.keys(row.detail).length > 0 && (
            <section>
              <h3 className="eyebrow mb-1.5">Detail</h3>
              <PlainFacts data={row.detail} />
            </section>
          )}
          {row.subject_type && row.subject_id && (
            <section>
              <h3 className="eyebrow mb-1.5">Everything that happened to this {humanKey(row.subject_type).toLowerCase()}</h3>
              <DataState loading={history.isPending} error={history.error} empty={false} emptyState={null}><LogList items={history.data?.items ?? []} /></DataState>
            </section>
          )}
        </div>
      )}
    </Sheet>
  );
}

export function SamplingTab() {
  const [from, setFrom] = useState(() => todayIST(-90));
  const [to, setTo] = useState(() => todayIST());
  const [size, setSize] = useState("25");
  const [method, setMethod] = useState<"monetary_unit" | "random">("monetary_unit");
  const [seed, setSeed] = useState("");
  const [entry, setEntry] = useState<string | null>(null);
  const draw = useMutation({
    mutationFn: () => api.get<Sample>("/audit/sample", { date_from: from, date_to: to, size: Number(size), method, seed: seed.trim() || undefined }),
    onError: (e) => toast.error(errorMessage(e)),
  });
  const s = draw.data;
  const validSize = /^\d+$/.test(size) && Number(size) >= 1 && Number(size) <= 500;
  return (
    <div className="space-y-4">
      <Card>
        <CardHeader title="Draw a sample" description="Pick posted entries for testing. The same seed always gives the same selection, so a reviewer can reproduce it." />
        <div className="flex flex-wrap items-end gap-3 px-5 pb-5">
          <Field label="From">{(p) => <Input {...p} type="date" value={from} max={to} onChange={(e) => setFrom(e.target.value)} />}</Field>
          <Field label="To">{(p) => <Input {...p} type="date" value={to} min={from} onChange={(e) => setTo(e.target.value)} />}</Field>
          <Field label="Size">{(p) => <Input {...p} className="num w-24" inputMode="numeric" value={size} onChange={(e) => setSize(e.target.value)} />}</Field>
          <Field label="Method">{(p) => <Select {...p} value={method} onChange={(e) => setMethod(e.target.value as "monetary_unit" | "random")}><option value="monetary_unit">Monetary unit (larger amounts likelier)</option><option value="random">Simple random</option></Select>}</Field>
          <Field label="Seed" optional>{(p) => <Input {...p} className="code w-40" value={seed} maxLength={64} onChange={(e) => setSeed(e.target.value)} placeholder="random" />}</Field>
          <Button variant="primary" icon={<Dices className="h-4 w-4" />} disabled={!validSize || !from || !to} loading={draw.isPending} onClick={() => draw.mutate()}>Draw</Button>
        </div>
      </Card>
      {s && (
        <Card>
          <CardHeader title={`${s.sample_size} of ${s.population_size} entries`} description={<>Population <Money value={s.population_total_minor} /> · seed <span className="code">{s.seed}</span> · digest <span className="code">{shortHash(s.selection_digest, 10)}</span></>} />
          {s.items.length === 0 ? <p className="px-5 pb-5 text-sm text-ink-3">No posted entries in this range.</p> : (
            <Table>
              <THead><tr><Th num>#</Th><Th>Date</Th><Th>Narration</Th><Th num>Amount</Th></tr></THead>
              <tbody>
                {s.items.map((i) => (
                  <Tr key={i.id} interactive onClick={() => setEntry(i.id)} aria-label={`Open entry ${i.seq}`}>
                    <Td num muted>{i.seq}</Td><Td>{fmtDate(i.entry_date)}</Td><Td className="text-ink">{i.narration}</Td><Td num><Money value={i.amount_minor} /></Td>
                  </Tr>
                ))}
              </tbody>
            </Table>
          )}
        </Card>
      )}
      <EntrySheet entryId={entry} onClose={() => setEntry(null)} onNavigate={setEntry} />
    </div>
  );
}
