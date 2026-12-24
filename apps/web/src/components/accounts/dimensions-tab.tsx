"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, Tags } from "lucide-react";
import { useId, useState, type FormEvent } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Callout, Card, EmptyState, StatusBadge } from "@/components/ui/card";
import { Field, Input, MoneyInput, Select } from "@/components/ui/input";
import { Dialog, Segmented } from "@/components/ui/overlay";
import { DataState, Money, Table, Td, Th, THead, Tr } from "@/components/ui/table";
import { api, ApiError, errorMessage } from "@/lib/api";
import { fmtDate } from "@/lib/format";
import { DIMENSION_CODE, DIMENSION_KINDS, type Dimension } from "./labels";

type Kind = Dimension["kind"];
const KIND_LABEL = Object.fromEntries(DIMENSION_KINDS.map((k) => [k.value, k.label])) as Record<Kind, string>;
const DIMENSIONS_KEY = ["dimensions", "all"] as const;

function CreateDimensionDialog({ onOpenChange, existing, initialKind }: { onOpenChange: (open: boolean) => void; existing: Dimension[]; initialKind: Kind }) {
  const formId = useId();
  const queryClient = useQueryClient();
  const [kind, setKind] = useState<Kind>(initialKind);
  const [code, setCode] = useState("");
  const [name, setName] = useState("");
  const [cost, setCost] = useState<number | null>(null);
  const [errors, setErrors] = useState<{ code?: string; name?: string; standard_cost_minor?: string; form?: string }>({});

  const trimmedCode = code.trim();
  const duplicate = existing.find((d) => d.kind === kind && d.code.toLowerCase() === trimmedCode.toLowerCase());
  const codeError = trimmedCode && !DIMENSION_CODE.test(trimmedCode)
    ? "Use up to 40 letters, digits, dots, hyphens or underscores, starting with a letter or digit."
    : duplicate ? `${duplicate.code} is already a ${KIND_LABEL[kind].toLowerCase()}: “${duplicate.name}”.` : null;
  const costs = kind !== "project";
  const valid = Boolean(trimmedCode) && !codeError && name.trim().length > 0;

  const create = useMutation({
    mutationFn: () => api.post<Dimension>("/ledger/dimensions", {
      kind, code: trimmedCode, name: name.trim(), standard_cost_minor: costs ? cost : null,
    }),
    onSuccess: (dimension) => {
      void queryClient.invalidateQueries({ queryKey: ["dimensions"] });
      toast.success(`${KIND_LABEL[dimension.kind]} added`, { description: `${dimension.code} · ${dimension.name} can now be tagged on entries.` });
      onOpenChange(false);
    },
    onError: (error) => {
      if (error instanceof ApiError) {
        const fields = error.fields;
        if (Object.keys(fields).length > 0) {
          setErrors({ code: fields.code ? "Use up to 40 letters, digits, dots, hyphens or underscores, starting with a letter or digit." : undefined,
            name: fields.name, standard_cost_minor: fields.standard_cost_minor });
          return;
        }
        if (error.status === 409 && error.code === "conflict") {
          setErrors({ code: `A ${KIND_LABEL[kind].toLowerCase()} with code ${trimmedCode} already exists.` });
          return;
        }
      }
      setErrors({ form: errorMessage(error) });
    },
  });

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!valid || create.isPending) return;
    setErrors({});
    create.mutate();
  };

  return (
    <Dialog
      open
      onOpenChange={onOpenChange}
      title="New dimension"
      description="A tag for journal lines. Dimensions let you see profit by project, product or job without adding accounts."
      footer={
        <>
          <Button variant="ghost" onClick={() => onOpenChange(false)}>Cancel</Button>
          <Button type="submit" form={formId} variant="primary" loading={create.isPending} disabled={!valid}>Add {KIND_LABEL[kind].toLowerCase()}</Button>
        </>
      }
    >
      <form id={formId} onSubmit={submit} className="space-y-4" noValidate>
        {errors.form && <Callout tone="neg" title="The dimension was not added">{errors.form}</Callout>}
        <Field label="Kind" hint={DIMENSION_KINDS.find((k) => k.value === kind)?.hint}>
          {(props) => (
            <Select {...props} value={kind} onChange={(e) => setKind(e.target.value as Kind)} autoFocus>
              {DIMENSION_KINDS.map((k) => <option key={k.value} value={k.value}>{k.label}</option>)}
            </Select>
          )}
        </Field>
        <div className="grid gap-4 sm:grid-cols-[11rem_1fr]">
          <Field label="Code" error={codeError ?? errors.code} hint="Short and stable, e.g. ACME-2026.">
            {(props) => <Input {...props} value={code} onChange={(e) => { setCode(e.target.value); setErrors((prev) => ({ ...prev, code: undefined })); }} maxLength={40} autoComplete="off" spellCheck={false} className="code" />}
          </Field>
          <Field label="Name" error={errors.name}>
            {(props) => <Input {...props} value={name} onChange={(e) => setName(e.target.value)} maxLength={160} autoComplete="off" />}
          </Field>
        </div>
        {costs && (
          <Field label="Standard cost per unit" optional error={errors.standard_cost_minor} hint="Used to compare actual cost against standard. Leave empty if you do not track it.">
            {(props) => <MoneyInput {...props} value={cost} onValueChange={setCost} />}
          </Field>
        )}
      </form>
    </Dialog>
  );
}

export function DimensionsTab({ canManage, creating, onCreate, onCreateClose }: { canManage: boolean; creating: boolean; onCreate: () => void; onCreateClose: () => void }) {
  const [kind, setKind] = useState<Kind | "all">("all");
  const query = useQuery({ queryKey: DIMENSIONS_KEY, queryFn: () => api.get<{ items: Dimension[] }>("/ledger/dimensions") });
  const all = query.data?.items ?? [];
  const rows = kind === "all" ? all : all.filter((d) => d.kind === kind);
  const count = (k: Kind) => all.filter((d) => d.kind === k).length;

  return (
    <>
      <Card className="overflow-hidden">
        <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 border-b border-line p-3">
          <div role="group" aria-label="Kind of dimension" className="max-w-full overflow-x-auto">
            <Segmented<Kind | "all"> value={kind} onChange={setKind}
              options={[
                { value: "all", label: <>All <span className="num ml-1 text-ink-3">{all.length}</span></> },
                ...DIMENSION_KINDS.map((k) => ({ value: k.value, label: <>{k.plural} <span className="num ml-1 text-ink-3">{count(k.value)}</span></> })),
              ]} />
          </div>
          <p className="text-xs text-ink-3">Tag journal lines to slice profit without multiplying accounts.</p>
        </div>

        <DataState
          loading={query.isPending}
          error={query.error}
          onRetry={() => void query.refetch()}
          empty={rows.length === 0}
          emptyState={
            all.length > 0 ? (
              <EmptyState icon={<Tags className="h-5 w-5" />} title={`No ${DIMENSION_KINDS.find((k) => k.value === kind)?.plural.toLowerCase() ?? "dimensions"} yet`}
                description="Other kinds exist — switch the filter above to see them."
                action={canManage ? <Button variant="primary" icon={<Plus className="h-4 w-4" />} onClick={onCreate}>New dimension</Button> : undefined} />
            ) : (
              <EmptyState icon={<Tags className="h-5 w-5" />} title="No dimensions yet"
                description="Create projects, SKUs or jobs and tag journal lines with them to see revenue and cost for each one — the chart of accounts stays short."
                action={canManage ? <Button variant="primary" icon={<Plus className="h-4 w-4" />} onClick={onCreate}>New dimension</Button> : undefined} />
            )
          }
        >
          <Table className="min-w-[560px]">
            <THead>
              <tr><Th className="w-44">Code</Th><Th>Name</Th><Th>Kind</Th><Th num>Standard cost</Th><Th>Added</Th><Th>Status</Th></tr>
            </THead>
            <tbody>
              {rows.map((dimension) => (
                <Tr key={dimension.id}>
                  <Td className="code whitespace-nowrap text-[13px] text-ink-2">{dimension.code}</Td>
                  <Td className="text-ink">{dimension.name}</Td>
                  <Td muted>{KIND_LABEL[dimension.kind] ?? dimension.kind}</Td>
                  <Td num><Money value={dimension.standard_cost_minor} /></Td>
                  <Td muted className="whitespace-nowrap">{fmtDate(dimension.created_at)}</Td>
                  <Td><StatusBadge status={dimension.status} /></Td>
                </Tr>
              ))}
            </tbody>
          </Table>
        </DataState>
      </Card>

      {creating && canManage && (
        <CreateDimensionDialog existing={all} initialKind={kind === "all" ? "project" : kind} onOpenChange={(open) => { if (!open) onCreateClose(); }} />
      )}
    </>
  );
}
