"use client";

import { keepPreviousData, useMutation, useQuery } from "@tanstack/react-query";
import { ArrowDownLeft, ArrowUpRight, Landmark, ListChecks, Undo2 } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { AccountSelect, FormError, formErrors, isCashAccount, useCommerceSync } from "@/components/commerce/shared";
import type { Invoice, Party } from "@/components/commerce/types";
import { Button } from "@/components/ui/button";
import { Badge, Card, EmptyState } from "@/components/ui/card";
import { Field, Select } from "@/components/ui/input";
import { Dialog, Segmented } from "@/components/ui/overlay";
import { DataState, Money, Pagination, Table, Td, Th, THead, Tr } from "@/components/ui/table";
import { useAccounts, type Account } from "@/lib/accounts";
import { api, errorMessage, type Page as Paged } from "@/lib/api";
import { fmtDate, inr, titleCase } from "@/lib/format";
import { useSession } from "@/lib/session";
import { useConnectors } from "./accounts";
import { keys, KIND_LABEL, STATE_LABEL, useIntegrationsSync, type ItemState, type Transaction } from "./types";

const LIMIT = 50;
const TONE: Record<ItemState, "warn" | "info" | "pos" | "neutral"> = { to_review: "warn", awaiting_approval: "info", recorded: "pos", ignored: "neutral", not_final: "neutral" };
const ICON = { payment: ArrowDownLeft, debit: ArrowUpRight, refund: Undo2, settlement: Landmark };
const method = (m: string | null) => (m === "upi" ? "UPI" : m === "netbanking" ? "Net banking" : m ? titleCase(m) : null);
type Filter = "to_review" | "recorded" | "all";

/** Every transaction any connected channel reported, and the one step that puts each in the books. */
export function Transactions({ channel, onChannel }: { channel: string; onChannel: (id: string) => void }) {
  const { can } = useSession();
  const sync = useIntegrationsSync();
  const connectors = useConnectors();
  const [filter, setFilter] = useState<Filter>("to_review");
  const [offset, setOffset] = useState(0);
  const [recording, setRecording] = useState<Transaction | null>(null);
  const params = { connector_id: channel || undefined, state: filter === "all" ? undefined : filter, limit: LIMIT, offset };
  const list = useQuery({ queryKey: keys.transactions(params), queryFn: () => api.get<Paged<Transaction>>("/connectors/transactions", params), placeholderData: keepPreviousData });
  const ignore = useMutation({
    mutationFn: (t: Transaction) => api.patch(`/connectors/transactions/${t.id}`, { ignored: t.state !== "ignored" }),
    onSuccess: () => sync(), onError: (e) => toast.error(errorMessage(e)),
  });
  const items = list.data?.items ?? [];
  const manage = can("connectors.manage");
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-3">
        <Segmented<Filter> value={filter} onChange={(v) => { setFilter(v); setOffset(0); }} options={[{ value: "to_review", label: "To review" }, { value: "recorded", label: "In the books" }, { value: "all", label: "All" }]} />
        <Select aria-label="Channel" className="w-auto min-w-44" value={channel} onChange={(e) => { onChannel(e.target.value); setOffset(0); }}>
          <option value="">Every channel</option>{(connectors.data?.items ?? []).filter((c) => c.provider !== "notion").map((c) => <option key={c.id} value={c.id}>{c.display_name}</option>)}
        </Select>
      </div>
      <Card>
        <DataState loading={list.isPending} error={list.error} onRetry={() => void list.refetch()} empty={items.length === 0}
          emptyState={<EmptyState icon={<ListChecks className="h-5 w-5" />} title={filter === "to_review" ? "Nothing to review" : "No transactions here"} description="Payments, refunds and settlements from your channels are listed here. Card spending has its own list under Cards." />}>
          <Table>
            <THead><tr><Th>Date</Th><Th>Transaction</Th><Th>Channel</Th><Th num>Amount</Th><Th>Status</Th><Th className="text-right">Action</Th></tr></THead>
            <tbody>
              {items.map((t) => {
                const Icon = ICON[t.kind];
                return (
                  <Tr key={t.id}>
                    <Td className="whitespace-nowrap">{fmtDate(t.occurred_at)}</Td>
                    <Td><div className="flex items-start gap-2.5"><Icon className="mt-0.5 h-4 w-4 shrink-0 text-ink-3" aria-hidden="true" /><div className="min-w-0"><div className="font-medium text-ink">{t.reference ?? KIND_LABEL[t.kind]}</div><div className="text-xs text-ink-3">{[t.reference ? KIND_LABEL[t.kind] : null, method(t.method), t.utr && t.utr !== t.reference ? `UTR ${t.utr}` : null].filter(Boolean).join(" · ")}</div></div></div></Td>
                    <Td>{t.channel}</Td>
                    <Td num>{t.currency === "INR" ? <Money value={t.amount_minor} /> : `${t.currency} ${(t.amount_minor / 100).toFixed(2)}`}{t.fee_minor > 0 && <div className="text-xs text-ink-3">fee {inr(t.fee_minor)}</div>}</Td>
                    <Td><Badge tone={TONE[t.state]} dot>{t.state === "not_final" ? titleCase(t.status) : STATE_LABEL[t.state]}</Badge></Td>
                    <Td className="whitespace-nowrap text-right">
                      {manage && t.state === "to_review" && <><Button size="sm" variant="ghost" onClick={() => ignore.mutate(t)}>Ignore</Button> <Button size="sm" onClick={() => setRecording(t)}>Record</Button></>}
                      {manage && t.state === "ignored" && <Button size="sm" variant="ghost" onClick={() => ignore.mutate(t)}>Restore</Button>}
                    </Td>
                  </Tr>
                );
              })}
            </tbody>
          </Table>
          <Pagination total={list.data?.total ?? 0} limit={LIMIT} offset={offset} onChange={setOffset} />
        </DataState>
      </Card>
      {recording && <RecordDialog item={recording} onClose={() => setRecording(null)} />}
    </div>
  );
}

function RecordDialog({ item, onClose }: { item: Transaction; onClose: () => void }) {
  const { can } = useSession();
  const sync = useIntegrationsSync();
  const books = useCommerceSync();
  const accounts = useAccounts();
  const receipt = item.kind === "payment" && can("commerce.payments.manage");
  const [as, setAs] = useState<"receipt" | "entry">(receipt ? "receipt" : "entry");
  const [customer, setCustomer] = useState("");
  const [invoice, setInvoice] = useState("");
  const [account, setAccount] = useState("");
  const customers = useQuery({ queryKey: ["commerce", "integrations-customers"], enabled: receipt, queryFn: () => api.get<Paged<Party>>("/commerce/customers", { limit: 200 }) });
  const open = useQuery({ queryKey: ["commerce", "integrations-invoices"], enabled: receipt, queryFn: () => api.get<Paged<Invoice>>("/commerce/invoices", { unpaid: true, status: "posted", limit: 200 }) });
  const invoices = (open.data?.items ?? []).filter((i) => i.doc_type !== "credit_note" && (!customer || i.customer_id === customer));
  // Suggest the invoice whose number the payer quoted, else the only one for exactly this amount.
  const named = invoices.find((i) => i.number && item.reference?.toUpperCase().includes(i.number.toUpperCase()));
  const exact = invoices.filter((i) => i.outstanding_minor === item.amount_minor);
  const suggested = named ?? (exact.length === 1 ? exact[0] : undefined);
  const chosen = invoice || (!customer && suggested ? suggested.id : "");
  const bank = accounts.data?.items.find((a) => a.system_key === "bank_primary")?.id ?? "";
  const target = account || (item.kind === "settlement" ? bank : "");
  const filter = item.kind === "settlement" ? isCashAccount : (a: Account) => a.type !== "equity" || item.kind !== "refund";
  const go = useMutation({
    mutationFn: () => api.post<Transaction>(`/connectors/transactions/${item.id}/record`, as === "entry" ? { account: target } : chosen ? { invoice_id: chosen } : { customer_id: customer }),
    onSuccess: (t) => { sync(); books(); toast.success(t.state === "recorded" ? "Recorded in the books" : "Sent for approval"); onClose(); },
  });
  const errors = formErrors(go.error, []);
  const ready = as === "entry" ? Boolean(target) : Boolean(chosen || customer);
  const label = { payment: "What was it for?", debit: "What was it for?", refund: "Take it from", settlement: "Into which bank account?" }[item.kind];
  return (
    <Dialog open onOpenChange={(o) => { if (!o && !go.isPending) onClose(); }} title={`Record ${inr(item.amount_minor)}`} description={`${KIND_LABEL[item.kind]} · ${item.channel} · ${fmtDate(item.occurred_at)}${item.reference ? ` · ${item.reference}` : ""}`}
      footer={<><Button variant="ghost" onClick={onClose} disabled={go.isPending}>Cancel</Button><Button variant="primary" disabled={!ready} loading={go.isPending} onClick={() => go.mutate()}>Record</Button></>}>
      <div className="space-y-4">
        {receipt && <Segmented value={as} onChange={setAs} options={[{ value: "receipt", label: "A customer paid" }, { value: "entry", label: "Something else" }]} />}
        {as === "receipt" ? (<>
          <Field label="Invoice" optional hint={suggested && chosen === suggested.id ? (named ? "Suggested: the payment names this invoice." : "Suggested: the only open invoice for this amount.") : "Without an invoice, the money is held as the customer's advance."}>
            {(p) => <Select {...p} value={chosen} onChange={(e) => { setInvoice(e.target.value); if (!e.target.value && !customer) setCustomer(suggested?.customer_id ?? ""); }}><option value="">No invoice</option>{invoices.map((i) => <option key={i.id} value={i.id}>{i.number ?? "Draft"} · {i.customer_name} · {inr(i.outstanding_minor)} open</option>)}</Select>}
          </Field>
          {!chosen && <Field label="Customer">{(p) => <Select {...p} value={customer} onChange={(e) => setCustomer(e.target.value)}><option value="">Choose</option>{(customers.data?.items ?? []).map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}</Select>}</Field>}
        </>) : <Field label={label}>{(p) => <AccountSelect {...p} value={target} onChange={setAccount} filter={filter} />}</Field>}
        {item.kind === "payment" && item.fee_minor > 0 && <p className="text-[13px] text-ink-3">The {inr(item.fee_minor)} fee is booked to Payment Gateway Fees.</p>}
        <FormError message={errors.general} />
      </div>
    </Dialog>
  );
}
