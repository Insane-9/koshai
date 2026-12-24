"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import { Building2, Landmark, Pencil, Plus, Search, ShieldCheck, ShieldOff, Users } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Badge, Callout, Card, EmptyState, StatusBadge } from "@/components/ui/card";
import { ConfirmDialog } from "@/components/ui/confirm";
import { Field, Input, Textarea } from "@/components/ui/input";
import { Dialog, Sheet } from "@/components/ui/overlay";
import { DataState, Money, Table, Td, Th, THead, Tr } from "@/components/ui/table";
import { Fact, LockHint, lockIcon } from "@/components/org/shared";
import { api, errorMessage, type Page as Paged } from "@/lib/api";
import { fmtDate, fmtDateTime } from "@/lib/format";
import { stateName } from "@/lib/india";
import { useSession } from "@/lib/session";
import { errorText, FormError, formErrors, FrozenBadge, PartyForm, useCommerceSync, useParties } from "./shared";
import { commerceKeys, type BankChange, type Bill, type Invoice, type Party } from "./types";

const BANK_STATUS: Record<string, string> = {
  awaiting_confirmation: "Waiting for a call-back confirmation",
  pending_approval: "Waiting for approval",
  cooling_off: "Cooling off before it takes effect",
  applied: "Applied",
  cancelled: "Cancelled",
  superseded: "Replaced by a newer request",
  rejected: "Rejected",
};

export function PartiesTab({ kind }: { kind: "vendor" | "customer" }) {
  const { can } = useSession();
  const manage = can("commerce.vendors.manage");
  const [q, setQ] = useState("");
  const [openId, setOpenId] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const parties = useParties(kind, q.trim());
  const list = parties.data?.items ?? [];
  const noun = kind === "vendor" ? "vendors" : "customers";

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="relative w-full sm:max-w-xs">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 h-4 w-4 -translate-y-1/2 text-ink-3" aria-hidden="true" />
          <Input aria-label={`Search ${noun}`} placeholder="Name, GSTIN or email" className="pl-8" value={q} onChange={(e) => setQ(e.target.value)} />
        </div>
        {manage && <Button size="sm" variant="primary" icon={<Plus className="h-3.5 w-3.5" />} onClick={() => setCreating(true)}>Add {kind}</Button>}
      </div>
      <Card>
        <DataState loading={parties.isPending} error={parties.error} onRetry={() => void parties.refetch()} empty={list.length === 0}
          emptyState={<EmptyState icon={kind === "vendor" ? <Building2 className="h-6 w-6" /> : <Users className="h-6 w-6" />}
            title={q ? `No ${noun} match` : `No ${noun} yet`}
            description={kind === "vendor" ? "Add suppliers with their GSTIN so CGST/SGST or IGST is worked out for you." : "Add customers to raise GST invoices."} />}>
          <Table>
            <THead><tr><Th>Name</Th><Th>GSTIN</Th><Th>State</Th><Th num>Terms</Th><Th>Status</Th></tr></THead>
            <tbody>
              {list.map((p) => (
                <Tr key={p.id} interactive tabIndex={0} onClick={() => setOpenId(p.id)} onKeyDown={(e) => { if (e.key === "Enter") setOpenId(p.id); }}>
                  <Td>
                    <div className="flex flex-wrap items-center gap-1.5 font-medium text-ink">{p.name}<FrozenBadge party={p} />{p.is_msme && <Badge>MSME</Badge>}</div>
                    {p.email && <div className="text-xs text-ink-3">{p.email}</div>}
                  </Td>
                  <Td className="font-mono text-[12px]">{p.gstin ?? (p.registration === "overseas" ? "Overseas" : "Unregistered")}</Td>
                  <Td className="text-[13px] text-ink-2">{p.state_code ? stateName(p.state_code) : "—"}</Td>
                  <Td num>{p.payment_terms_days}d</Td>
                  <Td><div className="flex flex-wrap gap-1"><StatusBadge status={p.status} />{p.verification_status !== "verified" && <Badge tone="warn">Unverified</Badge>}</div></Td>
                </Tr>
              ))}
            </tbody>
          </Table>
        </DataState>
      </Card>
      {creating && <PartyForm kind={kind} party={null} onClose={() => setCreating(false)} onSaved={(p) => setOpenId(p.id)} />}
      {openId && <PartySheet kind={kind} id={openId} onClose={() => setOpenId(null)} />}
    </div>
  );
}

function PartySheet({ kind, id, onClose }: { kind: "vendor" | "customer"; id: string; onClose: () => void }) {
  const { can } = useSession();
  const sync = useCommerceSync();
  const noun = kind === "vendor" ? "vendor" : "customer";
  const party = useQuery({ queryKey: commerceKeys.party(id), queryFn: () => api.get<Party>(`/commerce/${noun}s/${id}`) });
  const docs = useQuery({
    queryKey: [...commerceKeys.party(id), "docs"],
    queryFn: () => api.get<Paged<Bill | Invoice>>(kind === "vendor" ? "/commerce/bills" : "/commerce/invoices",
      kind === "vendor" ? { vendor_id: id, limit: 20 } : { customer_id: id, limit: 20 }),
  });
  const [editing, setEditing] = useState(false);
  const [bankOpen, setBankOpen] = useState(false);
  const verify = useMutation({
    mutationFn: () => api.post<Party>(`/commerce/${noun}s/${id}/verify`),
    onSuccess: () => { sync(); toast.success("Marked as verified"); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const setStatus = useMutation({
    mutationFn: (status: string) => api.post<Party>(`/commerce/${noun}s/${id}/status`, { status }),
    onSuccess: (p) => { sync(); toast.success(p.status === "active" ? `${p.name} is active again` : `${p.name} archived`); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const p = party.data;
  const manage = can("commerce.vendors.manage");

  return (
    <Sheet open onOpenChange={(o) => { if (!o) onClose(); }} title={p?.name ?? "…"} description={p?.legal_name ?? (kind === "vendor" ? "Vendor" : "Customer")}
      footer={<>{p && manage && <Button variant="ghost" onClick={() => setStatus.mutate(p.status === "active" ? "archived" : "active")} loading={setStatus.isPending}>{p.status === "active" ? "Archive" : "Restore"}</Button>}
        {p && manage && <Button icon={<Pencil className="h-4 w-4" />} onClick={() => setEditing(true)}>Edit</Button>}<Button onClick={onClose}>Close</Button></>}>
      <DataState loading={party.isPending} error={party.error} onRetry={() => void party.refetch()} empty={false} emptyState={null}>
        {p && (
          <div className="space-y-5">
            <div className="flex flex-wrap gap-1.5">
              <StatusBadge status={p.status} /><FrozenBadge party={p} />
              {p.verification_status === "verified" ? <Badge tone="pos"><ShieldCheck className="h-3 w-3" /> Verified</Badge> : <Badge tone="warn">Unverified</Badge>}
              {p.is_msme && <Badge>MSME</Badge>}
            </div>
            {p.verification_status !== "verified" && manage && (
              <Callout tone="warn" title={`This ${noun} has not been verified`}>
                Created from a capture or an import. Check the GSTIN and name against the GST portal, then mark it verified.
                <div className="mt-2"><Button size="sm" loading={verify.isPending} onClick={() => verify.mutate()}>Mark verified</Button></div>
              </Callout>
            )}
            <dl className="grid grid-cols-2 gap-x-6 gap-y-4 rounded-[12px] border border-line p-4">
              <Fact label="GSTIN"><span className="font-mono text-[13px]">{p.gstin ?? "—"}</span></Fact>
              <Fact label="PAN"><span className="font-mono text-[13px]">{p.pan_masked ?? "Not on file"}</span></Fact>
              <Fact label="State">{p.state_code ? stateName(p.state_code) : p.registration === "overseas" ? "Outside India" : "—"}</Fact>
              <Fact label="Payment terms">{p.payment_terms_days} days</Fact>
              <Fact label="Email">{p.email ?? "—"}</Fact>
              <Fact label="Phone">{p.phone ?? "—"}</Fact>
              {kind === "vendor" && <Fact label="Usual TDS">{p.default_tds_key?.replace(/_/g, " ") ?? "None"}</Fact>}
              {kind === "vendor" && <Fact label="TDS payee type">{p.tds_payee_type === "individual_huf" ? "Individual / HUF" : "Company / other"}</Fact>}
            </dl>

            {kind === "vendor" && <BankSection vendor={p} onRequest={() => setBankOpen(true)} />}

            <section>
              <div className="eyebrow mb-2">{kind === "vendor" ? "Recent bills" : "Recent invoices"}</div>
              <DataState loading={docs.isPending} error={docs.error} empty={(docs.data?.items.length ?? 0) === 0} emptyState={<p className="text-[13px] text-ink-3">None yet.</p>}>
                <ul className="divide-y divide-line/70 rounded-[12px] border border-line">
                  {(docs.data?.items ?? []).map((d) => {
                    const doc = d as Bill & Invoice;
                    return (
                      <li key={doc.id} className="flex items-center justify-between gap-3 px-3 py-2 text-sm">
                        <span className="min-w-0 truncate text-ink">{doc.invoice_number ?? doc.number ?? "Draft"} <span className="text-xs text-ink-3">· {fmtDate(doc.bill_date ?? doc.invoice_date)}</span></span>
                        <span className="flex items-center gap-2"><Money value={doc.total_minor} /><StatusBadge status={doc.status} /></span>
                      </li>
                    );
                  })}
                </ul>
              </DataState>
            </section>
          </div>
        )}
      </DataState>
      {editing && p && <PartyForm kind={kind} party={p} onClose={() => setEditing(false)} />}
      {bankOpen && p && <BankChangeDialog vendor={p} onClose={() => setBankOpen(false)} />}
    </Sheet>
  );
}

function BankSection({ vendor, onRequest }: { vendor: Party; onRequest: () => void }) {
  const { can } = useSession();
  const sync = useCommerceSync();
  const bankPerm = can("commerce.vendors.bank");
  const [releasing, setReleasing] = useState<string | null>(null);
  const [reason, setReason] = useState("");
  const change = vendor.open_bank_change;
  const confirm = useMutation({
    mutationFn: (changeId: string) => api.post<BankChange>(`/commerce/vendor-bank-changes/${changeId}/confirm`),
    onSuccess: (c) => { sync(); toast.success(c.status === "applied" ? "New bank details are live" : BANK_STATUS[c.status] ?? "Confirmed"); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const cancel = useMutation({
    mutationFn: (changeId: string) => api.post(`/commerce/vendor-bank-changes/${changeId}/cancel`, { reason: "Cancelled from the vendor screen" }),
    onSuccess: () => { sync(); toast.success("Request cancelled"); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const release = useMutation({
    mutationFn: (holdId: string) => api.post(`/commerce/vendors/${vendor.id}/holds/${holdId}/release`, { reason: reason.trim() }),
    onSuccess: () => { sync(); toast.success("Hold released"); setReleasing(null); setReason(""); },
  });

  return (
    <section className="space-y-3">
      <div className="flex items-center justify-between">
        <div className="eyebrow">Bank details</div>
        {bankPerm && !change && <Button size="sm" icon={lockIcon} onClick={onRequest}>{vendor.bank ? "Change bank details" : "Add bank details"}</Button>}
      </div>
      <div className="rounded-[12px] border border-line p-4">
        {vendor.bank ? (
          <div className="flex items-center gap-3 text-sm">
            <Landmark className="h-4 w-4 text-ink-3" aria-hidden="true" />
            <span className="font-mono">{vendor.bank.account_masked ?? vendor.bank.upi_masked}</span>
            {vendor.bank.ifsc_masked && <span className="font-mono text-ink-3">{vendor.bank.ifsc_masked}</span>}
            {vendor.bank.holder_name && <span className="text-ink-2">· {vendor.bank.holder_name}</span>}
          </div>
        ) : <p className="text-[13px] text-ink-3">No bank details yet. Payments cannot be released until they are added and confirmed.</p>}
      </div>
      {change && (
        <Callout tone="warn" title={BANK_STATUS[change.status] ?? change.status}>
          <p>New: <span className="font-mono">{change.new_account_masked ?? change.new_upi_masked}</span>{change.new_ifsc_masked && <span className="font-mono"> · {change.new_ifsc_masked}</span>}{change.new_holder_name && ` · ${change.new_holder_name}`}. Requested {fmtDateTime(change.created_at)}{change.effective_at ? `; takes effect ${fmtDateTime(change.effective_at)}` : ""}.</p>
          {change.shared_with_party_ids.length > 0 && <p className="mt-1 font-medium text-neg">The same account is on file for {change.shared_with_party_ids.length} other vendor(s) — a common sign of fraud.</p>}
          {change.status === "awaiting_confirmation" && <p className="mt-1">Call the vendor on a number you already had — not one from the request — and confirm the new details before you continue.</p>}
          {bankPerm && (
            <div className="mt-2 flex flex-wrap gap-2">
              {change.status === "awaiting_confirmation" && <Button size="sm" variant="primary" icon={lockIcon} loading={confirm.isPending} onClick={() => confirm.mutate(change.id)}>I confirmed with the vendor</Button>}
              {(change.status === "awaiting_confirmation" || change.status === "cooling_off") && <Button size="sm" variant="ghost" loading={cancel.isPending} onClick={() => cancel.mutate(change.id)}>Cancel request</Button>}
            </div>
          )}
        </Callout>
      )}
      {(vendor.holds ?? []).length > 0 && (
        <div className="space-y-2">
          {(vendor.holds ?? []).map((h) => (
            <div key={h.id} className="flex items-start justify-between gap-3 rounded-[10px] border border-neg/20 bg-neg-soft px-3 py-2 text-[13px] text-neg">
              <span className="flex gap-2"><ShieldOff className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden="true" />{h.reason}</span>
              {bankPerm && can("approvals.decide") && !h.bank_change_id && <Button size="sm" variant="ghost" onClick={() => { release.reset(); setReleasing(h.id); }}>Release</Button>}
            </div>
          ))}
        </div>
      )}
      <ConfirmDialog open={releasing !== null} onOpenChange={(o) => { if (!o) setReleasing(null); }} tone="primary" title="Release this payment hold?"
        description="Payments to this vendor resume. Say what you checked; it is kept in the audit trail."
        confirmLabel="Release hold" busy={release.isPending} error={errorText(release.error)} onConfirm={() => { if (reason.trim().length >= 10 && releasing) release.mutate(releasing); }}>
        <Field label="What did you check?" hint="At least 10 characters.">{(p) => <Textarea {...p} rows={2} value={reason} onChange={(e) => setReason(e.target.value)} />}</Field>
        <LockHint />
      </ConfirmDialog>
    </section>
  );
}

function BankChangeDialog({ vendor, onClose }: { vendor: Party; onClose: () => void }) {
  const sync = useCommerceSync();
  const [mode, setMode] = useState<"account" | "upi">("account");
  const [account, setAccount] = useState("");
  const [ifsc, setIfsc] = useState("");
  const [upi, setUpi] = useState("");
  const [holder, setHolder] = useState(vendor.legal_name ?? vendor.name);
  const [reason, setReason] = useState("");
  const go = useMutation({
    mutationFn: () => api.post<BankChange>(`/commerce/vendors/${vendor.id}/bank-changes`, mode === "account"
      ? { account_number: account, ifsc, holder_name: holder.trim() || null, reason: reason.trim() || null }
      : { upi_id: upi.trim(), holder_name: holder.trim() || null, reason: reason.trim() || null }),
    onSuccess: () => { sync(); toast.success("Request recorded", { description: "Payments to this vendor are paused until it is confirmed." }); onClose(); },
  });
  const errors = formErrors(go.error, ["account_number", "ifsc", "upi_id", "holder_name", "reason"]);
  const valid = mode === "account" ? /^\d{6,40}$/.test(account) && /^[A-Z]{4}0[A-Z0-9]{6}$/.test(ifsc) : /^[\w.-]{2,}@[\w.-]{2,}$/.test(upi.trim());

  return (
    <Dialog open onOpenChange={(o) => { if (!o && !go.isPending) onClose(); }} title={`Bank details for ${vendor.name}`}
      description="Changed bank details are the most common invoice fraud. Payments to this vendor pause until someone confirms the change by calling the vendor on a number you already trust."
      footer={<><Button variant="ghost" onClick={onClose} disabled={go.isPending}>Cancel</Button><Button variant="primary" icon={lockIcon} disabled={!valid} loading={go.isPending} onClick={() => go.mutate()}>Record request</Button></>}>
      <div className="space-y-4">
        <div className="flex gap-2">
          <Button size="sm" variant={mode === "account" ? "primary" : "secondary"} onClick={() => setMode("account")}>Bank account</Button>
          <Button size="sm" variant={mode === "upi" ? "primary" : "secondary"} onClick={() => setMode("upi")}>UPI</Button>
        </div>
        {mode === "account" ? (
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="Account number" error={errors.fields.account_number}>{(p) => <Input {...p} inputMode="numeric" autoComplete="off" className="font-mono" value={account} onChange={(e) => setAccount(e.target.value.replace(/\D/g, ""))} />}</Field>
            <Field label="IFSC" error={errors.fields.ifsc}>{(p) => <Input {...p} maxLength={11} className="font-mono" value={ifsc} onChange={(e) => setIfsc(e.target.value.replace(/\s/g, "").toUpperCase())} />}</Field>
          </div>
        ) : (
          <Field label="UPI ID" error={errors.fields.upi_id}>{(p) => <Input {...p} autoComplete="off" value={upi} onChange={(e) => setUpi(e.target.value)} placeholder="vendor@bank" />}</Field>
        )}
        <Field label="Account holder" optional error={errors.fields.holder_name}>{(p) => <Input {...p} value={holder} onChange={(e) => setHolder(e.target.value)} />}</Field>
        <Field label="Why the change?" optional error={errors.fields.reason} hint="For example: email from accounts@vendor on 3 Dec.">{(p) => <Textarea {...p} rows={2} value={reason} onChange={(e) => setReason(e.target.value)} />}</Field>
        <FormError message={errors.general} />
        <LockHint />
      </div>
    </Dialog>
  );
}
