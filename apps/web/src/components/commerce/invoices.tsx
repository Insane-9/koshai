"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import { Ban, FileText, Plus, Send, Trash2, Wallet } from "lucide-react";
import { useSearchParams } from "next/navigation";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Badge, Card, EmptyState, StatusBadge } from "@/components/ui/card";
import { ConfirmDialog } from "@/components/ui/confirm";
import { Field, Input, MoneyInput, Select, Textarea } from "@/components/ui/input";
import { Dialog, Segmented, Sheet } from "@/components/ui/overlay";
import { DataState, Money, Pagination, Table, Td, Th, THead, Tr } from "@/components/ui/table";
import { Fact } from "@/components/org/shared";
import { api, errorMessage, type Page as Paged } from "@/lib/api";
import { fmtDate, todayIST } from "@/lib/format";
import { STATES } from "@/lib/india";
import { useSession } from "@/lib/session";
import { PaymentDialog } from "./payments";
import { AskPaymentDialog, InvoiceTalk } from "./promises";
import { uniqueRules, AccountSelect, errorText, FormError, formErrors, GstRateInput, isIncomeAccount, RuleBadge, UnverifiedNote, useCommerceSync, useParties, useTaxRules } from "./shared";
import { commerceKeys, ratePct, type DocType, type Invoice } from "./types";

const PAGE = 50;
const DOC_LABEL: Record<DocType, string> = { invoice: "Invoice", credit_note: "Credit note", debit_note: "Debit note" };

export function InvoicesTab() {
  const { can } = useSession();
  const [filter, setFilter] = useState<"all" | "draft" | "unpaid" | "posted">("all");
  const [offset, setOffset] = useState(0);
  const linked = useSearchParams().get("invoice"); // a notice can point at one invoice
  const [open, setOpen] = useState<string | null>(linked && /^[0-9a-f-]{36}$/.test(linked) ? linked : null);
  const [creating, setCreating] = useState<DocType | null>(null);
  const params = { status: filter === "draft" || filter === "posted" ? filter : undefined, unpaid: filter === "unpaid" ? true : undefined, limit: PAGE, offset };
  const invoices = useQuery({ queryKey: commerceKeys.invoices(params), queryFn: () => api.get<Paged<Invoice>>("/commerce/invoices", params), placeholderData: (p) => p });
  const list = invoices.data?.items ?? [];

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <Segmented size="sm" value={filter} onChange={(v) => { setFilter(v); setOffset(0); }} options={[{ value: "all", label: "All" }, { value: "draft", label: "Drafts" }, { value: "unpaid", label: "Unpaid" }, { value: "posted", label: "Posted" }]} />
        {can("commerce.invoices.manage") && (
          <div className="flex gap-2">
            <Button size="sm" onClick={() => setCreating("credit_note")}>Credit note</Button>
            <Button size="sm" variant="primary" icon={<Plus className="h-3.5 w-3.5" />} onClick={() => setCreating("invoice")}>New invoice</Button>
          </div>
        )}
      </div>
      <Card>
        <DataState loading={invoices.isPending} error={invoices.error} onRetry={() => void invoices.refetch()} empty={list.length === 0}
          emptyState={<EmptyState icon={<FileText className="h-6 w-6" />} title="No invoices yet" description="Raise a GST invoice: numbering, place of supply and CGST/SGST or IGST are handled for you." />}>
          <Table>
            <THead><tr><Th>Number</Th><Th>Customer</Th><Th>Date</Th><Th>Due</Th><Th num>Total</Th><Th num>Outstanding</Th><Th>Status</Th></tr></THead>
            <tbody>
              {list.map((i) => (
                <Tr key={i.id} interactive tabIndex={0} onClick={() => setOpen(i.id)} onKeyDown={(e) => { if (e.key === "Enter") setOpen(i.id); }}>
                  <Td><div className="font-medium text-ink">{i.number ?? "Draft"}</div>{i.doc_type !== "invoice" && <Badge tone="info">{DOC_LABEL[i.doc_type]}</Badge>}</Td>
                  <Td className="text-ink-2">{i.customer_name}</Td>
                  <Td className="text-[13px]">{fmtDate(i.invoice_date)}</Td>
                  <Td className="text-[13px]">{fmtDate(i.due_date)}</Td>
                  <Td num><Money value={i.doc_type === "credit_note" ? -i.total_minor : i.total_minor} /></Td>
                  <Td num><Money value={i.outstanding_minor} /></Td>
                  <Td><StatusBadge status={i.status} /></Td>
                </Tr>
              ))}
            </tbody>
          </Table>
          {invoices.data && <div className="border-t border-line px-5 py-2"><Pagination total={invoices.data.total ?? 0} limit={PAGE} offset={offset} onChange={setOffset} /></div>}
        </DataState>
      </Card>
      {creating && <InvoiceForm docType={creating} onClose={() => setCreating(null)} onSaved={(i) => setOpen(i.id)} />}
      {open && <InvoiceSheet id={open} onClose={() => setOpen(null)} />}
    </div>
  );
}

interface LineState { key: number; description: string; hsn_sac: string; quantity: string; rate_minor: number | null; gst_rate_bps: number; account: string }
let key = 0;
const blank = (gst = 0, account = ""): LineState => ({ key: ++key, description: "", hsn_sac: "", quantity: "1", rate_minor: null, gst_rate_bps: gst, account });

function InvoiceForm({ docType: initialType, original, onClose, onSaved }: { docType: DocType; original?: Invoice; onClose: () => void; onSaved?: (i: Invoice) => void }) {
  const sync = useCommerceSync();
  const customers = useParties("customer");
  const { slabs } = useTaxRules();
  const [docType, setDocType] = useState<DocType>(initialType);
  const [customer, setCustomer] = useState(original?.customer_id ?? "");
  const [originalId, setOriginalId] = useState(original?.id ?? "");
  const [date, setDate] = useState(todayIST());
  const [due, setDue] = useState("");
  const [pos, setPos] = useState("");
  const [reason, setReason] = useState("");
  const [notes, setNotes] = useState("");
  const [lines, setLines] = useState<LineState[]>([blank()]);
  const originals = useQuery({
    queryKey: [...commerceKeys.all, "originals", customer],
    enabled: Boolean(customer) && docType !== "invoice",
    queryFn: () => api.get<Paged<Invoice>>("/commerce/invoices", { customer_id: customer, status: "posted", limit: 200 }),
  });
  const edit = (k: number, patch: Partial<LineState>) => setLines((prev) => prev.map((l) => (l.key === k ? { ...l, ...patch } : l)));
  const subtotal = lines.reduce((s, l) => s + Math.round((l.rate_minor ?? 0) * (Number(l.quantity) || 0)), 0);
  const save = useMutation({
    mutationFn: () => api.post<Invoice>("/commerce/invoices", {
      customer_id: customer, doc_type: docType, original_invoice_id: docType === "invoice" ? null : originalId || null, invoice_date: date,
      due_date: due || null, place_of_supply: pos || null, reason: docType === "invoice" ? null : reason.trim() || null, notes: notes.trim() || null,
      lines: lines.map((l) => ({ description: l.description.trim(), hsn_sac: l.hsn_sac || null, quantity_milli: Math.round((Number(l.quantity) || 0) * 1000), rate_minor: l.rate_minor ?? 0, gst_rate_bps: l.gst_rate_bps, account: l.account || null })),
    }),
    onSuccess: (i) => { sync(); toast.success(`${DOC_LABEL[i.doc_type]} saved as a draft`, { description: "The number is assigned when it is submitted." }); onSaved?.(i); onClose(); },
  });
  const errors = formErrors(save.error, ["customer_id", "original_invoice_id", "invoice_date", "due_date", "place_of_supply", "reason"]);
  const valid = customer && date && lines.every((l) => l.description.trim() && l.rate_minor !== null && Number(l.quantity) > 0)
    && (docType === "invoice" || (originalId && reason.trim().length > 0));
  const submit = (e: FormEvent) => { e.preventDefault(); if (valid) save.mutate(); };

  return (
    <Dialog open onOpenChange={(o) => { if (!o && !save.isPending) onClose(); }} size="xl" title={`New ${DOC_LABEL[docType].toLowerCase()}`}
      footer={<><span className="mr-auto text-[13px] text-ink-3">Before tax: <Money value={subtotal} /></span><Button variant="ghost" onClick={onClose} disabled={save.isPending}>Cancel</Button><Button variant="primary" type="submit" form="invoice-form" disabled={!valid} loading={save.isPending}>Save draft</Button></>}>
      <form id="invoice-form" onSubmit={submit} className="space-y-5">
        {!original && <Segmented value={docType} onChange={setDocType} options={[{ value: "invoice", label: "Invoice" }, { value: "credit_note", label: "Credit note" }, { value: "debit_note", label: "Debit note" }]} />}
        <div className="grid gap-4 sm:grid-cols-4">
          <Field label="Customer" error={errors.fields.customer_id} className="sm:col-span-2">
            {(p) => <Select {...p} value={customer} disabled={Boolean(original)} onChange={(e) => { setCustomer(e.target.value); setOriginalId(""); }}><option value="">Choose a customer</option>{(customers.data?.items ?? []).filter((c) => c.status === "active").map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}</Select>}
          </Field>
          <Field label="Date" error={errors.fields.invoice_date}>{(p) => <Input {...p} type="date" value={date} onChange={(e) => setDate(e.target.value)} />}</Field>
          <Field label="Due" optional error={errors.fields.due_date}>{(p) => <Input {...p} type="date" value={due} onChange={(e) => setDue(e.target.value)} />}</Field>
          {docType !== "invoice" && (
            <>
              <Field label="Against invoice" error={errors.fields.original_invoice_id} className="sm:col-span-2">
                {(p) => <Select {...p} value={originalId} onChange={(e) => setOriginalId(e.target.value)} disabled={Boolean(original)}><option value="">Choose the original</option>{(originals.data?.items ?? (original ? [original] : [])).filter((i) => i.doc_type === "invoice").map((i) => <option key={i.id} value={i.id}>{i.number} · {fmtDate(i.invoice_date)}</option>)}</Select>}
              </Field>
              <Field label="Reason" error={errors.fields.reason} className="sm:col-span-2">{(p) => <Input {...p} value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Discount agreed after delivery" />}</Field>
            </>
          )}
          <Field label="Place of supply" optional error={errors.fields.place_of_supply} hint="From the customer if empty.">
            {(p) => <Select {...p} value={pos} onChange={(e) => setPos(e.target.value)}><option value="">From the customer</option>{STATES.map((s) => <option key={s.code} value={s.code}>{s.name}</option>)}</Select>}
          </Field>
        </div>
        <div>
          <div className="mb-2 flex items-center justify-between"><span className="text-[13px] font-medium text-ink-2">Lines</span><Button size="sm" variant="ghost" icon={<Plus className="h-3.5 w-3.5" />} onClick={() => setLines((p) => [...p, blank(p.at(-1)?.gst_rate_bps, p.at(-1)?.account)])}>Add line</Button></div>
          <div className="space-y-3">
            {lines.map((l, i) => (
              <div key={l.key} className="grid gap-2 rounded-[12px] border border-line p-3 sm:grid-cols-12">
                <Input aria-label={`Line ${i + 1} description`} placeholder="Description" className="sm:col-span-4" value={l.description} onChange={(e) => edit(l.key, { description: e.target.value })} />
                <Input aria-label={`Line ${i + 1} HSN/SAC`} placeholder="HSN/SAC" className="font-mono sm:col-span-2" value={l.hsn_sac} onChange={(e) => edit(l.key, { hsn_sac: e.target.value.replace(/\D/g, "").slice(0, 8) })} />
                <Input aria-label={`Line ${i + 1} quantity`} inputMode="decimal" className="text-right sm:col-span-1" value={l.quantity} onChange={(e) => edit(l.key, { quantity: e.target.value })} />
                <div className="sm:col-span-2"><MoneyInput aria-label={`Line ${i + 1} rate`} value={l.rate_minor} onValueChange={(v) => edit(l.key, { rate_minor: v })} /></div>
                <div className="sm:col-span-2"><GstRateInput aria-label={`Line ${i + 1} GST rate`} value={l.gst_rate_bps} onChange={(bps) => edit(l.key, { gst_rate_bps: bps })} slabs={slabs} /></div>
                <div className="flex justify-end sm:col-span-1"><Button size="icon" variant="ghost" aria-label={`Remove line ${i + 1}`} disabled={lines.length === 1} onClick={() => setLines((p) => p.filter((x) => x.key !== l.key))}><Trash2 className="h-4 w-4" /></Button></div>
                <div className="sm:col-span-12"><AccountSelect aria-label={`Line ${i + 1} account`} value={l.account} onChange={(id) => edit(l.key, { account: id })} filter={isIncomeAccount} placeholder="Sales revenue (default)" /></div>
              </div>
            ))}
          </div>
        </div>
        <Field label="Notes" optional hint="Printed on the invoice.">{(p) => <Textarea {...p} rows={2} value={notes} onChange={(e) => setNotes(e.target.value)} />}</Field>
        <FormError message={errors.general} />
      </form>
    </Dialog>
  );
}

function InvoiceSheet({ id, onClose }: { id: string; onClose: () => void }) {
  const { can } = useSession();
  const sync = useCommerceSync();
  const manage = can("commerce.invoices.manage");
  const inv = useQuery({ queryKey: commerceKeys.invoice(id), queryFn: () => api.get<Invoice>(`/commerce/invoices/${id}`) });
  const [action, setAction] = useState<"void" | "credit" | "receipt" | "apply" | "ask" | null>(null);
  const [reason, setReason] = useState("");
  const [target, setTarget] = useState("");
  const [applyAmount, setApplyAmount] = useState<number | null>(null);
  const i = inv.data;
  const submit = useMutation({
    mutationFn: () => api.post<Invoice>(`/commerce/invoices/${id}/submit`),
    onSuccess: (r) => { sync(); toast.success(r.status === "posted" ? `${r.number} posted` : "Sent for approval"); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const voidIt = useMutation({ mutationFn: () => api.post(`/commerce/invoices/${id}/void`, { reason: reason.trim() }), onSuccess: () => { sync(); toast.success("Voided"); setAction(null); } });
  const openInvoices = useQuery({
    queryKey: [...commerceKeys.all, "apply-targets", i?.customer_id],
    enabled: action === "apply" && Boolean(i),
    queryFn: () => api.get<Paged<Invoice>>("/commerce/invoices", { customer_id: i!.customer_id, unpaid: true, status: "posted", limit: 200 }),
  });
  const apply = useMutation({
    mutationFn: () => api.post(`/commerce/invoices/${id}/apply-credit`, { invoice_id: target, amount_minor: applyAmount }),
    onSuccess: () => { sync(); toast.success("Credit applied"); setAction(null); },
  });
  const citations = uniqueRules(i?.tax_detail?.gst_citations);

  return (
    <Sheet open onOpenChange={(o) => { if (!o) onClose(); }} width="xl" title={i ? `${DOC_LABEL[i.doc_type]} ${i.number ?? "(draft)"}` : "Invoice"} description={i?.customer_name}
      footer={i && (
        <div className="flex w-full flex-wrap justify-end gap-2">
          {manage && i.status === "draft" && <Button variant="ghost" icon={<Ban className="h-4 w-4" />} onClick={() => { voidIt.reset(); setReason(""); setAction("void"); }}>Void</Button>}
          {manage && i.status === "posted" && i.doc_type === "invoice" && <Button onClick={() => setAction("credit")}>Issue credit note</Button>}
          {manage && i.status === "posted" && i.doc_type === "credit_note" && i.outstanding_minor > 0 && <Button onClick={() => { apply.reset(); setAction("apply"); }}>Apply to an invoice</Button>}
          {manage && (i.status === "draft" || i.status === "rejected") && <Button variant="primary" icon={<Send className="h-4 w-4" />} loading={submit.isPending} onClick={() => submit.mutate()}>Submit</Button>}
          {manage && i.status === "posted" && i.doc_type !== "credit_note" && i.outstanding_minor > 0 && <Button onClick={() => setAction("ask")}>Ask when they will pay</Button>}
          {can("commerce.payments.manage") && i.status === "posted" && i.doc_type !== "credit_note" && i.outstanding_minor > 0 && <Button variant="primary" icon={<Wallet className="h-4 w-4" />} onClick={() => setAction("receipt")}>Record receipt</Button>}
          <Button onClick={onClose}>Close</Button>
        </div>
      )}>
      <DataState loading={inv.isPending} error={inv.error} onRetry={() => void inv.refetch()} empty={false} emptyState={null}>
        {i && (
          <div className="space-y-5">
            <div className="flex flex-wrap gap-1.5"><StatusBadge status={i.status} /><Badge>{i.supply_type === "inter_state" ? "Inter-state · IGST" : i.supply_type === "intra_state" ? "Intra-state · CGST+SGST" : i.supply_type.replace(/_/g, " ")}</Badge>{i.tax_detail?.zero_rated && <Badge tone="info">Zero-rated</Badge>}</div>
            <dl className="grid grid-cols-2 gap-x-6 gap-y-4 rounded-[12px] border border-line p-4 sm:grid-cols-4">
              <Fact label="Date">{fmtDate(i.invoice_date)}</Fact><Fact label="Due">{fmtDate(i.due_date)}</Fact>
              <Fact label="Place of supply">{i.place_of_supply ?? "—"}</Fact><Fact label="Outstanding"><Money value={i.outstanding_minor} /></Fact>
              {i.reason && <Fact label="Reason" className="col-span-2 sm:col-span-4">{i.reason}</Fact>}
            </dl>
            {i.status === "posted" && i.doc_type !== "credit_note" && <InvoiceTalk invoiceId={i.id} />}
            <Table>
              <THead><tr><Th>Line</Th><Th>Account</Th><Th num>Taxable</Th><Th num>GST</Th></tr></THead>
              <tbody>{(i.lines ?? []).map((l) => <Tr key={l.id}><Td><div className="text-ink">{l.description}</div><div className="text-xs text-ink-3">{l.quantity_milli / 1000} × <Money value={l.rate_minor} />{l.hsn_sac ? ` · ${l.hsn_sac}` : ""}</div></Td><Td className="text-[13px] text-ink-2">{l.account_code} · {l.account_name}</Td><Td num><Money value={l.taxable_minor} /></Td><Td num>{ratePct(l.gst_rate_bps)}</Td></Tr>)}</tbody>
            </Table>
            <div className="ml-auto max-w-sm space-y-1.5 rounded-[12px] border border-line p-4 text-sm">
              {[["Taxable value", i.taxable_minor], ["CGST", i.cgst_minor], ["SGST", i.sgst_minor], ["IGST", i.igst_minor]].filter(([, v], n) => n === 0 || Number(v) > 0).map(([l, v]) => <div key={String(l)} className="flex justify-between text-ink-2"><span>{l}</span><Money value={Number(v)} /></div>)}
              <div className="flex justify-between font-semibold text-ink"><span>Total</span><Money value={i.total_minor} /></div>
              <div className="flex flex-wrap gap-1 pt-1">{citations.map((r) => <RuleBadge key={r.rule_id} rule={r} label="GST slabs" />)}</div>
            </div>
            {i.tax_detail?.unverified_rules && <UnverifiedNote />}
          </div>
        )}
      </DataState>
      {action === "credit" && i && <InvoiceForm docType="credit_note" original={i} onClose={() => setAction(null)} />}
      {action === "ask" && i && <AskPaymentDialog invoice={i} onClose={() => setAction(null)} />}
      {action === "receipt" && i && <PaymentDialog direction="inbound" partyId={i.customer_id} preselect={{ invoice_id: i.id }} onClose={() => setAction(null)} />}
      <ConfirmDialog open={action === "void"} onOpenChange={(o) => { if (!o) setAction(null); }} title="Void this draft?" description="Drafts have no number yet; voiding keeps it for the record." confirmLabel="Void" busy={voidIt.isPending} error={errorText(voidIt.error)} onConfirm={() => { if (reason.trim().length >= 10) voidIt.mutate(); }}>
        <Field label="Reason" hint="At least 10 characters.">{(p) => <Textarea {...p} rows={2} value={reason} onChange={(e) => setReason(e.target.value)} />}</Field>
      </ConfirmDialog>
      <ConfirmDialog open={action === "apply"} onOpenChange={(o) => { if (!o) setAction(null); }} tone="primary" title="Apply this credit" description="Reduces what the customer owes on another invoice." confirmLabel="Apply" busy={apply.isPending} error={errorText(apply.error)} onConfirm={() => { if (target && applyAmount) apply.mutate(); }}>
        <div className="space-y-3">
          <Field label="Invoice">{(p) => <Select {...p} value={target} onChange={(e) => { setTarget(e.target.value); const t = openInvoices.data?.items.find((x) => x.id === e.target.value); if (t && i) setApplyAmount(Math.min(t.outstanding_minor, i.outstanding_minor)); }}><option value="">Choose</option>{(openInvoices.data?.items ?? []).filter((x) => x.doc_type !== "credit_note").map((x) => <option key={x.id} value={x.id}>{x.number} · owes {(x.outstanding_minor / 100).toLocaleString("en-IN")}</option>)}</Select>}</Field>
          <Field label="Amount">{(p) => <MoneyInput {...p} value={applyAmount} onValueChange={setApplyAmount} />}</Field>
        </div>
      </ConfirmDialog>
    </Sheet>
  );
}
