"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import { AlertTriangle, Ban, CheckCircle2, FileUp, Paperclip, Plus, ReceiptText, Send, Trash2, Undo2, Wallet } from "lucide-react";
import { useRef, useState, type FormEvent } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Badge, Callout, Card, EmptyState, StatusBadge } from "@/components/ui/card";
import { ConfirmDialog } from "@/components/ui/confirm";
import { Checkbox, Field, Input, MoneyInput, Select, Textarea } from "@/components/ui/input";
import { Dialog, Segmented, Sheet } from "@/components/ui/overlay";
import { DataState, Money, Pagination, Table, Td, Th, THead, Tr } from "@/components/ui/table";
import { Fact } from "@/components/org/shared";
import { api, errorMessage, type Page as Paged } from "@/lib/api";
import { fmtDate, todayIST } from "@/lib/format";
import { STATES } from "@/lib/india";
import { factText } from "@/lib/plain-facts";
import { useSession } from "@/lib/session";
import { PaymentDialog } from "./payments";
import {
  AccountSelect, errorText, FormError, formErrors, GstRateInput, isSpendAccount, uniqueRules, RuleBadge, UnverifiedNote, useCommerceSync, useParties, useTaxRules,
} from "./shared";
import { commerceKeys, ratePct, type Bill, type DuplicateFlag } from "./types";

const PAGE = 50;
type Filter = "all" | "draft" | "pending" | "unpaid" | "posted";

export function BillsTab() {
  const { can } = useSession();
  const [filter, setFilter] = useState<Filter>("all");
  const [offset, setOffset] = useState(0);
  const [openId, setOpenId] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const params = { status: filter === "draft" || filter === "pending" || filter === "posted" ? filter : undefined, unpaid: filter === "unpaid" ? true : undefined, limit: PAGE, offset };
  const bills = useQuery({
    queryKey: commerceKeys.bills(params),
    queryFn: () => api.get<Paged<Bill>>("/commerce/bills", params),
    placeholderData: (prev) => prev,
  });
  const list = bills.data?.items ?? [];

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <Segmented size="sm" value={filter} onChange={(v) => { setFilter(v); setOffset(0); }} options={[
          { value: "all", label: "All" }, { value: "draft", label: "Drafts" }, { value: "pending", label: "Awaiting approval" },
          { value: "unpaid", label: "Unpaid" }, { value: "posted", label: "Posted" },
        ]} />
        {can("commerce.bills.manage") && <Button size="sm" variant="primary" icon={<Plus className="h-3.5 w-3.5" />} onClick={() => setCreating(true)}>New bill</Button>}
      </div>
      <Card>
        <DataState loading={bills.isPending} error={bills.error} onRetry={() => void bills.refetch()} empty={list.length === 0}
          emptyState={<EmptyState icon={<ReceiptText className="h-6 w-6" />} title={filter === "all" ? "No bills yet" : "Nothing here"}
            description={filter === "all" ? "Record a vendor bill: GST and TDS are worked out from the vendor and the rules, then it goes through approvals." : undefined} />}>
          <Table>
            <THead><tr><Th>Bill</Th><Th>Vendor</Th><Th>Due</Th><Th num>Total</Th><Th num>TDS</Th><Th num>Outstanding</Th><Th>Status</Th></tr></THead>
            <tbody>
              {list.map((b) => (
                <Tr key={b.id} interactive tabIndex={0} onClick={() => setOpenId(b.id)} onKeyDown={(e) => { if (e.key === "Enter") setOpenId(b.id); }}>
                  <Td>
                    <div className="flex items-center gap-1.5 font-medium text-ink">{b.invoice_number}
                      {b.duplicate_flags.length > 0 && !b.duplicates_cleared_reason && <AlertTriangle className="h-3.5 w-3.5 text-warn" aria-label="Possible duplicate" />}
                    </div>
                    <div className="text-xs text-ink-3">{fmtDate(b.bill_date)}</div>
                  </Td>
                  <Td className="text-ink-2">{b.vendor_name}</Td>
                  <Td className="text-[13px] text-ink-2">{fmtDate(b.due_date)}</Td>
                  <Td num><Money value={b.total_minor} /></Td>
                  <Td num muted={b.tds_minor === 0}><Money value={b.tds_minor} /></Td>
                  <Td num><Money value={b.outstanding_minor} /></Td>
                  <Td><div className="flex flex-wrap gap-1"><StatusBadge status={b.status} />{b.status === "posted" && b.payment_status !== "unpaid" && <StatusBadge status={b.payment_status} />}{b.match_status === "mismatch" && <Badge tone="neg">Match exception</Badge>}</div></Td>
                </Tr>
              ))}
            </tbody>
          </Table>
          {bills.data && <div className="border-t border-line px-5 py-2"><Pagination total={bills.data.total ?? 0} limit={PAGE} offset={offset} onChange={setOffset} /></div>}
        </DataState>
      </Card>
      {creating && <BillForm bill={null} onClose={() => setCreating(false)} onSaved={(b) => setOpenId(b.id)} />}
      {openId && <BillSheet id={openId} onClose={() => setOpenId(null)} />}
    </div>
  );
}

/* ------------------------------------ form ----------------------------------- */

interface LineState { key: number; description: string; hsn_sac: string; quantity: string; rate_minor: number | null; gst_rate_bps: number; account: string; itc_eligible: boolean }

let lineKey = 0;
const blankLine = (account = "", gst = 0): LineState => ({ key: ++lineKey, description: "", hsn_sac: "", quantity: "1", rate_minor: null, gst_rate_bps: gst, account, itc_eligible: true });

export function BillForm({ bill, onClose, onSaved }: { bill: Bill | null; onClose: () => void; onSaved?: (b: Bill) => void }) {
  const sync = useCommerceSync();
  const vendors = useParties("vendor");
  const { slabs, sections } = useTaxRules();
  const [vendorId, setVendorId] = useState(bill?.vendor_id ?? "");
  const [number, setNumber] = useState(bill?.invoice_number ?? "");
  const [billDate, setBillDate] = useState(bill?.bill_date ?? todayIST());
  const [dueDate, setDueDate] = useState(bill?.due_date ?? "");
  const [pos, setPos] = useState(bill?.place_of_supply ?? "");
  const [tdsKey, setTdsKey] = useState<string | null>(bill?.tds_key ?? null);
  const [applyTds, setApplyTds] = useState(bill ? !bill.tax_detail?.tds_skipped : true);
  const [notes, setNotes] = useState(bill?.notes ?? "");
  const [lines, setLines] = useState<LineState[]>(() => bill?.lines?.map((l) => ({
    key: ++lineKey, description: l.description, hsn_sac: l.hsn_sac ?? "", quantity: String(l.quantity_milli / 1000), rate_minor: l.rate_minor,
    gst_rate_bps: l.gst_rate_bps, account: l.account_id, itc_eligible: l.itc_eligible ?? true,
  })) ?? [blankLine()]);
  const vendor = (vendors.data?.items ?? []).find((v) => v.id === vendorId);
  const effectiveTds = tdsKey ?? vendor?.default_tds_key ?? "";
  const edit = (key: number, patch: Partial<LineState>) => setLines((prev) => prev.map((l) => (l.key === key ? { ...l, ...patch } : l)));
  const subtotal = lines.reduce((sum, l) => sum + Math.round((l.rate_minor ?? 0) * (Number(l.quantity) || 0)), 0);

  const body = () => ({
    vendor_id: vendorId, invoice_number: number.trim(), bill_date: billDate, due_date: dueDate || null, place_of_supply: pos || null,
    tds_key: effectiveTds || null, apply_tds: applyTds, notes: notes.trim() || null,
    lines: lines.map((l) => ({
      description: l.description.trim(), hsn_sac: l.hsn_sac.trim() || null, quantity_milli: Math.round((Number(l.quantity) || 0) * 1000),
      rate_minor: l.rate_minor ?? 0, gst_rate_bps: l.gst_rate_bps, account: l.account || null, itc_eligible: l.itc_eligible,
    })),
  });
  const save = useMutation({
    mutationFn: () => (bill ? api.put<Bill>(`/commerce/bills/${bill.id}`, body()) : api.post<Bill>("/commerce/bills", body())),
    onSuccess: (saved) => {
      sync();
      toast.success(bill ? "Bill updated" : "Bill saved as a draft", { description: saved.duplicate_flags.length ? "It looks like a bill you already have — check it before submitting." : undefined });
      onSaved?.(saved);
      onClose();
    },
  });
  const errors = formErrors(save.error, ["vendor_id", "invoice_number", "bill_date", "due_date", "place_of_supply", "tds_key"]);
  const valid = vendorId && number.trim() && billDate && lines.length > 0 && lines.every((l) => l.description.trim() && l.rate_minor !== null && Number(l.quantity) > 0 && (l.account || vendor?.default_account_id));
  const submit = (e: FormEvent) => { e.preventDefault(); if (valid) save.mutate(); };

  return (
    <Dialog open onOpenChange={(o) => { if (!o && !save.isPending) onClose(); }} size="xl" title={bill ? `Edit bill ${bill.invoice_number}` : "New vendor bill"}
      description="GST (CGST+SGST or IGST) and TDS are worked out by the server from the vendor, the place of supply and the rules when you save."
      footer={<><span className="mr-auto text-[13px] text-ink-3">Before tax: <Money value={subtotal} /></span>
        <Button variant="ghost" onClick={onClose} disabled={save.isPending}>Cancel</Button>
        <Button variant="primary" type="submit" form="bill-form" disabled={!valid} loading={save.isPending}>{bill ? "Save" : "Save draft"}</Button></>}>
      <form id="bill-form" onSubmit={submit} className="space-y-5">
        <div className="grid gap-4 sm:grid-cols-4">
          <Field label="Vendor" error={errors.fields.vendor_id} className="sm:col-span-2">
            {(p) => <Select {...p} value={vendorId} onChange={(e) => setVendorId(e.target.value)} disabled={Boolean(bill)}><option value="">Choose a vendor</option>{(vendors.data?.items ?? []).filter((v) => v.status === "active").map((v) => <option key={v.id} value={v.id}>{v.name}{v.gstin ? ` · ${v.gstin}` : ""}</option>)}</Select>}
          </Field>
          <Field label="Vendor's invoice no." error={errors.fields.invoice_number}>{(p) => <Input {...p} value={number} onChange={(e) => setNumber(e.target.value)} maxLength={64} />}</Field>
          <Field label="Bill date" error={errors.fields.bill_date}>{(p) => <Input {...p} type="date" value={billDate} onChange={(e) => setBillDate(e.target.value)} />}</Field>
          <Field label="Due date" optional error={errors.fields.due_date} hint={vendor ? `Default: ${vendor.payment_terms_days} days` : undefined}>{(p) => <Input {...p} type="date" value={dueDate} onChange={(e) => setDueDate(e.target.value)} />}</Field>
          <Field label="Place of supply" optional error={errors.fields.place_of_supply} hint="Usually your state.">
            {(p) => <Select {...p} value={pos} onChange={(e) => setPos(e.target.value)}><option value="">Work it out</option>{STATES.map((s) => <option key={s.code} value={s.code}>{s.name}</option>)}</Select>}
          </Field>
          <Field label="TDS section" optional error={errors.fields.tds_key} className="sm:col-span-2" hint={vendor?.default_tds_key && tdsKey === null ? "From the vendor's usual section." : undefined}>
            {(p) => sections.length ? (
              <Select {...p} value={effectiveTds} onChange={(e) => setTdsKey(e.target.value)}><option value="">No TDS</option>{sections.map((s) => <option key={s.key} value={s.key}>{s.title}</option>)}</Select>
            ) : <Input {...p} value={effectiveTds} placeholder="e.g. professional_fees" onChange={(e) => setTdsKey(e.target.value.trim().toLowerCase())} />}
          </Field>
        </div>
        {effectiveTds && <label className="flex items-center gap-2.5 text-sm text-ink"><Checkbox checked={applyTds} onChange={(e) => setApplyTds(e.target.checked)} /> Deduct TDS on this bill (thresholds are checked by the server)</label>}

        <div>
          <div className="mb-2 flex items-center justify-between">
            <span className="text-[13px] font-medium text-ink-2">Lines</span>
            <Button size="sm" variant="ghost" icon={<Plus className="h-3.5 w-3.5" />} onClick={() => setLines((prev) => [...prev, blankLine(prev.at(-1)?.account, prev.at(-1)?.gst_rate_bps)])}>Add line</Button>
          </div>
          <div className="space-y-3">
            {lines.map((l, i) => (
              <div key={l.key} className="grid gap-2 rounded-[12px] border border-line p-3 sm:grid-cols-12">
                <Input aria-label={`Line ${i + 1} description`} placeholder="Description" className="sm:col-span-4" value={l.description} onChange={(e) => edit(l.key, { description: e.target.value })} />
                <Input aria-label={`Line ${i + 1} HSN/SAC`} placeholder="HSN/SAC" className="font-mono sm:col-span-2" value={l.hsn_sac} onChange={(e) => edit(l.key, { hsn_sac: e.target.value.replace(/\D/g, "").slice(0, 8) })} />
                <Input aria-label={`Line ${i + 1} quantity`} inputMode="decimal" className="text-right sm:col-span-1" value={l.quantity} onChange={(e) => edit(l.key, { quantity: e.target.value })} />
                <div className="sm:col-span-2"><MoneyInput aria-label={`Line ${i + 1} rate`} value={l.rate_minor} onValueChange={(v) => edit(l.key, { rate_minor: v })} /></div>
                <div className="sm:col-span-2"><GstRateInput aria-label={`Line ${i + 1} GST rate`} value={l.gst_rate_bps} onChange={(bps) => edit(l.key, { gst_rate_bps: bps })} slabs={slabs} /></div>
                <div className="flex items-center justify-end sm:col-span-1">
                  <Button size="icon" variant="ghost" aria-label={`Remove line ${i + 1}`} disabled={lines.length === 1} onClick={() => setLines((prev) => prev.filter((x) => x.key !== l.key))}><Trash2 className="h-4 w-4" /></Button>
                </div>
                <div className="sm:col-span-8"><AccountSelect aria-label={`Line ${i + 1} account`} value={l.account} onChange={(id) => edit(l.key, { account: id })} filter={isSpendAccount} placeholder={vendor?.default_account_id ? "Vendor’s usual account" : "Choose an expense account"} /></div>
                <label className="flex items-center gap-2 text-[13px] text-ink-2 sm:col-span-4"><Checkbox checked={l.itc_eligible} onChange={(e) => edit(l.key, { itc_eligible: e.target.checked })} /> Input tax credit eligible</label>
              </div>
            ))}
          </div>
        </div>
        <Field label="Notes" optional>{(p) => <Textarea {...p} rows={2} value={notes} onChange={(e) => setNotes(e.target.value)} />}</Field>
        <FormError message={errors.general} />
      </form>
    </Dialog>
  );
}

/* ------------------------------------ sheet ---------------------------------- */

type Action = "edit" | "void" | "reverse" | "clear" | "override" | "pay" | null;

export function BillSheet({ id, onClose }: { id: string; onClose: () => void }) {
  const { can } = useSession();
  const sync = useCommerceSync();
  const manage = can("commerce.bills.manage");
  const bill = useQuery({ queryKey: commerceKeys.bill(id), queryFn: () => api.get<Bill>(`/commerce/bills/${id}`) });
  const [action, setAction] = useState<Action>(null);
  const [reason, setReason] = useState("");
  const [reverseOn, setReverseOn] = useState(todayIST());
  const fileRef = useRef<HTMLInputElement>(null);
  const b = bill.data;

  const submit = useMutation({
    mutationFn: () => api.post<Bill>(`/commerce/bills/${id}/submit`),
    onSuccess: (r) => { sync(); toast.success(r.status === "posted" ? "Bill posted to the books" : "Sent for approval"); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const reasoned = useMutation({
    mutationFn: (kind: "void" | "clear" | "override" | "reverse") => {
      if (kind === "reverse") return api.post<Bill>(`/commerce/bills/${id}/reverse`, { on: reverseOn, reason: reason.trim() });
      const path = { void: "void", clear: "clear-duplicates", override: "override-match" }[kind];
      return api.post<Bill>(`/commerce/bills/${id}/${path}`, { reason: reason.trim() });
    },
    onSuccess: (_, kind) => {
      sync();
      toast.success({ void: "Bill voided", clear: "Marked as not a duplicate", override: "Match exception overridden", reverse: "Reversal sent for approval" }[kind]);
      setAction(null); setReason("");
    },
  });
  const attach = useMutation({
    mutationFn: (file: File) => { const form = new FormData(); form.append("file", file); return api.upload<Bill>(`/commerce/bills/${id}/attach`, form); },
    onSuccess: (r) => { sync(); toast.success("Attached", { description: r.duplicate_flags.some((f) => f.kind === "file_hash") ? "This exact file is already on another bill." : undefined }); },
    onError: (e) => toast.error(errorMessage(e)),
  });

  const open = (a: Action) => { reasoned.reset(); setReason(""); setAction(a); };
  const tds = b?.tax_detail?.tds ?? null;
  const gstRules = uniqueRules(b?.tax_detail?.gst?.rules);
  const editable = b && (b.status === "draft" || b.status === "rejected");
  const dupes = b && b.duplicate_flags.length > 0 && !b.duplicates_cleared_reason;

  return (
    <Sheet open onOpenChange={(o) => { if (!o) onClose(); }} width="xl" title={b ? `Bill ${b.invoice_number}` : "Bill"} description={b?.vendor_name}
      footer={b && (
        <div className="flex w-full flex-wrap items-center justify-end gap-2">
          {manage && editable && <Button variant="ghost" icon={<Ban className="h-4 w-4" />} onClick={() => open("void")}>Void</Button>}
          {manage && b.status === "posted" && b.settled_minor === 0 && <Button variant="ghost" icon={<Undo2 className="h-4 w-4" />} onClick={() => open("reverse")}>Reverse</Button>}
          {manage && editable && <Button onClick={() => setAction("edit")}>Edit</Button>}
          {manage && editable && <Button variant="primary" icon={<Send className="h-4 w-4" />} loading={submit.isPending} disabled={b.duplicates_blocking || b.match_status === "mismatch"} onClick={() => submit.mutate()}>Submit</Button>}
          {can("commerce.payments.manage") && b.status === "posted" && b.outstanding_minor > 0 && <Button variant="primary" icon={<Wallet className="h-4 w-4" />} onClick={() => setAction("pay")}>Pay</Button>}
          <Button onClick={onClose}>Close</Button>
        </div>
      )}>
      <DataState loading={bill.isPending} error={bill.error} onRetry={() => void bill.refetch()} empty={false} emptyState={null}>
        {b && (
          <div className="space-y-5">
            <div className="flex flex-wrap gap-1.5">
              <StatusBadge status={b.status} />
              {b.status === "posted" && <StatusBadge status={b.payment_status} />}
              {b.resolution === "solo_self_approved" && <Badge>Self-approved</Badge>}
              {b.reverse_charge && <Badge tone="info">Reverse charge</Badge>}
              <Badge>{b.supply_type === "inter_state" ? "Inter-state · IGST" : b.supply_type === "intra_state" ? "Intra-state · CGST+SGST" : b.supply_type.replace(/_/g, " ")}</Badge>
            </div>

            {dupes && <DuplicateCallout flags={b.duplicate_flags} blocking={b.duplicates_blocking} onClear={manage ? () => open("clear") : undefined} />}
            {b.match_status === "mismatch" && (
              <Callout tone="neg" title="3-way match exception">
                The bill does not agree with the purchase order or goods received{b.po_number ? ` (PO ${b.po_number})` : ""}.
                <MatchLines detail={b.match_detail} />
                {manage && <div className="mt-2"><Button size="sm" onClick={() => open("override")}>Override with a reason</Button></div>}
              </Callout>
            )}
            {b.match_status === "matched" && <Badge tone="pos"><CheckCircle2 className="h-3 w-3" /> Matched to PO and receipt</Badge>}
            {b.match_status === "overridden" && <Callout tone="warn" title="Match exception overridden">{b.match_override_reason}</Callout>}

            <dl className="grid grid-cols-2 gap-x-6 gap-y-4 rounded-[12px] border border-line p-4 sm:grid-cols-4">
              <Fact label="Bill date">{fmtDate(b.bill_date)}</Fact>
              <Fact label="Due">{fmtDate(b.due_date)}</Fact>
              <Fact label="Place of supply">{b.place_of_supply ?? "—"}</Fact>
              <Fact label="Approval">{b.approval_status ? b.approval_status.replace(/_/g, " ") : "Not submitted"}</Fact>
            </dl>

            <Table>
              <THead><tr><Th>Line</Th><Th>Account</Th><Th num>Taxable</Th><Th num>GST</Th></tr></THead>
              <tbody>
                {(b.lines ?? []).map((l) => (
                  <Tr key={l.id}>
                    <Td><div className="text-ink">{l.description}</div><div className="text-xs text-ink-3">{l.quantity_milli / 1000} × <Money value={l.rate_minor} />{l.hsn_sac ? ` · HSN/SAC ${l.hsn_sac}` : ""}{l.itc_eligible === false ? " · no ITC" : ""}</div></Td>
                    <Td className="text-[13px] text-ink-2">{l.account_code} · {l.account_name}</Td>
                    <Td num><Money value={l.taxable_minor} /></Td>
                    <Td num>{ratePct(l.gst_rate_bps)}</Td>
                  </Tr>
                ))}
              </tbody>
            </Table>

            <div className="grid gap-4 sm:grid-cols-2">
              <div className="space-y-1.5 rounded-[12px] border border-line p-4 text-sm">
                <Row label="Taxable value" value={b.taxable_minor} />
                {b.cgst_minor > 0 && <Row label="CGST" value={b.cgst_minor} />}
                {b.sgst_minor > 0 && <Row label="SGST" value={b.sgst_minor} />}
                {b.igst_minor > 0 && <Row label="IGST" value={b.igst_minor} />}
                {b.round_off_minor !== 0 && <Row label="Round-off" value={b.round_off_minor} />}
                <Row label="Bill total" value={b.total_minor} strong />
                <div className="flex flex-wrap gap-1 pt-1">{gstRules.map((r) => <RuleBadge key={r.rule_id} rule={r} label="GST slabs" />)}</div>
              </div>
              <div className="space-y-1.5 rounded-[12px] border border-line p-4 text-sm">
                {tds && tds.tds_minor > 0 ? (
                  <>
                    <Row label={`TDS at ${ratePct(tds.rate_bps)} on`} value={tds.base_minor} />
                    <Row label="TDS to deduct" value={b.tds_minor} strong />
                    <Row label="Cash to pay the vendor" value={b.cash_payable_minor} />
                    <p className="pt-1 text-xs text-ink-3">{tdsReason(tds.reason)}{tds.pan_missing ? " PAN missing: higher rate applied." : ""}</p>
                    <div className="pt-1"><RuleBadge rule={tds.rule} label={tds.rule?.title.split("(")[0]?.trim()} /></div>
                  </>
                ) : (
                  <p className="text-[13px] text-ink-3">{b.tds_key ? (tds ? tdsReason(tds.reason) : "TDS was not applied to this bill.") : "No TDS section on this bill."}</p>
                )}
                {b.status === "posted" && <Row label="Outstanding" value={b.outstanding_minor} />}
              </div>
            </div>
            <UnverifiedNote />

            <section>
              <div className="mb-2 flex items-center justify-between">
                <div className="eyebrow">Attachments</div>
                {manage && b.status !== "void" && (
                  <>
                    <input ref={fileRef} type="file" accept="application/pdf,image/*" className="hidden" onChange={(e) => { const f = e.target.files?.[0]; if (f) attach.mutate(f); e.target.value = ""; }} />
                    <Button size="sm" variant="ghost" icon={<FileUp className="h-3.5 w-3.5" />} loading={attach.isPending} onClick={() => fileRef.current?.click()}>Attach the vendor’s invoice</Button>
                  </>
                )}
              </div>
              {(b.attachments ?? []).length === 0 ? <p className="text-[13px] text-ink-3">No file attached.</p> : (
                <ul className="space-y-1">{(b.attachments ?? []).map((a) => <li key={a.object_id} className="flex items-center gap-2 text-sm text-ink"><Paperclip className="h-3.5 w-3.5 text-ink-3" />{a.filename}</li>)}</ul>
              )}
            </section>
          </div>
        )}
      </DataState>

      {action === "edit" && b && <BillForm bill={b} onClose={() => setAction(null)} />}
      {action === "pay" && b && <PaymentDialog direction="outbound" partyId={b.vendor_id} preselect={{ bill_id: b.id }} onClose={() => setAction(null)} />}
      {(action === "void" || action === "clear" || action === "override" || action === "reverse") && (
        <ConfirmDialog open onOpenChange={(o) => { if (!o) setAction(null); }} tone={action === "void" ? "danger" : "primary"}
          title={{ void: "Void this bill?", clear: "Not a duplicate?", override: "Override the match exception?", reverse: "Reverse this bill?" }[action]}
          description={{
            void: "It is kept for the record but can never be posted.",
            clear: "Say why this bill is genuinely different. Your reason is kept in the audit trail.",
            override: "The bill will post even though it does not agree with the order or receipt. Your reason goes to the approver.",
            reverse: "A reversing entry is sent for approval. The original stays in the books.",
          }[action]}
          confirmLabel={{ void: "Void bill", clear: "Not a duplicate", override: "Override", reverse: "Request reversal" }[action]}
          busy={reasoned.isPending} error={errorText(reasoned.error)} onConfirm={() => { if (reason.trim().length >= 10) reasoned.mutate(action); }}>
          <div className="space-y-3">
            {action === "reverse" && <Field label="Reverse on">{(p) => <Input {...p} type="date" value={reverseOn} onChange={(e) => setReverseOn(e.target.value)} />}</Field>}
            <Field label="Reason" hint="At least 10 characters.">{(p) => <Textarea {...p} rows={2} value={reason} onChange={(e) => setReason(e.target.value)} />}</Field>
          </div>
        </ConfirmDialog>
      )}
    </Sheet>
  );
}

function Row({ label, value, strong }: { label: string; value: number; strong?: boolean }) {
  return <div className={`flex justify-between gap-3 ${strong ? "font-semibold text-ink" : "text-ink-2"}`}><span>{label}</span><Money value={value} /></div>;
}

function tdsReason(reason: string): string {
  const map: Record<string, string> = {
    aggregate_threshold_exceeded: "This year's payments to the vendor crossed the aggregate threshold.",
    single_threshold_exceeded: "This bill crosses the single-payment threshold.",
    below_threshold: "Below the TDS thresholds so far this year.",
    lower_deduction_certificate: "A lower-deduction certificate applies.",
  };
  return map[reason] ?? reason.replace(/_/g, " ");
}

function DuplicateCallout({ flags, blocking, onClear }: { flags: DuplicateFlag[]; blocking: boolean; onClear?: () => void }) {
  return (
    <Callout tone={blocking ? "neg" : "warn"} title={blocking ? "This looks like a duplicate — it cannot be submitted yet" : "Possible duplicate"}>
      <ul className="list-disc space-y-0.5 pl-5">
        {flags.map((f, i) => (
          <li key={i}>
            {f.kind === "near_duplicate" && <>Bill {String(f.invoice_number)} from the same vendor on {fmtDate(String(f.bill_date))} has the same total (<Money value={Number(f.total_minor)} />).</>}
            {f.kind === "file_hash" && <>The same file was uploaded {f.uploaded_by_name ? `by ${String(f.uploaded_by_name)} ` : ""}on {fmtDate(String(f.uploaded_at))}{f.invoice_number ? ` for bill ${String(f.invoice_number)}` : ""}.</>}
            {f.kind === "ai_risk" && <>The attached document looks altered or generated ({Math.round(Number(f.probability) * 100)}% likely). Check it against the vendor’s original.</>}
            {f.kind === "same_number" && <>The vendor already has a bill with this number.</>}
            {!["near_duplicate", "file_hash", "ai_risk", "same_number"].includes(f.kind) && <>{f.kind.replace(/_/g, " ")}</>}
          </li>
        ))}
      </ul>
      {onClear && <div className="mt-2"><Button size="sm" onClick={onClear}>It is not a duplicate</Button></div>}
    </Callout>
  );
}

function MatchLines({ detail }: { detail: Bill["match_detail"] }) {
  const lines = (detail.lines ?? []).filter((l) => l.result === "mismatch");
  if (!lines.length) return null;
  return (
    <ul className="mt-1 list-disc pl-5">
      {lines.map((l, i) => <li key={i}>Line {l.line_no}: {Array.isArray(l.issues) ? l.issues.map((x) => (factText("issue", x).text)).join("; ") : String(l.issues ?? "mismatch")}</li>)}
    </ul>
  );
}
