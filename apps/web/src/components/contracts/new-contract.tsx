"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Callout, Skeleton } from "@/components/ui/card";
import { Field, Input, MoneyInput, Select, Textarea } from "@/components/ui/input";
import { Dialog } from "@/components/ui/overlay";
import { api, ApiError, errorMessage } from "@/lib/api";
import { LintFindings } from "./lint-findings";
import type { ContractDetail, LintReport, TemplateDetail, TemplateSummary, TemplateVariable } from "./types";

type Values = Record<string, string | number | null>;

function VariableField({ v, value, onChange, error }: { v: TemplateVariable; value: string | number | null; onChange: (value: string | number | null) => void; error?: string }) {
  const label = v.label.replace(/\s*\(paise\)$/, "");
  return (
    <Field label={label} optional={!v.required} error={error}>
      {(props) => {
        if (v.type === "money") return <MoneyInput {...props} value={typeof value === "number" ? value : null} onValueChange={onChange} />;
        if (v.type === "integer") {
          return <Input {...props} type="number" inputMode="numeric" min={v.min ?? undefined} max={v.max ?? undefined}
            value={value ?? ""} onChange={(e) => onChange(e.target.value === "" ? null : Number.parseInt(e.target.value, 10))} />;
        }
        if (v.type === "date") return <Input {...props} type="date" value={(value as string) ?? ""} onChange={(e) => onChange(e.target.value || null)} />;
        if (v.type === "month") {
          return <Input {...props} type="month" value={typeof value === "string" ? value.slice(0, 7) : ""}
            onChange={(e) => onChange(e.target.value ? `${e.target.value}-01` : null)} />;
        }
        if (v.type === "choice") {
          return (
            <Select {...props} value={(value as string) ?? ""} onChange={(e) => onChange(e.target.value || null)}>
              <option value="">Choose…</option>
              {(v.choices ?? []).map((c) => <option key={c.value} value={c.value}>{c.label}</option>)}
            </Select>
          );
        }
        return <Input {...props} value={(value as string) ?? ""} maxLength={v.max_len ?? undefined} onChange={(e) => onChange(e.target.value)} />;
      }}
    </Field>
  );
}

/**
 * Draft a contract from a template. Legal wording comes from the template and cannot be edited
 * here; the user fills in the variables and may add their own clauses, which are linted.
 */
export function NewContractDialog({ open, onOpenChange, onCreated }: { open: boolean; onOpenChange: (open: boolean) => void; onCreated: (id: string) => void }) {
  const queryClient = useQueryClient();
  const [templateKey, setTemplateKey] = useState("offer_letter");
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [values, setValues] = useState<Values>({});
  const [extra, setExtra] = useState<{ title: string; text: string }[]>([]);
  const [lint, setLint] = useState<LintReport | null>(null);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});

  const templates = useQuery({ queryKey: ["contract-templates"], queryFn: () => api.get<{ items: TemplateSummary[] }>("/contracts/templates"), enabled: open });
  const template = useQuery({ queryKey: ["contract-template", templateKey], queryFn: () => api.get<TemplateDetail>(`/contracts/templates/${templateKey}`), enabled: open && Boolean(templateKey) });

  const reset = () => { setName(""); setEmail(""); setValues({}); setExtra([]); setLint(null); setFieldErrors({}); };

  const checkExtra = useMutation({
    mutationFn: () => api.post<LintReport>("/contracts/lint", { body: extra.map((c) => `${c.title}. ${c.text}`).join("\n\n"), category: template.data?.category }),
    onSuccess: setLint,
    onError: (e) => toast.error(errorMessage(e)),
  });

  const create = useMutation({
    mutationFn: () => {
      const variables = Object.fromEntries(Object.entries(values).filter(([, v]) => v !== null && v !== ""));
      return api.post<ContractDetail>("/contracts", {
        template_key: templateKey, counterparty_name: name.trim(), counterparty_email: email.trim() || null, variables,
        additional_clauses: extra.filter((c) => c.title.trim() && c.text.trim()),
      });
    },
    onSuccess: (contract) => {
      void queryClient.invalidateQueries({ queryKey: ["contracts"] });
      toast.success(contract.lint.blocks ? "Draft saved — it has wording that must be fixed before sending" : "Draft saved");
      reset();
      onOpenChange(false);
      onCreated(contract.id);
    },
    onError: (e) => {
      if (e instanceof ApiError && Object.keys(e.fields).length) {
        setFieldErrors(Object.fromEntries(Object.entries(e.fields).map(([k, msg]) => [k.replace(/^variables\./, ""), msg])));
      } else toast.error(errorMessage(e));
    },
  });

  const vars = (template.data?.variables ?? []).filter((v) => v.name !== template.data?.counterparty_variable && v.name !== "employer_name");
  const missingRequired = vars.some((v) => v.required && (values[v.name] === undefined || values[v.name] === null || values[v.name] === ""));

  return (
    <Dialog open={open} onOpenChange={(next) => { if (!next) reset(); onOpenChange(next); }} size="lg" title="Draft a contract"
      description="The legal wording comes from the template and cannot be edited here. Fill in the details; the document is checked before it can be sent."
      footer={<><Button variant="ghost" onClick={() => onOpenChange(false)}>Cancel</Button>
        <Button variant="primary" loading={create.isPending} disabled={!name.trim() || missingRequired || !template.data} onClick={() => create.mutate()}>Save draft</Button></>}>
      <div className="space-y-5">
        <Field label="Template">
          {(props) => (
            <Select {...props} value={templateKey} onChange={(e) => { setTemplateKey(e.target.value); setValues({}); setFieldErrors({}); }}>
              {(templates.data?.items ?? []).filter((t) => !t.error).map((t) => (
                <option key={t.key} value={t.key}>{t.title}{t.origin === "custom" ? " (your version)" : ""}</option>
              ))}
            </Select>
          )}
        </Field>
        {template.data?.review_banner && <Callout tone="warn" title="Unverified template">{template.data.review_banner} {template.data.description}</Callout>}

        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Signer's full name" error={fieldErrors.counterparty_name}>{(p) => <Input {...p} value={name} onChange={(e) => setName(e.target.value)} placeholder="Asha Rao" autoComplete="off" />}</Field>
          <Field label="Signer's email" hint="The signing link and code go here." error={fieldErrors.counterparty_email}>{(p) => <Input {...p} type="email" value={email} onChange={(e) => setEmail(e.target.value)} placeholder="asha@example.com" autoComplete="off" />}</Field>
        </div>

        {template.isPending ? <Skeleton className="h-40 w-full" /> : (
          <div className="grid gap-4 sm:grid-cols-2">
            {vars.map((v) => (
              <VariableField key={v.name} v={v} value={values[v.name] ?? null} error={fieldErrors[v.name]}
                onChange={(value) => setValues((prev) => ({ ...prev, [v.name]: value }))} />
            ))}
          </div>
        )}

        <div className="space-y-3 rounded-[12px] border border-line p-4">
          <div className="flex items-center justify-between gap-3">
            <div>
              <div className="text-sm font-medium text-ink">Additional clauses</div>
              <p className="text-[12.5px] text-ink-3">Your own terms. Each one is checked against Indian Contract Act §27 before the document can be sent.</p>
            </div>
            <Button size="sm" icon={<Plus className="h-3.5 w-3.5" />} disabled={extra.length >= 12} onClick={() => setExtra((x) => [...x, { title: "", text: "" }])}>Add</Button>
          </div>
          {extra.map((c, i) => (
            <div key={i} className="space-y-2 rounded-[10px] bg-surface-2/60 p-3">
              <div className="flex gap-2">
                <Input aria-label={`Clause ${i + 1} title`} value={c.title} maxLength={120} placeholder="Clause title"
                  onChange={(e) => setExtra((x) => x.map((y, j) => (j === i ? { ...y, title: e.target.value } : y)))} />
                <Button size="icon" variant="ghost" aria-label={`Remove clause ${i + 1}`} onClick={() => setExtra((x) => x.filter((_, j) => j !== i))}><Trash2 className="h-4 w-4" /></Button>
              </div>
              <Textarea aria-label={`Clause ${i + 1} text`} value={c.text} maxLength={4000} rows={3}
                onChange={(e) => { setLint(null); setExtra((x) => x.map((y, j) => (j === i ? { ...y, text: e.target.value } : y))); }} />
            </div>
          ))}
          {extra.length > 0 && <Button size="sm" loading={checkExtra.isPending} disabled={extra.every((c) => c.text.trim().length < 10)} onClick={() => checkExtra.mutate()}>Check these clauses</Button>}
          {lint && <LintFindings report={lint} compact />}
        </div>
      </div>
    </Dialog>
  );
}
