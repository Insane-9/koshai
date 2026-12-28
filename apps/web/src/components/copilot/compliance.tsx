"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, Settings2 } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Badge, Callout } from "@/components/ui/card";
import { Field, Input, MoneyInput, Select, Textarea } from "@/components/ui/input";
import { Dialog } from "@/components/ui/overlay";
import { DescriptionList } from "@/components/ui/page";
import { api, errorMessage } from "@/lib/api";
import { fmtDate, inr, titleCase, todayIST } from "@/lib/format";
import { stateName } from "@/lib/india";
import type { CalendarItem, ComplianceFacts, ComplianceProfile } from "./types";

const ENTITY_LABEL: Record<string, string> = { pvt_ltd: "Private limited company", llp: "LLP", opc: "One person company", public_ltd: "Public limited company", proprietorship: "Proprietorship", partnership: "Partnership firm" };

type Tri = "" | "yes" | "no";
const toTri = (v: boolean | null | undefined): Tri => (v === true ? "yes" : v === false ? "no" : "");
const fromTri = (v: Tri): boolean | null => (v === "yes" ? true : v === "no" ? false : null);

const FLAGS: { key: "gst_registered" | "tds_deductor" | "pf_registered" | "esi_registered" | "pt_registered"; label: string; hint: string }[] = [
  { key: "gst_registered", label: "Registered for GST", hint: "Holds a GSTIN for this workspace's main entity." },
  { key: "tds_deductor", label: "Deducts TDS", hint: "Has a TAN and deducts tax at source on payments." },
  { key: "pf_registered", label: "Registered with EPFO", hint: "Provident fund code allotted." },
  { key: "esi_registered", label: "Registered with ESIC", hint: "ESI code allotted." },
  { key: "pt_registered", label: "Registered for professional tax", hint: "State PT registration (where the state levies it)." },
];

export const PROFILE_KEY = ["copilot", "compliance-profile"] as const;

export function useComplianceProfile() {
  return useQuery({
    queryKey: PROFILE_KEY,
    queryFn: () => api.get<{ profile: ComplianceProfile | null; facts: ComplianceFacts }>("/copilot/compliance-profile"),
  });
}

function sourceLabel(facts: ComplianceFacts, key: string, fallback?: string) {
  const s = facts.sources[key];
  if (s === "profile") return "set in your profile";
  return s ?? fallback ?? "not known";
}

/** What the calendar currently believes about the business, and where each fact came from. */
export function FactsSummary({ facts }: { facts: ComplianceFacts }) {
  const yn = (v: boolean | null) => (v === null ? <span className="text-warn">Not known</span> : v ? "Yes" : "No");
  return (
    <DescriptionList
      items={[
        { label: "Entity", value: `${ENTITY_LABEL[facts.entity_type ?? ""] ?? (titleCase(facts.entity_type) || "Unknown type")}${facts.state ? ` · ${stateName(facts.state)}` : ""}` },
        { label: "Turnover", value: <span>{inr(facts.annual_turnover_minor)} <span className="text-xs text-ink-3">({sourceLabel(facts, "annual_turnover_minor", facts.turnover_source)})</span></span> },
        { label: "Headcount", value: <span>{facts.headcount} <span className="text-xs text-ink-3">({sourceLabel(facts, "headcount", facts.headcount_source)})</span></span> },
        { label: "GST", value: <span>{yn(facts.gst_registered)}{facts.gst_filing ? ` · ${facts.gst_filing.toUpperCase()}` : ""}</span> },
        { label: "TDS deductor", value: yn(facts.tds_deductor) },
        { label: "EPF / ESI / PT", value: <span>{yn(facts.pf_registered)} / {yn(facts.esi_registered)} / {yn(facts.pt_registered)}</span> },
      ]}
    />
  );
}

export function ProfileDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) {
  const profile = useComplianceProfile();
  return (
    <Dialog open={open} onOpenChange={onOpenChange} title="Compliance profile" description="Tell KoshAI what it cannot read from your books. Leave a field on “Work it out” to let the ledger and payroll decide." size="lg">
      {profile.data ? <ProfileForm key={profile.data.profile?.updated_at ?? "new"} initial={profile.data.profile} facts={profile.data.facts} onDone={() => onOpenChange(false)} /> : <p className="py-6 text-sm text-ink-3">Loading…</p>}
    </Dialog>
  );
}

function ProfileForm({ initial, facts, onDone }: { initial: ComplianceProfile | null; facts: ComplianceFacts; onDone: () => void }) {
  const qc = useQueryClient();
  const [flags, setFlags] = useState<Record<string, Tri>>(() => Object.fromEntries(FLAGS.map((f) => [f.key, toTri(initial?.[f.key])])));
  const [gstFiling, setGstFiling] = useState<string>(initial?.gst_filing ?? "");
  const [turnover, setTurnover] = useState<number | null>(initial?.annual_turnover_minor ?? null);
  const [headcount, setHeadcount] = useState<string>(initial?.headcount?.toString() ?? "");

  const save = useMutation({
    mutationFn: () =>
      api.put<ComplianceProfile>("/copilot/compliance-profile", {
        ...Object.fromEntries(FLAGS.map((f) => [f.key, fromTri(flags[f.key] ?? "")])),
        gst_filing: gstFiling || null,
        annual_turnover_minor: turnover,
        headcount: headcount.trim() === "" ? null : Number(headcount),
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["copilot"] });
      void qc.invalidateQueries({ queryKey: ["compliance"] });
      toast.success("Compliance profile saved");
      onDone();
    },
    onError: (e) => toast.error(errorMessage(e)),
  });

  const badHeadcount = headcount.trim() !== "" && !/^\d+$/.test(headcount.trim());

  return (
    <form
      className="space-y-4"
      onSubmit={(e) => {
        e.preventDefault();
        if (!badHeadcount) save.mutate();
      }}
    >
      <div className="grid gap-3 sm:grid-cols-2">
        {FLAGS.map((f) => (
          <Field key={f.key} label={f.label} hint={f.hint}>
            {(p) => (
<Select {...p} value={flags[f.key] ?? ""} onChange={(e) => setFlags((prev) => ({ ...prev, [f.key]: e.target.value as Tri }))}>
              <option value="">Work it out{facts[f.key] !== null ? ` (now: ${facts[f.key] ? "yes" : "no"})` : ""}</option>
              <option value="yes">Yes</option>
              <option value="no">No</option>
            </Select>
)}
          </Field>
        ))}
        <Field label="GST filing frequency" hint="QRMP is the quarterly scheme for smaller taxpayers.">
          {(p) => (
<Select {...p} value={gstFiling} onChange={(e) => setGstFiling(e.target.value)}>
            <option value="">Not set</option>
            <option value="monthly">Monthly</option>
            <option value="qrmp">Quarterly (QRMP)</option>
            <option value="composition">Composition</option>
          </Select>
)}
        </Field>
        <Field label="Annual turnover" optional hint={`Empty uses ${facts.turnover_source}.`}>
          {(p) => <MoneyInput {...p} value={turnover} onValueChange={setTurnover} placeholder="From the ledger" />}
        </Field>
        <Field label="Headcount" optional hint={`Empty uses ${facts.headcount_source}.`} error={badHeadcount ? "Whole number only" : undefined}>
          {(p) => <Input {...p} inputMode="numeric" value={headcount} onChange={(e) => setHeadcount(e.target.value)} placeholder="From payroll" />}
        </Field>
      </div>
      <div className="flex justify-end gap-2 border-t border-line pt-4">
        <Button type="button" onClick={onDone}>Cancel</Button>
        <Button type="submit" variant="primary" loading={save.isPending} disabled={badHeadcount}>Save profile</Button>
      </div>
    </form>
  );
}

export function ProfileButton() {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button icon={<Settings2 className="h-4 w-4" />} onClick={() => setOpen(true)}>Compliance profile</Button>
      <ProfileDialog open={open} onOpenChange={setOpen} />
    </>
  );
}

export function CompleteDialog({ item, onOpenChange }: { item: CalendarItem | null; onOpenChange: (open: boolean) => void }) {
  return (
    <Dialog open={item !== null} onOpenChange={onOpenChange} title="Mark as filed" description={item ? `${item.title} · ${item.period} · due ${fmtDate(item.due_date)}` : undefined}>
      {item && <CompleteForm key={item.key} item={item} onDone={() => onOpenChange(false)} />}
    </Dialog>
  );
}

function CompleteForm({ item, onDone }: { item: CalendarItem; onDone: () => void }) {
  const qc = useQueryClient();
  const [completedOn, setCompletedOn] = useState(todayIST());
  const [evidence, setEvidence] = useState("");
  const [reference, setReference] = useState("");
  const tooShort = evidence.trim().length < 3;
  const future = completedOn > todayIST(1);

  const done = useMutation({
    mutationFn: () =>
      api.post("/copilot/calendar/completions", {
        occurrence_key: item.key,
        due_date: item.due_date,
        completed_on: completedOn,
        evidence_note: evidence.trim(),
        reference: reference.trim() || null,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["compliance"] });
      toast.success(`${item.form ?? item.title} marked as filed`);
      onDone();
    },
    onError: (e) => toast.error(errorMessage(e)),
  });

  return (
    <form
      className="space-y-4"
      onSubmit={(e) => {
        e.preventDefault();
        if (!tooShort && !future) done.mutate();
      }}
    >
      {completedOn > item.due_date && (
        <Callout tone="warn" title="Filed after the due date">Late fees or interest may apply. Note the amount paid in the evidence so your CA can see it.</Callout>
      )}
      <Field label="Filed on" error={future ? "Can’t be in the future" : undefined}>
        {(p) => <Input {...p} type="date" value={completedOn} max={todayIST()} onChange={(e) => setCompletedOn(e.target.value)} />}
      </Field>
      <Field label="Evidence" hint="What proves it was filed: who filed it, the portal acknowledgement, challan details.">
        {(p) => <Textarea {...p} rows={3} value={evidence} onChange={(e) => setEvidence(e.target.value)} placeholder="Filed by our CA on the GST portal; ARN emailed on…" />}
      </Field>
      <Field label="Reference" optional hint="Acknowledgement / ARN / challan number.">
        {(p) => <Input {...p} value={reference} maxLength={120} onChange={(e) => setReference(e.target.value)} />}
      </Field>
      <div className="flex justify-end gap-2 border-t border-line pt-4">
        <Button type="button" onClick={onDone}>Cancel</Button>
        <Button type="submit" variant="primary" icon={<CheckCircle2 className="h-4 w-4" />} loading={done.isPending} disabled={tooShort || future}>Mark as filed</Button>
      </div>
    </form>
  );
}

export function StatusPill({ item }: { item: CalendarItem }) {
  if (item.status === "completed") return <Badge tone="pos">Filed {item.completion ? fmtDate(item.completion.completed_on) : ""}</Badge>;
  if (item.status === "overdue") return <Badge tone="neg">Overdue</Badge>;
  if (item.status === "earlier") return <Badge tone="neutral">Before you joined</Badge>;
  return <Badge tone="neutral">Upcoming</Badge>;
}
