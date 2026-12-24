"use client";

import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { RefreshCw, Trash2 } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { FormError } from "@/components/org/shared";
import { formErrors } from "@/components/org/types";
import { Button } from "@/components/ui/button";
import { Card, EmptyState } from "@/components/ui/card";
import { ConfirmDialog } from "@/components/ui/confirm";
import { Field, Input } from "@/components/ui/input";
import { Dialog } from "@/components/ui/overlay";
import { DataState, Pagination, Table, Td, Th, THead, Tr } from "@/components/ui/table";
import { api, errorMessage, type Page as Paged } from "@/lib/api";
import { fmtDate, todayIST } from "@/lib/format";
import { closeKeys, type FxRate } from "./types";

const LIMIT = 50;

export function FxTab({ canManage, adding, onAddClose }: { canManage: boolean; adding: boolean; onAddClose: () => void }) {
  const queryClient = useQueryClient();
  const [currency, setCurrency] = useState("");
  const [offset, setOffset] = useState(0);
  const [removing, setRemoving] = useState<FxRate | null>(null);
  const filter = /^[A-Z]{3}$/.test(currency) ? currency : "";
  const rates = useQuery({
    queryKey: closeKeys.fx(filter, offset),
    queryFn: () => api.get<Paged<FxRate>>("/fx/rates", { currency: filter || undefined, limit: LIMIT, offset }),
    placeholderData: keepPreviousData,
  });
  const remove = useMutation({
    mutationFn: (r: FxRate) => api.delete(`/fx/rates/${r.currency}/${r.rate_date}`),
    onSuccess: () => { void queryClient.invalidateQueries({ queryKey: ["fx-rates"] }); setRemoving(null); toast.success("Rate removed"); },
  });
  const rows = rates.data?.items ?? [];
  return (
    <>
      <div className="mb-4 flex flex-wrap items-end gap-3">
        <Field label="Currency" className="w-36">{(p) => <Input {...p} className="code uppercase" maxLength={3} placeholder="All" value={currency} onChange={(e) => { setCurrency(e.target.value.toUpperCase()); setOffset(0); }} />}</Field>
        <p className="pb-2 text-[13px] text-ink-3">Reference rates, INR per one unit. A document uses the latest rate dated on or before it.</p>
      </div>
      <Card>
        <DataState loading={rates.isPending} error={rates.error} onRetry={() => rates.refetch()} empty={rows.length === 0}
          emptyState={<EmptyState icon={<RefreshCw className="h-6 w-6" />} title={filter ? `No ${filter} rates` : "No FX rates recorded"} description="Record rates for foreign-currency bills, invoices and claims." />}>
          <Table>
            <THead><tr><Th>Currency</Th><Th>Date</Th><Th num>INR per unit</Th><Th>Source</Th>{canManage && <Th className="w-12"><span className="sr-only">Actions</span></Th>}</tr></THead>
            <tbody>
              {rows.map((r) => (
                <Tr key={`${r.currency}-${r.rate_date}`}>
                  <Td className="font-medium text-ink">{r.currency}</Td>
                  <Td>{fmtDate(r.rate_date)}</Td>
                  <Td num>{r.rate}</Td>
                  <Td muted>{r.source}</Td>
                  {canManage && <Td><Button size="icon" variant="ghost" aria-label={`Remove ${r.currency} rate for ${r.rate_date}`} onClick={() => setRemoving(r)}><Trash2 className="h-4 w-4" /></Button></Td>}
                </Tr>
              ))}
            </tbody>
          </Table>
          <Pagination total={rates.data?.total ?? 0} limit={LIMIT} offset={offset} onChange={setOffset} />
        </DataState>
      </Card>
      {removing && (
        <ConfirmDialog open onOpenChange={(o) => { if (!o) setRemoving(null); }} title={`Remove the ${removing.currency} rate for ${fmtDate(removing.rate_date)}?`}
          description="Documents already posted keep the rate they used." confirmLabel="Remove rate" busy={remove.isPending}
          error={remove.error ? errorMessage(remove.error) : null} onConfirm={() => remove.mutate(removing)}><p className="text-sm text-ink-2">{removing.rate}</p></ConfirmDialog>
      )}
      {adding && <FxRateDialog onClose={onAddClose} />}
    </>
  );
}

function FxRateDialog({ onClose }: { onClose: () => void }) {
  const queryClient = useQueryClient();
  const [form, setForm] = useState({ currency: "USD", rate_date: todayIST(), rate: "", source: "manual" });
  const save = useMutation({
    mutationFn: () => api.put("/fx/rates", { rates: [{ currency: form.currency, rate_date: form.rate_date, rate: form.rate.trim(), source: form.source.trim() || "manual" }] }),
    onSuccess: () => { void queryClient.invalidateQueries({ queryKey: ["fx-rates"] }); toast.success(`${form.currency} rate saved`); onClose(); },
  });
  const errors = formErrors(save.error, ["rates.0.currency", "rates.0.rate_date", "rates.0.rate", "rates.0.source"]);
  const valid = /^[A-Z]{3}$/.test(form.currency) && form.currency !== "INR" && /^\d+(\.\d{1,8})?$/.test(form.rate.trim()) && Number(form.rate) > 0 && form.rate_date;
  return (
    <Dialog open onOpenChange={(o) => { if (!o && !save.isPending) onClose(); }} title="Record an FX rate" description="Saving a rate for a currency and date that already has one corrects it."
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" disabled={!valid} loading={save.isPending} onClick={() => save.mutate()}>Save rate</Button></>}>
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Currency" error={errors.fields["rates.0.currency"]}>{(p) => <Input {...p} className="code uppercase" maxLength={3} value={form.currency} onChange={(e) => setForm({ ...form, currency: e.target.value.toUpperCase() })} />}</Field>
        <Field label="Date" error={errors.fields["rates.0.rate_date"]}>{(p) => <Input {...p} type="date" max={todayIST()} value={form.rate_date} onChange={(e) => setForm({ ...form, rate_date: e.target.value })} />}</Field>
        <Field label="INR per unit" hint="Up to 8 decimal places" error={errors.fields["rates.0.rate"]}>{(p) => <Input {...p} className="num" inputMode="decimal" value={form.rate} onChange={(e) => setForm({ ...form, rate: e.target.value })} />}</Field>
        <Field label="Source" optional error={errors.fields["rates.0.source"]}>{(p) => <Input {...p} maxLength={60} value={form.source} onChange={(e) => setForm({ ...form, source: e.target.value })} placeholder="e.g. RBI reference" />}</Field>
        <FormError message={errors.general} className="sm:col-span-2" />
      </div>
    </Dialog>
  );
}
