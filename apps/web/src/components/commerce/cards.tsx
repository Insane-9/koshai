"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import { AlertTriangle, BellOff, CheckCircle2, CreditCard, FileUp, Link2, Plus, Receipt, RefreshCw, Repeat, Undo2, Unlink } from "lucide-react";
import { useRef, useState, type FormEvent } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Badge, Callout, Card, CardHeader, EmptyState, StatusBadge } from "@/components/ui/card";
import { Meter } from "@/components/ui/charts";
import { Checkbox, Field, Input, MoneyInput, Select } from "@/components/ui/input";
import { Dialog, Menu, MenuContent, MenuItem, MenuTrigger, Segmented } from "@/components/ui/overlay";
import { DataState, Money, Pagination, Table, Td, Th, THead, Tr } from "@/components/ui/table";
import { LockHint, lockIcon } from "@/components/org/shared";
import { api, ApiError, errorMessage, type Page as Paged } from "@/lib/api";
import { fmtDate, todayIST } from "@/lib/format";
import { useSession } from "@/lib/session";
import { AccountSelect, FormError, formErrors, isCashAccount, isSpendAccount, useCommerceSync } from "./shared";
import { commerceKeys, type Card as CardT, type CardAlert, type CardTxn, type StatementImport, type Subscription } from "./types";

const MANAGE = "commerce.cards.manage";

/* ---------------------------------- registry --------------------------------- */

export function CardsRegistry() {
  const { can } = useSession();
  const sync = useCommerceSync();
  const cards = useQuery({ queryKey: commerceKeys.cards, queryFn: () => api.get<Paged<CardT>>("/cards") });
  const [creating, setCreating] = useState(false);
  const [importing, setImporting] = useState<CardT | null>(null);
  const [paying, setPaying] = useState<CardT | null>(null);
  const reconcile = useMutation({
    mutationFn: (id: string) => api.post<{ matched?: number; suggested?: number }>(`/cards/${id}/reconcile`),
    onSuccess: (r) => { sync(); toast.success("Matching re-run", { description: r && typeof r === "object" ? `${r.matched ?? 0} matched, ${r.suggested ?? 0} suggested` : undefined }); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const list = cards.data?.items ?? [];

  return (
    <div className="space-y-4">
      <Callout tone="info" title="Only the last four digits are ever stored">Full card numbers are refused everywhere — in forms, memos and imported statements.</Callout>
      <div className="flex justify-end">{can(MANAGE) && <Button size="sm" variant="primary" icon={<Plus className="h-3.5 w-3.5" />} onClick={() => setCreating(true)}>Add card</Button>}</div>
      <DataState loading={cards.isPending} error={cards.error} onRetry={() => void cards.refetch()} empty={list.length === 0}
        emptyState={<Card><EmptyState icon={<CreditCard className="h-6 w-6" />} title="No cards yet" description="Add a company card, then import its statement to reconcile spend against bills and receipts." /></Card>}>
        <div className="grid gap-4 md:grid-cols-2">
          {list.map((c) => (
            <Card key={c.id} className="p-5">
              <div className="flex items-start justify-between gap-3">
                <div>
                  <div className="flex items-center gap-2 font-medium text-ink">{c.nickname}{c.status !== "active" && <StatusBadge status={c.status} />}</div>
                  <div className="font-mono text-[13px] text-ink-3">{c.masked_number} · {c.issuer} · {c.network.toUpperCase()}</div>
                  {c.holder_full_name || c.holder_name ? <div className="text-xs text-ink-3">Held by {c.holder_full_name ?? c.holder_name}</div> : null}
                </div>
                {can(MANAGE) && c.status === "active" && (
                  <Menu>
                    <MenuTrigger asChild><Button size="sm" variant="ghost">Actions</Button></MenuTrigger>
                    <MenuContent>
                      <MenuItem onSelect={() => setImporting(c)}><FileUp className="h-4 w-4" /> Import statement</MenuItem>
                      <MenuItem onSelect={() => reconcile.mutate(c.id)}><RefreshCw className="h-4 w-4" /> Re-run matching</MenuItem>
                      <MenuItem onSelect={() => setPaying(c)}><CheckCircle2 className="h-4 w-4" /> Record bill payment</MenuItem>
                    </MenuContent>
                  </Menu>
                )}
              </div>
              <div className="mt-4 grid grid-cols-2 gap-3 text-sm">
                <div><div className="eyebrow">Outstanding</div><div className="num text-lg text-ink"><Money value={c.balance_minor} /></div></div>
                <div><div className="eyebrow">Available</div><div className="num text-lg text-ink">{c.available_minor !== null ? <Money value={c.available_minor} /> : "—"}</div></div>
              </div>
              {c.credit_limit_minor !== null && c.utilisation_bps !== null && (
                <div className="mt-3"><Meter value={c.utilisation_bps} max={10000} tone={c.utilisation_bps >= 8000 ? "warn" : "accent"} /><div className="mt-1 text-xs text-ink-3">{(c.utilisation_bps / 100).toFixed(0)}% of the limit used</div></div>
              )}
              <div className="mt-3 text-xs text-ink-3">Booked to {c.liability_account_code} · {c.liability_account_name}{c.statement_day ? ` · statement on day ${c.statement_day}` : ""}</div>
            </Card>
          ))}
        </div>
      </DataState>
      {creating && <CardForm onClose={() => setCreating(false)} />}
      {importing && <ImportDialog card={importing} onClose={() => setImporting(null)} />}
      {paying && <PayCardDialog card={paying} onClose={() => setPaying(null)} />}
    </div>
  );
}

export function CardForm({ onClose }: { onClose: () => void }) {
  const sync = useCommerceSync();
  const [v, setV] = useState({ nickname: "", last4: "", issuer: "", network: "visa", statement_day: "", holder_name: "" });
  const [limit, setLimit] = useState<number | null>(null);
  const set = (k: keyof typeof v, value: string) => setV((p) => ({ ...p, [k]: value }));
  const go = useMutation({
    mutationFn: () => api.post<CardT>("/cards", { nickname: v.nickname.trim(), last4: v.last4, issuer: v.issuer.trim(), network: v.network, statement_day: v.statement_day ? Number(v.statement_day) : null, holder_name: v.holder_name.trim() || null, credit_limit_minor: limit }),
    onSuccess: (c) => { sync(); toast.success(`${c.nickname} added`); onClose(); },
  });
  const errors = formErrors(go.error, ["nickname", "last4", "issuer", "network", "statement_day", "holder_name", "credit_limit_minor"]);
  const valid = v.nickname.trim() && /^\d{4}$/.test(v.last4) && v.issuer.trim();
  const submit = (e: FormEvent) => { e.preventDefault(); if (valid) go.mutate(); };
  return (
    <Dialog open onOpenChange={(o) => { if (!o && !go.isPending) onClose(); }} title="Add a card" description="Never type the full card number — only the last four digits."
      footer={<><Button variant="ghost" onClick={onClose} disabled={go.isPending}>Cancel</Button><Button variant="primary" type="submit" form="card-form" disabled={!valid} loading={go.isPending}>Add card</Button></>}>
      <form id="card-form" onSubmit={submit} className="grid gap-4 sm:grid-cols-2">
        <Field label="Nickname" error={errors.fields.nickname}>{(p) => <Input {...p} value={v.nickname} onChange={(e) => set("nickname", e.target.value)} placeholder="Founder's Amex" autoFocus />}</Field>
        <Field label="Last four digits" error={errors.fields.last4}>{(p) => <Input {...p} inputMode="numeric" maxLength={4} autoComplete="off" className="font-mono" value={v.last4} onChange={(e) => set("last4", e.target.value.replace(/\D/g, "").slice(0, 4))} />}</Field>
        <Field label="Issuer" error={errors.fields.issuer}>{(p) => <Input {...p} value={v.issuer} onChange={(e) => set("issuer", e.target.value)} placeholder="HDFC Bank" />}</Field>
        <Field label="Network" error={errors.fields.network}>{(p) => <Select {...p} value={v.network} onChange={(e) => set("network", e.target.value)}>{["visa", "mastercard", "rupay", "amex", "diners", "other"].map((n) => <option key={n} value={n}>{n === "amex" ? "American Express" : n[0]!.toUpperCase() + n.slice(1)}</option>)}</Select>}</Field>
        <Field label="Statement day" optional error={errors.fields.statement_day}>{(p) => <Input {...p} inputMode="numeric" value={v.statement_day} onChange={(e) => set("statement_day", e.target.value.replace(/\D/g, "").slice(0, 2))} />}</Field>
        <Field label="Credit limit" optional error={errors.fields.credit_limit_minor}>{(p) => <MoneyInput {...p} value={limit} onValueChange={setLimit} />}</Field>
        <Field label="Card holder" optional className="sm:col-span-2" error={errors.fields.holder_name}>{(p) => <Input {...p} value={v.holder_name} onChange={(e) => set("holder_name", e.target.value)} />}</Field>
        <FormError message={errors.general} className="sm:col-span-2" />
      </form>
    </Dialog>
  );
}

export function ImportDialog({ card, onClose }: { card: CardT; onClose: () => void }) {
  const sync = useCommerceSync();
  const fileRef = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<File | null>(null);
  const [needsMapping, setNeedsMapping] = useState(false);
  const [headers, setHeaders] = useState<string[]>([]);
  const [m, setM] = useState({ date: "", description: "", amount: "", debit: "", credit: "", delimiter: "," });
  const [closing, setClosing] = useState<number | null>(null);
  const [result, setResult] = useState<StatementImport | null>(null);
  const pick = async (f: File | null) => {
    setFile(f); setResult(null);
    if (f && /\.csv$/i.test(f.name)) {
      const first = (await f.slice(0, 4096).text()).split(/\r?\n/)[0] ?? "";
      const delimiter = [";", "\t", "|"].find((d) => first.includes(d)) ?? ",";
      setHeaders(first.split(delimiter).map((h) => h.trim().replace(/^"|"$/g, "")).filter(Boolean));
      setM((prev) => ({ ...prev, delimiter }));
    }
  };
  const go = useMutation({
    mutationFn: () => {
      const form = new FormData();
      form.append("file", file!);
      if (needsMapping) {
        const mapping: Record<string, string> = { date: m.date, description: m.description, delimiter: m.delimiter };
        if (m.amount) mapping.amount = m.amount; else { if (m.debit) mapping.debit = m.debit; if (m.credit) mapping.credit = m.credit; }
        form.append("mapping", JSON.stringify(mapping));
      }
      if (closing !== null) form.append("closing_balance_minor", String(closing));
      return api.upload<StatementImport>(`/cards/${card.id}/statements`, form);
    },
    onSuccess: (r) => { sync(); setResult(r); },
    onError: (e) => { if (e instanceof ApiError && e.code === "statement_mapping_required") setNeedsMapping(true); },
  });
  const mappingError = go.error instanceof ApiError && go.error.code === "statement_mapping_required";
  const errors = formErrors(mappingError ? null : go.error, []);
  const mappingValid = !needsMapping || (m.date && m.description && (m.amount || m.debit || m.credit));
  const col = (k: "date" | "description" | "amount" | "debit" | "credit", label: string, optional = false) => (
    <Field label={label} optional={optional}>{(p) => headers.length ? (
      <Select {...p} value={m[k]} onChange={(e) => setM((prev) => ({ ...prev, [k]: e.target.value }))}><option value="">—</option>{headers.map((h) => <option key={h} value={h}>{h}</option>)}</Select>
    ) : <Input {...p} value={m[k]} onChange={(e) => setM((prev) => ({ ...prev, [k]: e.target.value }))} placeholder="Column header" />}</Field>
  );

  if (result) {
    return (
      <Dialog open onOpenChange={(o) => { if (!o) onClose(); }} title={result.idempotent_replay ? "Already imported" : "Statement imported"} footer={<Button variant="primary" onClick={onClose}>Done</Button>}>
        <ul className="space-y-1.5 text-sm text-ink-2">
          <li>{result.rows} rows read ({result.parser.toUpperCase()}), {result.new} new, {result.duplicates} already known.</li>
          <li>{result.auto_matched} matched automatically, {result.suggested} need a quick confirmation.</li>
          {result.subscriptions_detected > 0 && <li>{result.subscriptions_detected} recurring subscription(s) spotted.</li>}
          {result.anomalies > 0 && <li className="text-warn">{result.anomalies} unusual charge(s) flagged.</li>}
          <li>Period {fmtDate(result.statement.period_start)} – {fmtDate(result.statement.period_end)}.</li>
        </ul>
      </Dialog>
    );
  }
  return (
    <Dialog open onOpenChange={(o) => { if (!o && !go.isPending) onClose(); }} title={`Import a statement for ${card.nickname}`}
      description="CSV or PDF from the bank. Importing the same file twice adds nothing; overlapping periods add only new rows."
      footer={<><Button variant="ghost" onClick={onClose} disabled={go.isPending}>Cancel</Button><Button variant="primary" disabled={!file || !mappingValid} loading={go.isPending} onClick={() => go.mutate()}>Import</Button></>}>
      <div className="space-y-4">
        <input ref={fileRef} type="file" accept=".csv,text/csv,application/pdf" className="hidden" onChange={(e) => void pick(e.target.files?.[0] ?? null)} />
        <Button icon={<FileUp className="h-4 w-4" />} onClick={() => fileRef.current?.click()}>{file ? file.name : "Choose a file"}</Button>
        {card.csv_mapping && !needsMapping && <p className="text-xs text-ink-3">The column mapping saved from the last import is used.</p>}
        {(needsMapping || mappingError) && (
          <div className="space-y-3 rounded-[12px] border border-line p-3">
            <p className="text-[13px] text-ink-2">The columns were not recognised. Tell us which is which — it is remembered for this card.</p>
            <div className="grid gap-3 sm:grid-cols-2">
              {col("date", "Date")}{col("description", "Description")}
              {col("amount", "Single amount column", true)}{col("debit", "Debit (charges)", true)}{col("credit", "Credit (refunds, payments)", true)}
            </div>
          </div>
        )}
        <Field label="Closing balance on the statement" optional hint="Lets us check nothing was missed.">{(p) => <MoneyInput {...p} value={closing} onValueChange={setClosing} />}</Field>
        <FormError message={mappingError ? null : errors.general} />
      </div>
    </Dialog>
  );
}

function PayCardDialog({ card, onClose }: { card: CardT; onClose: () => void }) {
  const sync = useCommerceSync();
  const [amount, setAmount] = useState<number | null>(card.balance_minor > 0 ? card.balance_minor : null);
  const [on, setOn] = useState(todayIST());
  const [bank, setBank] = useState("");
  const [ref, setRef] = useState("");
  const go = useMutation({
    mutationFn: () => api.post(`/cards/${card.id}/payments`, { amount_minor: amount, paid_on: on, bank_account: bank || null, reference: ref.trim() || null }),
    onSuccess: () => { sync(); toast.success("Card payment recorded"); onClose(); },
  });
  const errors = formErrors(go.error, ["amount_minor", "paid_on", "bank_account", "reference"]);
  return (
    <Dialog open onOpenChange={(o) => { if (!o && !go.isPending) onClose(); }} size="sm" title={`Pay ${card.nickname}`}
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" icon={lockIcon} disabled={!amount} loading={go.isPending} onClick={() => go.mutate()}>Record payment</Button></>}>
      <div className="space-y-3">
        <Field label="Amount" error={errors.fields.amount_minor}>{(p) => <MoneyInput {...p} value={amount} onValueChange={setAmount} />}</Field>
        <Field label="Paid on" error={errors.fields.paid_on}>{(p) => <Input {...p} type="date" value={on} onChange={(e) => setOn(e.target.value)} />}</Field>
        <Field label="From" optional error={errors.fields.bank_account}>{(p) => <AccountSelect {...p} value={bank} onChange={setBank} filter={isCashAccount} placeholder="Primary bank account" />}</Field>
        <Field label="Reference" optional>{(p) => <Input {...p} value={ref} onChange={(e) => setRef(e.target.value)} />}</Field>
        <FormError message={errors.general} />
        <LockHint />
      </div>
    </Dialog>
  );
}

/* ------------------------------- reconciliation ------------------------------ */

type Queue = "open" | "suggested" | "unreceipted" | "all";
const PAGE = 50;

export function ReconciliationQueue() {
  const { can } = useSession();
  const sync = useCommerceSync();
  const [queue, setQueue] = useState<Queue>("open");
  const [offset, setOffset] = useState(0);
  const [expensing, setExpensing] = useState<CardTxn | null>(null);
  const receiptRef = useRef<HTMLInputElement>(null);
  const [receiptFor, setReceiptFor] = useState<string | null>(null);
  const params = {
    status: queue === "open" ? "unmatched" : queue === "suggested" ? "suggested" : undefined,
    unreceipted: queue === "unreceipted" ? true : undefined, limit: PAGE, offset,
  };
  const txns = useQuery({ queryKey: commerceKeys.txns(params), queryFn: () => api.get<Paged<CardTxn>>("/cards/transactions", params), placeholderData: (p) => p });
  const act = useMutation({
    mutationFn: ({ t, action }: { t: CardTxn; action: "confirm-match" | "unmatch" | "apply-refund" | "ignore" }) =>
      action === "ignore" ? api.patch(`/cards/transactions/${t.id}`, { ignored: true }) : api.post(`/cards/transactions/${t.id}/${action}`),
    onSuccess: (_, { action }) => { sync(); toast.success({ "confirm-match": "Match confirmed", unmatch: "Match removed", "apply-refund": "Refund sent for approval", ignore: "Ignored" }[action]); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const receipt = useMutation({
    mutationFn: ({ id, file }: { id: string; file: File }) => { const f = new FormData(); f.append("file", file); return api.upload<{ duplicates?: unknown[] }>(`/cards/transactions/${id}/receipt`, f); },
    onSuccess: (r) => { sync(); toast.success("Receipt attached", { description: r?.duplicates && r.duplicates.length ? "This exact receipt was uploaded before — check it is not claimed twice." : undefined }); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const list = txns.data?.items ?? [];
  const manage = can(MANAGE);

  return (
    <div className="space-y-4">
      <Segmented size="sm" value={queue} onChange={(v) => { setQueue(v); setOffset(0); }} options={[
        { value: "open", label: "Unmatched" }, { value: "suggested", label: "Suggested matches" }, { value: "unreceipted", label: "Missing receipts" }, { value: "all", label: "All" },
      ]} />
      <input ref={receiptRef} type="file" accept="application/pdf,image/*" className="hidden" onChange={(e) => { const f = e.target.files?.[0]; if (f && receiptFor) receipt.mutate({ id: receiptFor, file: f }); e.target.value = ""; }} />
      <Card>
        <DataState loading={txns.isPending} error={txns.error} onRetry={() => void txns.refetch()} empty={list.length === 0}
          emptyState={<EmptyState icon={<CheckCircle2 className="h-6 w-6" />} title={queue === "all" ? "No card transactions yet" : "Nothing waiting here"} description={queue === "all" ? "Import a statement from the Cards tab." : undefined} />}>
          <Table>
            <THead><tr><Th>Date</Th><Th>Description</Th><Th>Card</Th><Th num>Amount</Th><Th>Status</Th>{manage && <Th className="text-right">Action</Th>}</tr></THead>
            <tbody>
              {list.map((t) => (
                <Tr key={t.id}>
                  <Td className="whitespace-nowrap text-[13px]">{fmtDate(t.txn_date)}</Td>
                  <Td>
                    <div className="text-ink">{t.description}</div>
                    <div className="flex flex-wrap gap-1 pt-0.5">
                      {t.kind !== "charge" && <Badge>{t.kind}</Badge>}
                      {t.subscription_id && <Badge tone="info"><Repeat className="h-3 w-3" /> Subscription</Badge>}
                      {t.matched_bill_number && <Badge tone="pos"><Link2 className="h-3 w-3" /> Bill {t.matched_bill_number}</Badge>}
                      {t.expense_account_name && <Badge>{t.expense_account_code} · {t.expense_account_name}</Badge>}
                      {t.has_receipt && <Badge tone="pos"><Receipt className="h-3 w-3" /> Receipt</Badge>}
                      {t.status === "suggested" && t.match_confidence !== null && <Badge tone="warn">{Math.round(t.match_confidence * 100)}% match{t.match_type ? ` · ${t.match_type.replace(/_/g, " ")}` : ""}</Badge>}
                    </div>
                  </Td>
                  <Td className="font-mono text-[12px] text-ink-2">•••• {t.card_last4}</Td>
                  <Td num><Money value={t.amount_minor} /></Td>
                  <Td><StatusBadge status={t.status} /></Td>
                  {manage && (
                    <Td className="text-right">
                      <div className="flex justify-end gap-1">
                        {t.status === "suggested" && <Button size="sm" variant="primary" loading={act.isPending && act.variables?.t.id === t.id} onClick={() => act.mutate({ t, action: "confirm-match" })}>Confirm</Button>}
                        {t.status === "unmatched" && t.kind === "charge" && <Button size="sm" onClick={() => setExpensing(t)}>Expense</Button>}
                        {t.status === "unmatched" && t.kind === "refund" && <Button size="sm" icon={<Undo2 className="h-3.5 w-3.5" />} onClick={() => act.mutate({ t, action: "apply-refund" })}>Apply refund</Button>}
                        <Menu>
                          <MenuTrigger asChild><Button size="sm" variant="ghost" aria-label={`More for ${t.description}`}>…</Button></MenuTrigger>
                          <MenuContent>
                            <MenuItem onSelect={() => { setReceiptFor(t.id); receiptRef.current?.click(); }}><Receipt className="h-4 w-4" /> Attach receipt</MenuItem>
                            {(t.status === "matched" || t.status === "suggested") && <MenuItem onSelect={() => act.mutate({ t, action: "unmatch" })}><Unlink className="h-4 w-4" /> Remove match</MenuItem>}
                            {t.status === "unmatched" && <MenuItem onSelect={() => act.mutate({ t, action: "ignore" })}><BellOff className="h-4 w-4" /> Ignore</MenuItem>}
                          </MenuContent>
                        </Menu>
                      </div>
                    </Td>
                  )}
                </Tr>
              ))}
            </tbody>
          </Table>
          {txns.data && <div className="border-t border-line px-5 py-2"><Pagination total={txns.data.total ?? 0} limit={PAGE} offset={offset} onChange={setOffset} /></div>}
        </DataState>
      </Card>
      {expensing && <ExpenseDialog txn={expensing} onClose={() => setExpensing(null)} />}
    </div>
  );
}

function ExpenseDialog({ txn, onClose }: { txn: CardTxn; onClose: () => void }) {
  const sync = useCommerceSync();
  const [account, setAccount] = useState("");
  const [memo, setMemo] = useState("");
  const go = useMutation({
    mutationFn: () => api.post(`/cards/transactions/${txn.id}/expense`, { account, memo: memo.trim() || null }),
    onSuccess: () => { sync(); toast.success("Expense submitted", { description: "Expense Dr / Card payable Cr, through approvals." }); onClose(); },
  });
  const errors = formErrors(go.error, ["account", "memo"]);
  return (
    <Dialog open onOpenChange={(o) => { if (!o && !go.isPending) onClose(); }} size="sm" title="Book as an expense" description={`${txn.description} · ${fmtDate(txn.txn_date)}`}
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" disabled={!account} loading={go.isPending} onClick={() => go.mutate()}>Submit</Button></>}>
      <div className="space-y-3">
        <p className="text-sm text-ink"><Money value={txn.amount_minor} /></p>
        <Field label="Expense account" error={errors.fields.account}>{(p) => <AccountSelect {...p} value={account} onChange={setAccount} filter={isSpendAccount} />}</Field>
        <Field label="Memo" optional error={errors.fields.memo} hint="Never type a card number here.">{(p) => <Input {...p} value={memo} onChange={(e) => setMemo(e.target.value)} maxLength={500} />}</Field>
        <FormError message={errors.general} />
      </div>
    </Dialog>
  );
}

/* -------------------------------- subscriptions ------------------------------ */

export function SubscriptionsTab() {
  const { can } = useSession();
  const sync = useCommerceSync();
  const [showDismissed, setShowDismissed] = useState(false);
  const subs = useQuery({ queryKey: commerceKeys.subscriptions, queryFn: () => api.get<Paged<Subscription>>("/cards/subscriptions", { limit: 200 }) });
  const alerts = useQuery({ queryKey: commerceKeys.alerts, queryFn: () => api.get<Paged<CardAlert>>("/cards/alerts", { status: "open" }) });
  const act = useMutation({
    mutationFn: ({ id, action }: { id: string; action: "dismiss" | "restore" }) => api.post(`/cards/subscriptions/${id}/${action}`),
    onSuccess: () => sync(),
    onError: (e) => toast.error(errorMessage(e)),
  });
  const resolve = useMutation({
    mutationFn: (id: string) => api.post(`/cards/alerts/${id}/resolve`, {}),
    onSuccess: () => { sync(); toast.success("Alert resolved"); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const list = (subs.data?.items ?? []).filter((s) => showDismissed || s.status === "active");
  const monthly = (subs.data?.items ?? []).filter((s) => s.status === "active").reduce((sum, s) => sum + Math.round(s.expected_amount_minor * ({ weekly: 52 / 12, monthly: 1, quarterly: 1 / 3, yearly: 1 / 12 }[s.cadence] ?? 1)), 0);
  const openAlerts = (alerts.data?.items ?? []).filter((a) => a.status === "open");

  return (
    <div className="space-y-4">
      {openAlerts.length > 0 && (
        <Card>
          <CardHeader title="Alerts" />
          <ul className="divide-y divide-line/70">
            {openAlerts.map((a) => (
              <li key={a.id} className="flex items-start justify-between gap-3 px-5 py-3 text-sm">
                <span className="flex gap-2 text-ink"><AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-warn" />{alertText(a)}</span>
                {can(MANAGE) && <Button size="sm" variant="ghost" loading={resolve.isPending && resolve.variables === a.id} onClick={() => resolve.mutate(a.id)}>Resolve</Button>}
              </li>
            ))}
          </ul>
        </Card>
      )}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="text-sm text-ink-2">About <span className="font-semibold text-ink"><Money value={monthly} /></span> a month in recurring card spend.</p>
        <label className="flex items-center gap-2 text-[13px] text-ink-2"><Checkbox checked={showDismissed} onChange={(e) => setShowDismissed(e.target.checked)} /> Show dismissed</label>
      </div>
      <Card>
        <DataState loading={subs.isPending} error={subs.error} onRetry={() => void subs.refetch()} empty={list.length === 0}
          emptyState={<EmptyState icon={<Repeat className="h-6 w-6" />} title="No subscriptions spotted yet" description="After three similar charges from the same merchant, they show up here with the next expected date." />}>
          <Table>
            <THead><tr><Th>Merchant</Th><Th>Cadence</Th><Th num>Usually</Th><Th>Last charged</Th><Th>Next expected</Th>{can(MANAGE) && <Th />}</tr></THead>
            <tbody>
              {list.map((s) => (
                <Tr key={s.id}>
                  <Td className="font-medium text-ink">{s.display_name}<div className="text-xs font-normal text-ink-3">{s.occurrences} charges since {fmtDate(s.first_charged_on)}</div></Td>
                  <Td className="capitalize text-ink-2">{s.cadence}</Td>
                  <Td num><Money value={s.expected_amount_minor} /></Td>
                  <Td className="text-[13px]">{fmtDate(s.last_charged_on)}</Td>
                  <Td className="text-[13px]">{s.status === "active" ? fmtDate(s.next_expected_on) : <StatusBadge status={s.status} />}</Td>
                  {can(MANAGE) && <Td className="text-right"><Button size="sm" variant="ghost" onClick={() => act.mutate({ id: s.id, action: s.status === "active" ? "dismiss" : "restore" })}>{s.status === "active" ? "Dismiss" : "Restore"}</Button></Td>}
                </Tr>
              ))}
            </tbody>
          </Table>
        </DataState>
      </Card>
    </div>
  );
}

function alertText(a: CardAlert): string {
  const d = a.detail as Record<string, unknown>;
  const rupees = (v: unknown) => (typeof v === "number" ? `₹${(v / 100).toLocaleString("en-IN")}` : "");
  if (a.kind === "price_change") return `${String(d.merchant ?? "A subscription")} charged ${rupees(d.amount_minor)} instead of the usual ${rupees(d.expected_amount_minor)}.`;
  if (a.kind === "duplicate_charge") return `${String(d.merchant ?? d.description ?? "A merchant")} charged the same amount twice${d.txn_date ? ` on ${fmtDate(String(d.txn_date))}` : ""}.`;
  if (a.kind === "limit_utilisation") return `${a.card_nickname ?? "A card"} has used ${typeof d.utilisation_bps === "number" ? `${Math.round(d.utilisation_bps / 100)}%` : "most"} of its limit.`;
  return String(a.kind).replace(/_/g, " ");
}
