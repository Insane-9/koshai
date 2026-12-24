"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, BookCheck, CheckCircle2, ShieldAlert } from "lucide-react";
import { useCallback, useState, type FormEvent, type ReactNode, type SelectHTMLAttributes } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Badge, Card, CardHeader, EmptyState } from "@/components/ui/card";
import { Checkbox, Field, Input, Select, Textarea } from "@/components/ui/input";
import { Dialog } from "@/components/ui/overlay";
import { DataState, Money, Table, Td, Th, THead, Tr } from "@/components/ui/table";
import { Tooltip } from "@/components/ui/tooltip";
import { useAccounts, type Account } from "@/lib/accounts";
import { api, errorMessage, type Page as Paged } from "@/lib/api";
import { fmtDate, todayIST } from "@/lib/format";
import { STATES } from "@/lib/india";
import { useSession } from "@/lib/session";
import { formErrors } from "@/components/org/types";
import { FormError } from "@/components/org/shared";
import { BUCKET_LABEL, BUCKETS, commerceKeys, ratePct, type Aging, type Party, type RuleCitation } from "./types";

export { FormError, formErrors };

/** Refetch everything commerce shows, plus the books and approvals a commerce action can move. */
export function useCommerceSync() {
  const qc = useQueryClient();
  return useCallback(() => {
    void qc.invalidateQueries({ queryKey: commerceKeys.all });
    void qc.invalidateQueries({ queryKey: ["reports"] });
    void qc.invalidateQueries({ queryKey: ["journals"] });
    void qc.invalidateQueries({ queryKey: ["approvals"] });
  }, [qc]);
}

/* ------------------------------ statutory badges ----------------------------- */

/** A rule the figure came from, with the standing reminder that nothing is verified yet. */
export function RuleBadge({ rule, label }: { rule: RuleCitation | null | undefined; label?: ReactNode }) {
  if (!rule) return null;
  const unverified = rule.verification_status !== "verified";
  return (
    <Tooltip content={
      <span className="block max-w-xs text-left">
        <span className="block font-medium">{rule.title}</span>
        {rule.source_ref && <span className="mt-1 block opacity-80">{rule.source_ref}</span>}
        <span className="mt-1 block opacity-80">In force from {fmtDate(rule.effective_from)}{rule.effective_to ? ` to ${fmtDate(rule.effective_to)}` : ""}</span>
        {unverified && <span className="mt-1 block">Unverified — confirm with your CA.</span>}
      </span>
    }>
      <span tabIndex={0} className="inline-flex">
        <Badge tone={unverified ? "warn" : "info"}>
          <BookCheck className="h-3 w-3" aria-hidden="true" />{label ?? rule.title.split("—")[0]?.trim()}{unverified ? " · unverified" : ""}
        </Badge>
      </span>
    </Tooltip>
  );
}

/** The API can cite the same rule once per line; show each rule once. */
export const uniqueRules = (rules: RuleCitation[] | null | undefined) =>
  (rules ?? []).filter((r, i, all) => all.findIndex((x) => x.rule_id === r.rule_id) === i);

export function UnverifiedNote({ className }: { className?: string }) {
  return <p className={className ?? "text-xs text-ink-3"}>Tax figures come from rules marked <span className="font-medium text-warn">unverified</span> — confirm with your CA before filing.</p>;
}

/* --------------------------------- pickers --------------------------------- */

interface AccountSelectProps extends Omit<SelectHTMLAttributes<HTMLSelectElement>, "value" | "onChange"> {
  value: string;
  onChange: (id: string) => void;
  filter: (a: Account) => boolean;
  placeholder?: string;
}

export function AccountSelect({ value, onChange, filter, placeholder = "Choose an account", ...rest }: AccountSelectProps) {
  const { data } = useAccounts();
  const list = (data?.items ?? []).filter((a) => a.is_postable && a.is_active && filter(a));
  return (
    <Select value={value} onChange={(e) => onChange(e.target.value)} {...rest}>
      <option value="">{placeholder}</option>
      {list.map((a) => <option key={a.id} value={a.id}>{a.code} · {a.name}</option>)}
    </Select>
  );
}

export const isSpendAccount = (a: Account) => a.type === "expense" || (a.type === "asset" && !a.is_cash);
export const isIncomeAccount = (a: Account) => a.type === "income";
export const isCashAccount = (a: Account) => a.is_cash;

interface RuleRow { id: string; code: string; key: string; title: string; params: Record<string, unknown>; verification_status: string }

/** GST slabs and TDS sections, from the statutory rules when the caller may read them. */
export function useTaxRules() {
  const { can } = useSession();
  const enabled = can("payroll.read");
  const today = todayIST();
  const gst = useQuery({
    queryKey: ["statutory", "gst.rate_slabs", today],
    queryFn: () => api.get<Paged<RuleRow>>("/statutory/rules", { code: "gst.rate_slabs", on: today, limit: 5 }),
    enabled, staleTime: 10 * 60_000, retry: false,
  });
  const tds = useQuery({
    queryKey: ["statutory", "tds.section", today],
    queryFn: () => api.get<Paged<RuleRow>>("/statutory/rules", { code: "tds.section", on: today, limit: 200 }),
    enabled, staleTime: 10 * 60_000, retry: false,
  });
  const slabs = (gst.data?.items[0]?.params?.rates_bps as number[] | undefined) ?? null;
  const sections = (tds.data?.items ?? []).map((r) => ({ key: r.key, title: r.title }))
    .filter((s, i, all) => all.findIndex((x) => x.key === s.key) === i);
  return { slabs, sections, unverified: gst.data?.items[0]?.verification_status !== "verified" };
}

/** GST rate: the slab list when known, otherwise a typed percentage (the server checks the slab). */
export function GstRateInput({ value, onChange, slabs, id, ...aria }: { value: number; onChange: (bps: number) => void; slabs: number[] | null; id?: string; "aria-invalid"?: boolean; "aria-describedby"?: string; "aria-label"?: string }) {
  const [text, setText] = useState(String(value / 100));
  if (slabs) {
    return (
      <Select id={id} {...aria} value={String(value)} onChange={(e) => onChange(Number(e.target.value))}>
        {!slabs.includes(value) && <option value={value}>{ratePct(value)}</option>}
        {slabs.map((s) => <option key={s} value={s}>{ratePct(s)}</option>)}
      </Select>
    );
  }
  return (
    <div className="relative">
      <Input id={id} {...aria} inputMode="decimal" value={text} className="pr-7 text-right"
        onChange={(e) => { setText(e.target.value); const n = Number(e.target.value); if (Number.isFinite(n) && n >= 0) onChange(Math.round(n * 100)); }} />
      <span className="pointer-events-none absolute right-2.5 top-1/2 -translate-y-1/2 text-[13px] text-ink-3">%</span>
    </div>
  );
}

/* ---------------------------------- parties --------------------------------- */

const GSTIN = /^[0-9]{2}[A-Z0-9]{10}[0-9A-Z]Z[0-9A-Z]$/;
const PAN = /^[A-Z]{5}[0-9]{4}[A-Z]$/;

export function PartyForm({ kind, party, onClose, onSaved }: { kind: "vendor" | "customer"; party: Party | null; onClose: () => void; onSaved?: (p: Party) => void }) {
  const sync = useCommerceSync();
  const { sections } = useTaxRules();
  const noun = kind === "vendor" ? "vendor" : "customer";
  const [v, setV] = useState({
    name: party?.name ?? "", legal_name: party?.legal_name ?? "", gstin: party?.gstin ?? "", pan: "",
    state_code: party?.state_code ?? "", email: party?.email ?? "", phone: party?.phone ?? "",
    payment_terms_days: String(party?.payment_terms_days ?? 30), default_tds_key: party?.default_tds_key ?? "",
    tds_payee_type: party?.tds_payee_type ?? "other", notes: party?.notes ?? "",
  });
  const [msme, setMsme] = useState(party?.is_msme ?? false);
  const [overseas, setOverseas] = useState(party?.registration === "overseas");
  const set = (k: keyof typeof v, value: string) => setV((prev) => ({ ...prev, [k]: value }));

  const body = (): Record<string, unknown> => {
    const out: Record<string, unknown> = {
      name: v.name.trim(), legal_name: v.legal_name.trim() || null, phone: v.phone.trim() || null,
      email: v.email.trim() || null, payment_terms_days: Number(v.payment_terms_days) || 0, notes: v.notes.trim() || null,
      is_msme: msme,
    };
    if (overseas) { out.registration = "overseas"; out.country = "US"; }
    else if (v.gstin) out.gstin = v.gstin;
    else { out.state_code = v.state_code || null; if (!party) out.registration = "unregistered"; }
    if (v.pan) out.pan = v.pan;
    if (kind === "vendor") { out.default_tds_key = v.default_tds_key || null; out.tds_payee_type = v.tds_payee_type; }
    if (party) {
      // A PATCH ignores nulls; removing a value is spelled out in `clear`.
      const clearable: Record<string, unknown> = { email: party.email, gstin: overseas ? null : party.gstin, notes: party.notes, phone: party.phone, legal_name: party.legal_name };
      if (kind === "vendor") clearable.default_tds_key = party.default_tds_key;
      const clear = Object.entries(clearable).filter(([k, was]) => was && !out[k]).map(([k]) => k);
      for (const [k, value] of Object.entries(out)) if (value === null) delete out[k];
      if (clear.length) out.clear = clear;
    }
    return out;
  };
  const save = useMutation({
    mutationFn: () => (party ? api.patch<Party>(`/commerce/${noun}s/${party.id}`, body()) : api.post<Party>(`/commerce/${noun}s`, body())),
    onSuccess: (saved) => { sync(); toast.success(party ? `${saved.name} updated` : `${saved.name} added`); onSaved?.(saved); onClose(); },
  });
  const errors = formErrors(save.error, Object.keys(v));
  const valid = v.name.trim() && (!v.gstin || GSTIN.test(v.gstin)) && (!v.pan || PAN.test(v.pan)) && (overseas || v.gstin || v.state_code);
  const submit = (e: FormEvent) => { e.preventDefault(); if (valid) save.mutate(); };
  const tidy = (s: string) => s.replace(/\s+/g, "").toUpperCase();

  return (
    <Dialog open onOpenChange={(o) => { if (!o && !save.isPending) onClose(); }} size="lg" title={party ? `Edit ${party.name}` : `New ${noun}`}
      description={kind === "vendor" ? "The GSTIN decides CGST+SGST or IGST on their bills. Bank details are added separately, with a confirmation step." : "The GSTIN and state decide the place of supply on invoices."}
      footer={<><Button variant="ghost" onClick={onClose} disabled={save.isPending}>Cancel</Button><Button variant="primary" type="submit" form="party-form" disabled={!valid} loading={save.isPending}>{party ? "Save" : `Add ${noun}`}</Button></>}>
      <form id="party-form" onSubmit={submit} className="space-y-4">
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Name" error={errors.fields.name}>{(p) => <Input {...p} value={v.name} onChange={(e) => set("name", e.target.value)} autoFocus />}</Field>
          <Field label="Legal name" optional error={errors.fields.legal_name}>{(p) => <Input {...p} value={v.legal_name} onChange={(e) => set("legal_name", e.target.value)} />}</Field>
        </div>
        <label className="flex items-center gap-2.5 text-sm text-ink"><Checkbox checked={overseas} onChange={(e) => setOverseas(e.target.checked)} /> Based outside India</label>
        {!overseas && (
          <div className="grid gap-4 sm:grid-cols-3">
            <Field label="GSTIN" optional error={errors.fields.gstin ?? (v.gstin && !GSTIN.test(v.gstin) ? "15 characters, e.g. 29AABCU9603R1ZM" : null)} hint="Sets the state too.">
              {(p) => <Input {...p} value={v.gstin} maxLength={15} className="font-mono" onChange={(e) => set("gstin", tidy(e.target.value))} />}
            </Field>
            <Field label="State" optional={Boolean(v.gstin)} error={errors.fields.state_code}>
              {(p) => <Select {...p} value={v.state_code} disabled={Boolean(v.gstin)} onChange={(e) => set("state_code", e.target.value)}><option value="">{v.gstin ? "From the GSTIN" : "Choose"}</option>{STATES.map((s) => <option key={s.code} value={s.code}>{s.name}</option>)}</Select>}
            </Field>
            <Field label="PAN" optional error={errors.fields.pan ?? (v.pan && !PAN.test(v.pan) ? "10 characters" : null)} hint={party?.pan_masked ? `On file: ${party.pan_masked}` : kind === "vendor" ? "Without it, TDS may apply at a higher rate." : undefined}>
              {(p) => <Input {...p} value={v.pan} maxLength={10} className="font-mono" autoComplete="off" onChange={(e) => set("pan", tidy(e.target.value))} />}
            </Field>
          </div>
        )}
        <div className="grid gap-4 sm:grid-cols-3">
          <Field label="Email" optional error={errors.fields.email}>{(p) => <Input {...p} type="email" value={v.email} onChange={(e) => set("email", e.target.value)} />}</Field>
          <Field label="Phone" optional error={errors.fields.phone}>{(p) => <Input {...p} value={v.phone} onChange={(e) => set("phone", e.target.value)} />}</Field>
          <Field label="Payment terms (days)" error={errors.fields.payment_terms_days}>{(p) => <Input {...p} inputMode="numeric" value={v.payment_terms_days} onChange={(e) => set("payment_terms_days", e.target.value.replace(/\D/g, ""))} />}</Field>
        </div>
        {kind === "vendor" && (
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="Usual TDS section" optional error={errors.fields.default_tds_key} hint="Bills from this vendor start with it. Rules are unverified — confirm with your CA.">
              {(p) => sections.length ? (
                <Select {...p} value={v.default_tds_key} onChange={(e) => set("default_tds_key", e.target.value)}><option value="">No TDS</option>{sections.map((s) => <option key={s.key} value={s.key}>{s.title}</option>)}</Select>
              ) : <Input {...p} value={v.default_tds_key} placeholder="e.g. professional_fees" onChange={(e) => set("default_tds_key", e.target.value.trim().toLowerCase())} />}
            </Field>
            <Field label="Payee type for TDS" error={errors.fields.tds_payee_type}>
              {(p) => <Select {...p} value={v.tds_payee_type} onChange={(e) => set("tds_payee_type", e.target.value)}><option value="other">Company, firm or other</option><option value="individual_huf">Individual or HUF</option></Select>}
            </Field>
          </div>
        )}
        {kind === "vendor" && <label className="flex items-center gap-2.5 text-sm text-ink"><Checkbox checked={msme} onChange={(e) => setMsme(e.target.checked)} /> Registered MSME (payment-time limits apply)</label>}
        <Field label="Notes" optional error={errors.fields.notes}>{(p) => <Textarea {...p} rows={2} value={v.notes} onChange={(e) => set("notes", e.target.value)} />}</Field>
        <FormError message={errors.general} />
      </form>
    </Dialog>
  );
}

/* ----------------------------------- aging ---------------------------------- */

export function AgingView({ side }: { side: "ar" | "ap" }) {
  const [asOf, setAsOf] = useState("");
  const aging = useQuery({
    queryKey: commerceKeys.aging(side, asOf || null),
    queryFn: () => api.get<Aging>(`/commerce/aging/${side}`, { as_of: asOf || undefined }),
  });
  const a = aging.data;
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <Field label="As of" className="w-44">{(p) => <Input {...p} type="date" value={asOf} onChange={(e) => setAsOf(e.target.value)} />}</Field>
        {a && <TieOut tie={a.ties_to_ledger} />}
      </div>
      <DataState loading={aging.isPending} error={aging.error} onRetry={() => void aging.refetch()} empty={false} emptyState={null}>
        {a && (
          <>
            <div className="grid grid-cols-2 gap-3 sm:grid-cols-6">
              <Card className="p-4"><div className="eyebrow">Total</div><div className="num mt-1 text-lg text-ink"><Money value={a.total_minor} /></div></Card>
              {BUCKETS.map((b) => (
                <Card key={b} className="p-4"><div className="eyebrow">{BUCKET_LABEL[b]}</div><div className={`num mt-1 text-lg ${b === "90_plus" && a.buckets[b] > 0 ? "text-neg" : "text-ink"}`}><Money value={a.buckets[b]} /></div></Card>
              ))}
            </div>
            {a.unapplied_advances_minor > 0 && <p className="text-[13px] text-ink-3">Unapplied {side === "ar" ? "customer receipts" : "vendor advances"}: <Money value={a.unapplied_advances_minor} /> — not deducted above.</p>}
            <Card>
              <CardHeader title={side === "ar" ? "By customer" : "By vendor"} />
              {a.by_party.length === 0 ? (
                <EmptyState icon={<CheckCircle2 className="h-6 w-6" />} title="Nothing outstanding" />
              ) : (
                <Table>
                  <THead><tr><Th>{side === "ar" ? "Customer" : "Vendor"}</Th>{BUCKETS.map((b) => <Th key={b} num>{BUCKET_LABEL[b]}</Th>)}<Th num>Total</Th></tr></THead>
                  <tbody>
                    {a.by_party.map((row) => (
                      <Tr key={row.party_id}>
                        <Td className="font-medium text-ink">{row.party_name}</Td>
                        {BUCKETS.map((b) => <Td key={b} num muted={row[b] === 0}><Money value={row[b]} /></Td>)}
                        <Td num className="font-medium"><Money value={row.total_minor} /></Td>
                      </Tr>
                    ))}
                  </tbody>
                </Table>
              )}
            </Card>
          </>
        )}
      </DataState>
    </div>
  );
}

export function TieOut({ tie }: { tie: Aging["ties_to_ledger"] }) {
  return tie.ok ? (
    <Tooltip content={`Sub-ledger ${fmtMinor(tie.subledger_minor)} equals the ${tie.control_account.replace(/_/g, " ")} control account.`}>
      <span tabIndex={0}><Badge tone="pos"><CheckCircle2 className="h-3 w-3" aria-hidden="true" /> Ties to the ledger</Badge></span>
    </Tooltip>
  ) : (
    <Tooltip content={`Sub-ledger ${fmtMinor(tie.subledger_minor)} vs ledger ${fmtMinor(tie.ledger_minor)}. Look for journals posted straight to the control account.`}>
      <span tabIndex={0}><Badge tone="neg"><AlertTriangle className="h-3 w-3" aria-hidden="true" /> Off by {fmtMinor(tie.difference_minor)}</Badge></span>
    </Tooltip>
  );
}

const fmtMinor = (minor: number) => `₹${(minor / 100).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;

export function FrozenBadge({ party }: { party: Pick<Party, "frozen"> }) {
  return party.frozen ? <Badge tone="neg"><ShieldAlert className="h-3 w-3" aria-hidden="true" /> Payments frozen</Badge> : null;
}

export function useParties(kind: "vendor" | "customer", q = "") {
  return useQuery({
    queryKey: commerceKeys.parties(kind, { q }),
    queryFn: () => api.get<Paged<Party>>(`/commerce/${kind}s`, { q: q || undefined, limit: 200 }),
    placeholderData: (prev) => prev,
  });
}

export const errorText = (e: unknown) => (e ? errorMessage(e) : null);
