"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Pencil, Plus, ScrollText, Trash2 } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { AccountSelect } from "@/components/account-select";
import { FormError } from "@/components/org/shared";
import { formErrors } from "@/components/org/types";
import { Button } from "@/components/ui/button";
import { Callout, Card, CardHeader, EmptyState } from "@/components/ui/card";
import { Input, MoneyInput } from "@/components/ui/input";
import { Dialog } from "@/components/ui/overlay";
import { DataState, Money, Table, Td, Th, THead, Tr } from "@/components/ui/table";
import { api } from "@/lib/api";
import { fmtDateTime } from "@/lib/format";
import { useSession } from "@/lib/session";
import { peopleKeys, type PolicyRule } from "./types";

export function PolicyTab() {
  const { can, session } = useSession();
  const manage = can("payroll.claims.manage") && session?.role !== "auditor";
  const [editing, setEditing] = useState(false);
  const policy = useQuery({ queryKey: peopleKeys.policy, queryFn: () => api.get<{ rules: PolicyRule[] }>("/people/claim-policy") });
  const rules = policy.data?.rules ?? [];
  return (
    <Card>
      <CardHeader title="Claim policy" description="Per-line limits and when a receipt is mandatory. Applies to new and resubmitted claims, never retroactively."
        action={manage && rules.length > 0 ? <Button size="sm" icon={<Pencil className="h-3.5 w-3.5" />} onClick={() => setEditing(true)}>Edit rules</Button> : undefined} />
      <div className="px-5 pb-3">
        <Callout tone="info">An over-limit line is flagged to the approver. A line above the receipt threshold without a receipt cannot be submitted, and neither can a receipt already used in another claim.</Callout>
      </div>
      <DataState loading={policy.isPending} error={policy.error} onRetry={() => policy.refetch()} empty={rules.length === 0}
        emptyState={<EmptyState icon={<ScrollText className="h-6 w-6" />} title="No claim policy"
          description="Without rules, claims are checked only for duplicate receipts."
          action={manage ? <Button variant="primary" icon={<Plus className="h-4 w-4" />} onClick={() => setEditing(true)}>Add rules</Button> : undefined} />}>
        <Table>
          <THead><tr><Th>Applies to</Th><Th num>Max per line</Th><Th num>Receipt needed above</Th><Th>Note</Th></tr></THead>
          <tbody>
            {rules.map((r) => (
              <Tr key={r.id}>
                <Td className="font-medium text-ink">{r.account_id ? <><span className="code text-xs text-ink-3">{r.account_code}</span> {r.account_name}</> : "Every line (default)"}</Td>
                <Td num>{r.max_per_line_minor === null ? <span className="text-ink-3">No limit</span> : <Money value={r.max_per_line_minor} />}</Td>
                <Td num>{r.receipt_required_above_minor === null ? <span className="text-ink-3">Never required</span> : <Money value={r.receipt_required_above_minor} />}</Td>
                <Td muted>{r.note ?? "—"}</Td>
              </Tr>
            ))}
          </tbody>
        </Table>
        <p className="border-t border-line px-5 py-2 text-xs text-ink-3">Last changed {fmtDateTime(rules.map((r) => r.updated_at).sort().at(-1))}</p>
      </DataState>
      {editing && <PolicyDialog rules={rules} onClose={() => setEditing(false)} />}
    </Card>
  );
}

interface RuleDraft { key: number; account: string; max: number | null; receipt: number | null; note: string }

function PolicyDialog({ rules, onClose }: { rules: PolicyRule[]; onClose: () => void }) {
  const queryClient = useQueryClient();
  const [drafts, setDrafts] = useState<RuleDraft[]>(() =>
    rules.length
      ? rules.map((r, i) => ({ key: i, account: r.account_id ?? "", max: r.max_per_line_minor, receipt: r.receipt_required_above_minor, note: r.note ?? "" }))
      : [{ key: 0, account: "", max: null, receipt: null, note: "" }],
  );
  const [nextKey, setNextKey] = useState(rules.length + 1);
  const save = useMutation({
    mutationFn: () => api.put<{ rules: PolicyRule[] }>("/people/claim-policy", {
      rules: drafts.map((d) => ({ account: d.account || null, max_per_line_minor: d.max, receipt_required_above_minor: d.receipt, note: d.note.trim() || null })),
    }),
    onSuccess: () => { void queryClient.invalidateQueries({ queryKey: peopleKeys.all }); toast.success("Claim policy saved"); onClose(); },
  });
  const errors = formErrors(save.error, []);
  const accounts = drafts.map((d) => d.account);
  const duplicate = accounts.some((a, i) => accounts.indexOf(a) !== i);
  const update = (key: number, patch: Partial<RuleDraft>) => setDrafts((ds) => ds.map((d) => (d.key === key ? { ...d, ...patch } : d)));
  return (
    <Dialog open size="lg" onOpenChange={(o) => { if (!o && !save.isPending) onClose(); }} title="Claim policy rules"
      description="Saving replaces every rule. A rule without an account is the default for any line no other rule covers."
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button>
        <Button variant="primary" disabled={duplicate || (drafts.some((d) => d.max !== null && d.max <= 0))} loading={save.isPending} onClick={() => save.mutate()}>Save policy</Button></>}>
      <div className="space-y-2">
        {drafts.map((d, i) => (
          <div key={d.key} className="grid grid-cols-12 gap-2 rounded-[10px] border border-line p-2.5">
            <div className="col-span-11">
              <AccountSelect aria-label={`Rule ${i + 1} account`} value={d.account} onChange={(e) => update(d.key, { account: e.target.value })}
                filter={(a) => a.type === "expense" || a.type === "asset"} placeholder="Every line (default rule)" />
            </div>
            <Button className="col-span-1" size="icon" variant="ghost" aria-label={`Remove rule ${i + 1}`} onClick={() => setDrafts((ds) => ds.filter((x) => x.key !== d.key))}>
              <Trash2 className="h-4 w-4" />
            </Button>
            <label className="col-span-6 space-y-1 text-xs text-ink-3 sm:col-span-4">Max per line
              <MoneyInput aria-label={`Rule ${i + 1} max per line`} value={d.max} onValueChange={(v) => update(d.key, { max: v })} placeholder="No limit" />
            </label>
            <label className="col-span-6 space-y-1 text-xs text-ink-3 sm:col-span-4">Receipt needed above
              <MoneyInput aria-label={`Rule ${i + 1} receipt threshold`} value={d.receipt} onValueChange={(v) => update(d.key, { receipt: v })} placeholder="Never" />
            </label>
            <label className="col-span-12 space-y-1 text-xs text-ink-3 sm:col-span-4">Note
              <Input aria-label={`Rule ${i + 1} note`} value={d.note} maxLength={500} onChange={(e) => update(d.key, { note: e.target.value })} />
            </label>
          </div>
        ))}
        {duplicate && <p role="alert" className="text-xs text-neg">Each account can have only one rule.</p>}
        <Button size="sm" variant="ghost" icon={<Plus className="h-3.5 w-3.5" />} disabled={drafts.length >= 50}
          onClick={() => { setDrafts((ds) => [...ds, { key: nextKey, account: "", max: null, receipt: null, note: "" }]); setNextKey((k) => k + 1); }}>Add rule</Button>
        {drafts.length === 0 && <p className="text-sm text-ink-3">No rules: saving clears the policy.</p>}
        <FormError message={errors.general} />
      </div>
    </Dialog>
  );
}
