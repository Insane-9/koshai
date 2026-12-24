"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import { ArrowDownLeft, ArrowUpRight, Plus, Wallet } from "lucide-react";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Callout, Card, EmptyState, StatusBadge } from "@/components/ui/card";
import { Checkbox, Field, Input, MoneyInput, Select } from "@/components/ui/input";
import { Dialog, Sheet } from "@/components/ui/overlay";
import { DataState, Money, Pagination, Table, Td, Th, THead, Tr } from "@/components/ui/table";
import { Fact } from "@/components/org/shared";
import { api, ApiError, type Page as Paged } from "@/lib/api";
import { fmtDate, todayIST } from "@/lib/format";
import { useSession } from "@/lib/session";
import { AccountSelect, FormError, formErrors, isCashAccount, useCommerceSync, useParties } from "./shared";
import { commerceKeys, type Bill, type Invoice, type Payment } from "./types";

const PAGE = 50;
const METHODS = [["bank_transfer", "Bank transfer"], ["upi", "UPI"], ["cheque", "Cheque"], ["cash", "Cash"], ["card", "Card"], ["gateway", "Payment gateway"], ["other", "Other"]] as const;

export function PaymentsTab({ direction }: { direction: "outbound" | "inbound" }) {
  const { can } = useSession();
  const [offset, setOffset] = useState(0);
  const [creating, setCreating] = useState(false);
  const [open, setOpen] = useState<string | null>(null);
  const params = { direction, limit: PAGE, offset };
  const payments = useQuery({ queryKey: commerceKeys.payments(params), queryFn: () => api.get<Paged<Payment>>("/commerce/payments", params), placeholderData: (p) => p });
  const list = payments.data?.items ?? [];
  const noun = direction === "outbound" ? "payment" : "receipt";

  return (
    <div className="space-y-4">
      <div className="flex justify-end">
        {can("commerce.payments.manage") && <Button size="sm" variant="primary" icon={<Plus className="h-3.5 w-3.5" />} onClick={() => setCreating(true)}>Record {noun}</Button>}
      </div>
      <Card>
        <DataState loading={payments.isPending} error={payments.error} onRetry={() => void payments.refetch()} empty={list.length === 0}
          emptyState={<EmptyState icon={<Wallet className="h-6 w-6" />} title={`No ${noun}s yet`} description={direction === "outbound" ? "Pay a posted bill from its drawer, or record a payment here." : "Record money received against invoices, including any TDS the customer deducted."} />}>
          <Table>
            <THead><tr><Th>Date</Th><Th>{direction === "outbound" ? "Vendor" : "Customer"}</Th><Th>Method</Th><Th>Reference</Th><Th num>Amount</Th><Th>Status</Th></tr></THead>
            <tbody>
              {list.map((p) => (
                <Tr key={p.id} interactive tabIndex={0} onClick={() => setOpen(p.id)} onKeyDown={(e) => { if (e.key === "Enter") setOpen(p.id); }}>
                  <Td>{fmtDate(p.payment_date)}</Td>
                  <Td className="font-medium text-ink">{p.party_name ?? "—"}</Td>
                  <Td className="text-[13px] text-ink-2">{METHODS.find(([k]) => k === p.method)?.[1] ?? p.method}</Td>
                  <Td className="font-mono text-[12px] text-ink-2">{p.reference ?? "—"}</Td>
                  <Td num><span className="inline-flex items-center gap-1">{direction === "outbound" ? <ArrowUpRight className="h-3.5 w-3.5 text-neg" /> : <ArrowDownLeft className="h-3.5 w-3.5 text-pos" />}<Money value={p.amount_minor} /></span></Td>
                  <Td><StatusBadge status={p.status} /></Td>
                </Tr>
              ))}
            </tbody>
          </Table>
          {payments.data && <div className="border-t border-line px-5 py-2"><Pagination total={payments.data.total ?? 0} limit={PAGE} offset={offset} onChange={setOffset} /></div>}
        </DataState>
      </Card>
      {creating && <PaymentDialog direction={direction} onClose={() => setCreating(false)} />}
      {open && <PaymentSheet id={open} onClose={() => setOpen(null)} />}
    </div>
  );
}

function PaymentSheet({ id, onClose }: { id: string; onClose: () => void }) {
  const payment = useQuery({ queryKey: [...commerceKeys.all, "payment", id], queryFn: () => api.get<Payment & { account_name?: string; approval_status?: string }>(`/commerce/payments/${id}`) });
  const p = payment.data;
  return (
    <Sheet open onOpenChange={(o) => { if (!o) onClose(); }} title={p ? `${p.direction === "outbound" ? "Payment to" : "Receipt from"} ${p.party_name ?? ""}` : "Payment"} footer={<Button onClick={onClose}>Close</Button>}>
      <DataState loading={payment.isPending} error={payment.error} empty={false} emptyState={null}>
        {p && (
          <div className="space-y-5">
            <StatusBadge status={p.status} />
            <dl className="grid grid-cols-2 gap-x-6 gap-y-4 rounded-[12px] border border-line p-4">
              <Fact label="Date">{fmtDate(p.payment_date)}</Fact>
              <Fact label="Amount"><Money value={p.amount_minor} /></Fact>
              <Fact label="Account">{p.account_name ?? "—"}</Fact>
              <Fact label="Method">{METHODS.find(([k]) => k === p.method)?.[1] ?? p.method}</Fact>
              <Fact label="Reference">{p.reference ?? "—"}</Fact>
              <Fact label="Approval">{p.approval_status?.replace(/_/g, " ") ?? "—"}</Fact>
              {p.fee_minor > 0 && <Fact label="Bank / gateway fee"><Money value={p.fee_minor} /></Fact>}
            </dl>
            <section>
              <div className="eyebrow mb-2">Applied to</div>
              {(p.allocations ?? []).length === 0 ? <p className="text-[13px] text-ink-3">Held on account (an advance).</p> : (
                <Table>
                  <THead><tr><Th>Document</Th><Th num>Cash</Th><Th num>TDS</Th></tr></THead>
                  <tbody>{(p.allocations ?? []).map((a, i) => <Tr key={i}><Td className="text-[13px]">{a.bill_id ? "Bill" : "Invoice"} {a.number ?? (a.bill_id ?? a.invoice_id)?.slice(0, 8)}</Td><Td num><Money value={a.amount_minor} /></Td><Td num><Money value={a.tds_minor} /></Td></Tr>)}</tbody>
                </Table>
              )}
            </section>
          </div>
        )}
      </DataState>
    </Sheet>
  );
}

interface OpenDoc { id: string; number: string; date: string; outstanding: number; tdsRemaining: number }

export function PaymentDialog({ direction, partyId, preselect, onClose }: {
  direction: "outbound" | "inbound"; partyId?: string; preselect?: { bill_id?: string; invoice_id?: string }; onClose: () => void;
}) {
  const sync = useCommerceSync();
  const kind = direction === "outbound" ? "vendor" : "customer";
  const parties = useParties(kind);
  const [party, setParty] = useState(partyId ?? "");
  const [date, setDate] = useState(todayIST());
  const [account, setAccount] = useState("");
  const [method, setMethod] = useState("bank_transfer");
  const [reference, setReference] = useState("");
  const [fee, setFee] = useState<number | null>(null);
  const [alloc, setAlloc] = useState<Record<string, { on: boolean; amount: number | null; tds: number | null }>>({});

  const docs = useQuery({
    queryKey: [...commerceKeys.all, "open-docs", direction, party],
    enabled: Boolean(party),
    queryFn: async (): Promise<OpenDoc[]> => {
      if (direction === "outbound") {
        const r = await api.get<Paged<Bill>>("/commerce/bills", { vendor_id: party, unpaid: true, status: "posted", limit: 200 });
        return r.items.map((b) => ({ id: b.id, number: b.invoice_number, date: b.bill_date, outstanding: b.outstanding_minor, tdsRemaining: b.tds_remaining_minor }));
      }
      const r = await api.get<Paged<Invoice>>("/commerce/invoices", { customer_id: party, unpaid: true, status: "posted", limit: 200 });
      return r.items.filter((i) => i.doc_type !== "credit_note").map((i) => ({ id: i.id, number: i.number ?? "—", date: i.invoice_date, outstanding: i.outstanding_minor, tdsRemaining: 0 }));
    },
  });
  const preId = preselect?.bill_id ?? preselect?.invoice_id;
  // Cash due on a bill is net of the TDS still to be withheld; a receipt can carry the customer's TDS.
  const defaultCash = (d: OpenDoc) => (direction === "outbound" ? d.outstanding - d.tdsRemaining : d.outstanding);
  const row = (d: OpenDoc) => alloc[d.id] ?? { on: preId ? d.id === preId : docs.data?.length === 1, amount: defaultCash(d), tds: direction === "inbound" ? 0 : null };
  const chosen = (docs.data ?? []).map((d) => ({ d, r: row(d) })).filter(({ r }) => r.on);
  const total = chosen.reduce((s, { r }) => s + (r.amount ?? 0), 0);
  const [onAccount, setOnAccount] = useState<number | null>(null);
  const [idemKey] = useState(() => `ui-${crypto.randomUUID()}`);
  const amount = chosen.length ? total : onAccount ?? 0;

  const go = useMutation({
    mutationFn: () => api.post<Payment>("/commerce/payments", {
      direction, party_id: party, payment_date: date, account_id: account || null, amount_minor: amount, fee_minor: fee ?? 0, method,
      reference: reference.trim() || null, idempotency_key: idemKey,
      allocations: chosen.map(({ d, r }) => ({ [direction === "outbound" ? "bill_id" : "invoice_id"]: d.id, amount_minor: r.amount ?? 0, tds_minor: direction === "inbound" ? r.tds ?? 0 : 0 })),
    }),
    onSuccess: (p) => { sync(); toast.success(p.status === "posted" ? `${direction === "outbound" ? "Payment" : "Receipt"} posted` : "Sent for approval"); onClose(); },
  });
  const errors = formErrors(go.error, ["party_id", "payment_date", "account_id", "amount_minor", "reference"]);
  const frozen = go.error instanceof ApiError && go.error.code === "vendor_frozen";
  const valid = party && amount > 0 && chosen.every(({ d, r }) => (r.amount ?? 0) > 0 && (r.amount ?? 0) + (r.tds ?? 0) <= d.outstanding);
  const submit = (e: FormEvent) => { e.preventDefault(); if (valid) go.mutate(); };
  const setRow = (d: OpenDoc, patch: Partial<{ on: boolean; amount: number | null; tds: number | null }>) => setAlloc((prev) => ({ ...prev, [d.id]: { ...row(d), ...patch } }));

  return (
    <Dialog open onOpenChange={(o) => { if (!o && !go.isPending) onClose(); }} size="lg" title={direction === "outbound" ? "Pay a vendor" : "Record a receipt"}
      description={direction === "outbound" ? "TDS still to be withheld is kept back from the cash and booked to TDS payable." : "If the customer deducted TDS, enter it per invoice so it becomes a TDS receivable."}
      footer={<><span className="mr-auto text-sm text-ink-2">Total: <span className="font-semibold text-ink"><Money value={amount} /></span></span>
        <Button variant="ghost" onClick={onClose} disabled={go.isPending}>Cancel</Button><Button variant="primary" type="submit" form="payment-form" disabled={!valid} loading={go.isPending}>{direction === "outbound" ? "Record payment" : "Record receipt"}</Button></>}>
      <form id="payment-form" onSubmit={submit} className="space-y-4">
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label={direction === "outbound" ? "Vendor" : "Customer"} error={errors.fields.party_id}>
            {(p) => <Select {...p} value={party} disabled={Boolean(partyId)} onChange={(e) => { setParty(e.target.value); setAlloc({}); }}><option value="">Choose</option>{(parties.data?.items ?? []).map((x) => <option key={x.id} value={x.id}>{x.name}{x.frozen ? " (payments frozen)" : ""}</option>)}</Select>}
          </Field>
          <Field label="Date" error={errors.fields.payment_date}>{(p) => <Input {...p} type="date" value={date} onChange={(e) => setDate(e.target.value)} />}</Field>
          <Field label={direction === "outbound" ? "Paid from" : "Received into"} optional error={errors.fields.account_id} hint="Empty means the primary bank account.">
            {(p) => <AccountSelect {...p} value={account} onChange={setAccount} filter={isCashAccount} placeholder="Primary bank account" />}
          </Field>
          <Field label="Method">{(p) => <Select {...p} value={method} onChange={(e) => setMethod(e.target.value)}>{METHODS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</Select>}</Field>
          <Field label="Reference" optional error={errors.fields.reference} hint="UTR, cheque number…">{(p) => <Input {...p} value={reference} onChange={(e) => setReference(e.target.value)} maxLength={140} />}</Field>
          <Field label="Bank charges" optional>{(p) => <MoneyInput {...p} value={fee} onValueChange={setFee} />}</Field>
        </div>

        {party && (
          <section>
            <div className="mb-2 text-[13px] font-medium text-ink-2">Apply to</div>
            <DataState loading={docs.isPending} error={docs.error} empty={(docs.data?.length ?? 0) === 0}
              emptyState={
                <div className="space-y-2 rounded-[12px] border border-line p-3">
                  <p className="text-[13px] text-ink-3">Nothing outstanding. The amount will be held on account as an advance.</p>
                  <Field label="Amount">{(p) => <MoneyInput {...p} value={onAccount} onValueChange={setOnAccount} />}</Field>
                </div>
              }>
              <div className="divide-y divide-line/70 rounded-[12px] border border-line">
                {(docs.data ?? []).map((d) => {
                  const r = row(d);
                  return (
                    <div key={d.id} className="grid items-center gap-2 px-3 py-2 sm:grid-cols-12">
                      <label className="flex items-center gap-2.5 text-sm text-ink sm:col-span-5">
                        <Checkbox checked={r.on} onChange={(e) => setRow(d, { on: e.target.checked })} />
                        <span className="min-w-0"><span className="font-medium">{d.number}</span><span className="block text-xs text-ink-3">{fmtDate(d.date)} · due <Money value={d.outstanding} />{d.tdsRemaining > 0 ? <> · TDS <Money value={d.tdsRemaining} /></> : null}</span></span>
                      </label>
                      <div className="sm:col-span-4"><MoneyInput aria-label={`Cash for ${d.number}`} value={r.amount} disabled={!r.on} onValueChange={(v) => setRow(d, { amount: v })} /></div>
                      {direction === "inbound" && <div className="sm:col-span-3"><MoneyInput aria-label={`TDS deducted on ${d.number}`} placeholder="TDS" value={r.tds} disabled={!r.on} onValueChange={(v) => setRow(d, { tds: v })} /></div>}
                    </div>
                  );
                })}
              </div>
            </DataState>
          </section>
        )}
        {frozen && <Callout tone="neg" title="Payments to this vendor are frozen">{go.error instanceof Error ? go.error.message : null} Open the vendor to see the hold.</Callout>}
        {!frozen && <FormError message={errors.general} />}
      </form>
    </Dialog>
  );
}
