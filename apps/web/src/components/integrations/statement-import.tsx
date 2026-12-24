"use client";

import { useMutation } from "@tanstack/react-query";
import { FileUp } from "lucide-react";
import { useRef, useState } from "react";
import { FormError, formErrors } from "@/components/commerce/shared";
import { Button } from "@/components/ui/button";
import { Field, Select } from "@/components/ui/input";
import { Dialog } from "@/components/ui/overlay";
import { api, ApiError } from "@/lib/api";
import { fmtDate } from "@/lib/format";
import { useIntegrationsSync, type Connector } from "./types";

interface Imported { rows: number; new: number; duplicates: number; period_start: string; period_end: string }
type Columns = { date: string; description: string; amount: string; debit: string; credit: string };

/** Any channel's CSV. Unknown column names are asked for once and remembered for that channel. */
export function StatementImport({ connector, onClose }: { connector: Connector; onClose: () => void }) {
  const sync = useIntegrationsSync();
  const input = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<File | null>(null);
  const [headers, setHeaders] = useState<string[]>([]);
  const [delimiter, setDelimiter] = useState(",");
  const [asking, setAsking] = useState(false);
  const [m, setM] = useState<Columns>({ date: "", description: "", amount: "", debit: "", credit: "" });
  const pick = async (f: File | null) => {
    setFile(f);
    go.reset();
    if (!f) return;
    const first = (await f.slice(0, 4096).text()).split(/\r?\n/)[0] ?? "";
    const d = [";", "\t", "|"].find((x) => first.includes(x)) ?? ",";
    setDelimiter(d);
    setHeaders(first.replace(/^\ufeff/, "").split(d).map((h) => h.trim().replace(/^"|"$/g, "")).filter(Boolean));
  };
  const go = useMutation({
    mutationFn: () => {
      const form = new FormData();
      form.append("file", file!);
      if (asking) {
        const mapping: Record<string, string> = { date: m.date, description: m.description, delimiter };
        // One plain amount column: money received is positive on a payment channel.
        if (m.amount) Object.assign(mapping, { amount: m.amount, charges_are: "negative" });
        else { if (m.debit) mapping.debit = m.debit; if (m.credit) mapping.credit = m.credit; }
        form.append("mapping", JSON.stringify(mapping));
      }
      return api.upload<Imported>(`/connectors/${connector.id}/statements`, form);
    },
    onSuccess: () => sync(),
    onError: (e) => { if (e instanceof ApiError && e.code === "statement_mapping_required") setAsking(true); },
  });
  const unknownColumns = go.error instanceof ApiError && go.error.code === "statement_mapping_required";
  const errors = formErrors(unknownColumns ? null : go.error, []);
  const ready = Boolean(file) && (!asking || Boolean(m.date && m.description && (m.amount || m.debit || m.credit)));
  const column = (k: keyof Columns, label: string, optional = false) => (
    <Field label={label} optional={optional}>{(p) => (
      <Select {...p} value={m[k]} onChange={(e) => setM((prev) => ({ ...prev, [k]: e.target.value }))}><option value="">Choose</option>{headers.map((h) => <option key={h} value={h}>{h}</option>)}</Select>
    )}</Field>
  );
  if (go.data) {
    const r = go.data;
    return (
      <Dialog open onOpenChange={(o) => { if (!o) onClose(); }} title="Statement read" footer={<Button variant="primary" onClick={onClose}>Done</Button>}>
        <p className="text-sm text-ink-2">{r.new} new {r.new === 1 ? "transaction" : "transactions"} from {fmtDate(r.period_start)} to {fmtDate(r.period_end)}{r.duplicates ? `; ${r.duplicates} already known` : ""}. Find them under Transactions.</p>
      </Dialog>
    );
  }
  return (
    <Dialog open onOpenChange={(o) => { if (!o && !go.isPending) onClose(); }} title={`Upload a statement for ${connector.display_name}`} description="A CSV export. The same or an overlapping file adds nothing twice."
      footer={<><Button variant="ghost" onClick={onClose} disabled={go.isPending}>Cancel</Button><Button variant="primary" disabled={!ready} loading={go.isPending} onClick={() => go.mutate()}>Upload</Button></>}>
      <div className="space-y-4">
        <input ref={input} type="file" accept=".csv,text/csv" className="hidden" onChange={(e) => void pick(e.target.files?.[0] ?? null)} />
        <Button icon={<FileUp className="h-4 w-4" />} onClick={() => input.current?.click()}>{file ? file.name : "Choose a CSV file"}</Button>
        {asking && (
          <div className="space-y-3 rounded-[12px] border border-line p-3">
            <p className="text-[13px] text-ink-2">Which column is which? This is remembered for {connector.display_name}.</p>
            <div className="grid gap-3 sm:grid-cols-2">{column("date", "Date")}{column("description", "Description")}{column("amount", "One amount column", true)}{column("debit", "Money out", true)}{column("credit", "Money in", true)}</div>
          </div>
        )}
        <FormError message={errors.general} />
      </div>
    </Dialog>
  );
}
