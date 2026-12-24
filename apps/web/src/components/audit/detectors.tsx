"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { BarChart3, Settings2 } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { FormError } from "@/components/org/shared";
import { formErrors } from "@/components/org/types";
import { Button } from "@/components/ui/button";
import { Badge, Callout, Card, CardHeader, EmptyState } from "@/components/ui/card";
import { ConfirmDialog } from "@/components/ui/confirm";
import { Field, Input, MoneyInput } from "@/components/ui/input";
import { Dialog } from "@/components/ui/overlay";
import { Switch } from "@/components/ui/switch";
import { DataState, Table, Td, Th, THead, Tr } from "@/components/ui/table";
import { api, errorMessage, type Page as Paged } from "@/lib/api";
import { fmtDate, inr, todayIST } from "@/lib/format";
import { useSession } from "@/lib/session";
import { auditKeys, humanKey, isMoneyParam, type AuditRun, type BenfordPopulation, type Detector, type Suppression } from "./types";

const CHAIN = new Set(["ledger_chain", "audit_chain"]);

const paramText = (key: string, value: number | number[]) =>
  Array.isArray(value) ? (value.length ? value.map((v) => (isMoneyParam(key) ? inr(v) : v)).join(", ") : "none") : isMoneyParam(key) ? inr(value) : String(value);

export function DetectorsTab() {
  const { can, session } = useSession();
  const manage = can("audit.manage") && session?.role !== "auditor";
  const queryClient = useQueryClient();
  const [editing, setEditing] = useState<Detector | null>(null);
  const detectors = useQuery({ queryKey: auditKeys.detectors, queryFn: () => api.get<Paged<Detector>>("/audit/detectors") });
  const runs = useQuery({ queryKey: auditKeys.runs, queryFn: () => api.get<Paged<AuditRun>>("/audit/runs", { limit: 1 }) });
  const last = runs.data?.items[0];
  const toggle = useMutation({
    mutationFn: ({ key, enabled }: { key: string; enabled: boolean }) => api.patch(`/audit/detectors/${key}`, { enabled }),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: auditKeys.detectors }),
    onError: (e) => toast.error(errorMessage(e)),
  });
  const rows = detectors.data?.items ?? [];
  return (
    <div className="space-y-5">
      <Card>
        <CardHeader title="Detectors" description={last ? `Last scan ${fmtDate(last.as_of)} — status per detector shown below.` : "No scan has run yet."} />
        <DataState loading={detectors.isPending} error={detectors.error} onRetry={() => detectors.refetch()} empty={rows.length === 0} emptyState={<EmptyState title="No detectors" />}>
          <Table>
            <THead><tr><Th>Detector</Th><Th>Last scan</Th><Th>Settings</Th><Th className="text-right">On</Th></tr></THead>
            <tbody>
              {rows.map((d) => {
                const result = last?.detectors[d.key];
                const scalar = Object.entries(d.params);
                return (
                  <Tr key={d.key}>
                    <Td><span className="font-medium text-ink">{d.title}</span><span className="block max-w-md text-xs text-ink-3">{d.description}</span></Td>
                    <Td>
                      {!result ? <span className="text-xs text-ink-3">—</span>
                        : result.status === "ok" ? <Badge tone={result.findings ? "warn" : "pos"}>{result.findings ? `${result.findings} finding${result.findings > 1 ? "s" : ""}` : "Clean"}</Badge>
                          : <span title={result.reason ?? undefined}><Badge tone={result.status === "failed" ? "neg" : "neutral"}>{humanKey(result.status)}</Badge></span>}
                      {result?.reason && <span className="mt-0.5 block max-w-xs text-xs text-ink-3">{result.reason}</span>}
                    </Td>
                    <Td>
                      {scalar.length === 0 ? <span className="text-xs text-ink-3">None</span> : (
                        <button type="button" disabled={!manage} onClick={() => setEditing(d)} className="text-left text-xs text-ink-2 enabled:hover:text-ink disabled:cursor-default">
                          {scalar.slice(0, 3).map(([k, v]) => <span key={k} className="block">{humanKey(k)}: <span className="num">{paramText(k, v)}</span>{d.overridden.includes(k) && <span className="ml-1 text-accent">changed</span>}</span>)}
                          {scalar.length > 3 && <span className="block text-ink-3">+{scalar.length - 3} more</span>}
                          {manage && <span className="mt-0.5 inline-flex items-center gap-1 text-accent"><Settings2 className="h-3 w-3" />Adjust</span>}
                        </button>
                      )}
                    </Td>
                    <Td className="text-right">
                      <Switch checked={d.enabled} disabled={!manage || CHAIN.has(d.key) || toggle.isPending} aria-label={`${d.title} ${d.enabled ? "on" : "off"}`}
                        onCheckedChange={(enabled: boolean) => toggle.mutate({ key: d.key, enabled })} />
                      {CHAIN.has(d.key) && <span className="block text-[11px] text-ink-3">Always on</span>}
                    </Td>
                  </Tr>
                );
              })}
            </tbody>
          </Table>
        </DataState>
      </Card>
      <SuppressionsCard manage={manage} />
      {editing && <ParamsDialog detector={editing} onClose={() => setEditing(null)} />}
    </div>
  );
}

function ParamsDialog({ detector, onClose }: { detector: Detector; onClose: () => void }) {
  const queryClient = useQueryClient();
  const scalars = Object.entries(detector.params).filter((e): e is [string, number] => !Array.isArray(e[1]));
  const [values, setValues] = useState<Record<string, string>>(() => Object.fromEntries(scalars.map(([k, v]) => [k, String(v)])));
  const parsed = Object.fromEntries(scalars.map(([k]) => [k, Number(values[k])]));
  const valid = scalars.every(([k]) => values[k]!.trim() !== "" && Number.isFinite(parsed[k]) && parsed[k]! >= 0
    && (Number.isInteger(detector.defaults[k] as number) ? Number.isInteger(parsed[k]) : true));
  const save = useMutation({
    mutationFn: () => {
      // Overrides only: what differs from the default, plus list parameters exactly as they were.
      const params: Record<string, number | number[]> = {};
      for (const [k, v] of Object.entries(detector.params)) if (Array.isArray(v) && detector.overridden.includes(k)) params[k] = v;
      for (const [k] of scalars) if (parsed[k] !== detector.defaults[k]) params[k] = parsed[k]!;
      return api.patch(`/audit/detectors/${detector.key}`, { params });
    },
    onSuccess: () => { void queryClient.invalidateQueries({ queryKey: auditKeys.detectors }); toast.success("Detector settings saved — they apply from the next scan"); onClose(); },
  });
  const errors = formErrors(save.error, []);
  return (
    <Dialog open onOpenChange={(o) => { if (!o && !save.isPending) onClose(); }} title={detector.title} description="Tune how sensitive this detector is. Defaults are shown under each field."
      footer={<><Button variant="ghost" onClick={() => setValues(Object.fromEntries(scalars.map(([k]) => [k, String(detector.defaults[k])])))}>Reset to defaults</Button>
        <Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" disabled={!valid} loading={save.isPending} onClick={() => save.mutate()}>Save</Button></>}>
      <div className="grid gap-3 sm:grid-cols-2">
        {scalars.map(([k]) => (
          <Field key={k} label={humanKey(k.replace(/_minor$/, ""))} hint={`Default ${paramText(k, detector.defaults[k] as number)}`}>
            {(p) => isMoneyParam(k)
              ? <MoneyInput {...p} value={Number.isFinite(parsed[k]) ? parsed[k]! : null} onValueChange={(v) => setValues((m) => ({ ...m, [k]: v === null ? "" : String(v) }))} />
              : <Input {...p} inputMode="decimal" className="num" value={values[k]} onChange={(e) => setValues((m) => ({ ...m, [k]: e.target.value }))} />}
          </Field>
        ))}
        <FormError message={errors.general} className="sm:col-span-2" />
      </div>
    </Dialog>
  );
}

function SuppressionsCard({ manage }: { manage: boolean }) {
  const queryClient = useQueryClient();
  const [revoking, setRevoking] = useState<Suppression | null>(null);
  const list = useQuery({ queryKey: auditKeys.suppressions, queryFn: () => api.get<Paged<Suppression>>("/audit/suppressions") });
  const revoke = useMutation({
    mutationFn: (id: string) => api.post(`/audit/suppressions/${id}/revoke`),
    onSuccess: () => { void queryClient.invalidateQueries({ queryKey: auditKeys.all }); toast.success("Suppression lifted"); setRevoking(null); },
  });
  const rows = list.data?.items ?? [];
  return (
    <Card>
      <CardHeader title="Muted findings" description="Suppressions created when a finding was dismissed. Each expires on its own." />
      <DataState loading={list.isPending} error={list.error} onRetry={() => list.refetch()} empty={rows.length === 0}
        emptyState={<p className="px-5 pb-5 text-sm text-ink-3">Nothing is muted.</p>}>
        <Table>
          <THead><tr><Th>Detector</Th><Th>Why</Th><Th>Scope</Th><Th>Until</Th><Th /></tr></THead>
          <tbody>
            {rows.map((s) => (
              <Tr key={s.id}>
                <Td className="text-ink">{humanKey(s.detector)}</Td>
                <Td muted>{s.reason}<span className="block text-xs">{s.created_by_name ?? ""}</span></Td>
                <Td muted>{s.party_id ? "One party" : s.account_id ? "One account" : s.subject_user_id ? "One person" : "Whole detector"}</Td>
                <Td>{s.active ? fmtDate(s.expires_at) : <Badge>{s.revoked_at ? "Lifted" : "Expired"}</Badge>}</Td>
                <Td className="text-right">{manage && s.active && <Button size="sm" variant="ghost" onClick={() => setRevoking(s)}>Lift</Button>}</Td>
              </Tr>
            ))}
          </tbody>
        </Table>
      </DataState>
      {revoking && (
        <ConfirmDialog open onOpenChange={(o) => { if (!o) setRevoking(null); }} title="Lift this suppression?" tone="primary"
          description="Matching findings are raised again from the next scan." confirmLabel="Lift" busy={revoke.isPending}
          error={revoke.error ? errorMessage(revoke.error) : null} onConfirm={() => revoke.mutate(revoking.id)}>
          <p className="text-sm text-ink-2">{humanKey(revoking.detector)} — {revoking.reason}</p>
        </ConfirmDialog>
      )}
    </Card>
  );
}

/* ---------------------------------- Benford ---------------------------------- */

const VERDICT: Record<string, { label: string; tone: "pos" | "neg" | "neutral" }> = {
  conforming: { label: "Conforms", tone: "pos" },
  nonconforming: { label: "Does not conform", tone: "neg" },
  insufficient_sample: { label: "Too few amounts", tone: "neutral" },
};

/** Observed first-digit share as a bar, expected share as a tick; numbers in the table beside it. */
function BenfordChart({ p }: { p: BenfordPopulation }) {
  const max = Math.max(35, ...p.digits.map((d) => Math.max(d.observed_pct, d.expected_pct)));
  return (
    <div className="grid gap-4 lg:grid-cols-[1fr_auto]">
      <div role="img" aria-label={`First-digit distribution for ${p.label}: observed bars against Benford's expected share`} className="space-y-1.5">
        {p.digits.map((d) => (
          <div key={d.digit} className="group flex items-center gap-2" title={`Digit ${d.digit}: ${d.observed_pct}% observed (${d.count}), ${d.expected_pct}% expected`}>
            <span className="num w-3 text-xs text-ink-3">{d.digit}</span>
            <div className="relative h-4 flex-1">
              <div className="absolute inset-y-0.5 left-0 rounded-r-[4px] bg-accent transition-opacity group-hover:opacity-80" style={{ width: `${(d.observed_pct / max) * 100}%` }} />
              <div className="absolute inset-y-0 w-0.5 rounded-full bg-ink" style={{ left: `calc(${(d.expected_pct / max) * 100}% - 1px)` }} aria-hidden="true" />
            </div>
          </div>
        ))}
        <div className="flex gap-4 pl-5 pt-1 text-xs text-ink-3">
          <span className="inline-flex items-center gap-1.5"><span className="h-2.5 w-4 rounded-[2px] bg-accent" />Observed</span>
          <span className="inline-flex items-center gap-1.5"><span className="h-3 w-0.5 bg-ink" />Expected (Benford)</span>
        </div>
      </div>
      <table className="text-xs">
        <thead><tr className="text-ink-3"><th className="px-2 text-left font-medium">Digit</th><th className="px-2 text-right font-medium">Count</th><th className="px-2 text-right font-medium">Observed</th><th className="px-2 text-right font-medium">Expected</th></tr></thead>
        <tbody className="num">
          {p.digits.map((d) => <tr key={d.digit}><td className="px-2">{d.digit}</td><td className="px-2 text-right">{d.count}</td><td className="px-2 text-right">{d.observed_pct}%</td><td className="px-2 text-right text-ink-3">{d.expected_pct}%</td></tr>)}
        </tbody>
      </table>
    </div>
  );
}

export function BenfordTab() {
  const [from, setFrom] = useState(() => todayIST(-365));
  const [to, setTo] = useState(() => todayIST());
  const report = useQuery({
    queryKey: auditKeys.benford(from, to),
    queryFn: () => api.get<Paged<BenfordPopulation>>("/audit/benford", { date_from: from, date_to: to }),
    enabled: Boolean(from && to),
  });
  const rows = report.data?.items ?? [];
  return (
    <div className="space-y-4">
      <Callout tone="info">Benford’s law predicts how often each first digit appears in naturally occurring amounts. A large deviation is a reason to look closer, never proof of fraud on its own.</Callout>
      <div className="flex flex-wrap items-end gap-3">
        <Field label="From">{(p) => <Input {...p} type="date" value={from} max={to} onChange={(e) => setFrom(e.target.value)} />}</Field>
        <Field label="To">{(p) => <Input {...p} type="date" value={to} min={from} onChange={(e) => setTo(e.target.value)} />}</Field>
      </div>
      <DataState loading={report.isPending} error={report.error} onRetry={() => report.refetch()} empty={rows.length === 0}
        emptyState={<EmptyState icon={<BarChart3 className="h-6 w-6" />} title="Nothing to analyse" description="No posted amounts fall in this date range." />}>
        <div className="space-y-4">
          {rows.map((p) => {
            const v = VERDICT[p.verdict] ?? { label: humanKey(p.verdict), tone: "neutral" as const };
            return (
              <Card key={p.population}>
                <CardHeader title={p.label} description={`${p.sample_size} amounts · needs at least ${p.min_sample} for a verdict`} action={<Badge tone={v.tone}>{v.label}</Badge>} />
                <div className="px-5 pb-5">
                  {p.sample_size === 0 ? <p className="text-sm text-ink-3">No amounts in this population.</p> : <BenfordChart p={p} />}
                  <p className="mt-3 text-xs text-ink-3">
                    Chi-square <span className="num text-ink-2">{p.chi_square}</span> (flag above {p.chi_square_threshold}, {p.degrees_of_freedom} d.f.) ·
                    mean absolute deviation <span className="num text-ink-2">{p.mad}</span> (flag above {p.mad_threshold})
                  </p>
                </div>
              </Card>
            );
          })}
        </div>
      </DataState>
    </div>
  );
}
