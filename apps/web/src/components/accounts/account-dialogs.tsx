"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Lock } from "lucide-react";
import { useId, useState, type FormEvent } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Callout } from "@/components/ui/card";
import { Checkbox, Field, Input, Select, Textarea } from "@/components/ui/input";
import { Dialog } from "@/components/ui/overlay";
import { Switch } from "@/components/ui/switch";
import { ACCOUNT_TYPE_LABEL, ACCOUNT_TYPES, type Account } from "@/lib/accounts";
import { api, ApiError, errorMessage } from "@/lib/api";
import { inr } from "@/lib/format";
import { scheduleHeadsFor } from "@/lib/schedule-iii";
import {
  ACCOUNT_CODE, CASH_FLOW_CATEGORIES, defaultCashFlowCategory, SUBTYPE_EFFECT, subtypeLabel, suggestCode, TYPE_SINGULAR, type CashFlowCategory,
} from "./labels";

type Errors = Partial<Record<"code" | "name" | "type" | "subtype" | "cash_flow_category" | "schedule_iii_head" | "description" | "form", string>>;

/** Standard heads for the type, plus any head already in use on accounts of that type (so nothing a CA set up disappears). */
function headOptions(accounts: Account[], type: Account["type"], current?: string | null): string[] {
  const standard = scheduleHeadsFor(type);
  const seen = new Set(standard.map((h) => h.toLowerCase()));
  const extra: string[] = [];
  for (const head of [current, ...accounts.filter((a) => a.type === type).map((a) => a.schedule_iii_head)]) {
    if (head && !seen.has(head.toLowerCase())) { seen.add(head.toLowerCase()); extra.push(head); }
  }
  return [...standard, ...extra.sort((a, b) => a.localeCompare(b))];
}

function invalidateBooks(queryClient: ReturnType<typeof useQueryClient>) {
  void queryClient.invalidateQueries({ queryKey: ["accounts"] });
  void queryClient.invalidateQueries({ queryKey: ["reports"] });
}

/** Turn an API failure into messages under the fields they belong to, or one message for the form. */
function toErrors(error: unknown, code: string): Errors {
  if (!(error instanceof ApiError)) return { form: errorMessage(error) };
  const fields = error.fields;
  if (Object.keys(fields).length > 0) {
    const known: Errors = {};
    const rest: string[] = [];
    for (const [field, message] of Object.entries(fields)) {
      if (field === "code") known.code = "Use up to 20 letters, digits, dots or hyphens, starting with a letter or digit.";
      else if (field === "name" || field === "type" || field === "subtype" || field === "cash_flow_category" || field === "schedule_iii_head" || field === "description") known[field] = message;
      else rest.push(`${field}: ${message}`);
    }
    if (rest.length > 0) known.form = rest.join(" · ");
    return known;
  }
  if (error.status === 409 && error.code === "conflict") return { code: `An account with code ${code} already exists (it may be inactive). Choose another code.` };
  if (/subtype/i.test(error.message)) return { subtype: error.message };
  return { form: error.message };
}

/* --------------------------------- Create --------------------------------- */

export function CreateAccountDialog({
  open, onOpenChange, accounts, subtypes, initialType = "expense",
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Every account, inactive ones included: used for the duplicate-code check and code suggestion. */
  accounts: Account[];
  /** The API's map of valid subtypes per account type. */
  subtypes: Record<string, string[]>;
  initialType?: Account["type"];
}) {
  const formId = useId();
  const queryClient = useQueryClient();
  const firstSubtype = (type: Account["type"]) => subtypes[type]?.[0] ?? "";
  const [type, setType] = useState<Account["type"]>(initialType);
  const [subtype, setSubtype] = useState(() => firstSubtype(initialType));
  const [code, setCode] = useState("");
  const [name, setName] = useState("");
  const [isCash, setIsCash] = useState(false);
  const [isContra, setIsContra] = useState(false);
  const [category, setCategory] = useState<CashFlowCategory>(() => defaultCashFlowCategory(firstSubtype(initialType)));
  const [categoryTouched, setCategoryTouched] = useState(false);
  const [head, setHead] = useState("");
  const [description, setDescription] = useState("");
  const [errors, setErrors] = useState<Errors>({});

  const trimmedCode = code.trim();
  const duplicate = accounts.find((a) => a.code.toLowerCase() === trimmedCode.toLowerCase());
  const codeError = trimmedCode && !ACCOUNT_CODE.test(trimmedCode)
    ? "Use up to 20 letters, digits, dots or hyphens, starting with a letter or digit."
    : duplicate ? `${duplicate.code} is already used by “${duplicate.name}”${duplicate.is_active ? "" : " (inactive)"}.` : null;
  const suggestion = suggestCode(accounts, type);
  const valid = Boolean(trimmedCode) && !codeError && name.trim().length > 0 && Boolean(subtype);

  const chooseSubtype = (next: string, forType: Account["type"] = type) => {
    setSubtype(next);
    // Cash and bank subtypes are cash accounts unless the user says otherwise.
    setIsCash(forType === "asset" && (next === "cash" || next === "bank"));
    if (!categoryTouched) setCategory(defaultCashFlowCategory(next));
  };
  const chooseType = (next: Account["type"]) => {
    setType(next);
    setHead("");
    chooseSubtype(firstSubtype(next), next);
  };

  const create = useMutation({
    mutationFn: () => api.post<Account>("/ledger/accounts", {
      code: trimmedCode, name: name.trim(), type, subtype,
      is_cash: type === "asset" && isCash, is_contra: isContra,
      cash_flow_category: category, schedule_iii_head: head || null, description: description.trim() || null,
    }),
    onSuccess: (account) => {
      invalidateBooks(queryClient);
      toast.success("Account created", { description: `${account.code} · ${account.name} is ready for entries.` });
      onOpenChange(false);
    },
    onError: (error) => setErrors(toErrors(error, trimmedCode)),
  });

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!valid || create.isPending) return;
    setErrors({});
    create.mutate();
  };
  const clear = (field: keyof Errors) => setErrors((prev) => (prev[field] ? { ...prev, [field]: undefined } : prev));

  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      size="lg"
      title="New account"
      description="Add an account to the chart. Its type and cash flag are frozen once it has postings, so choose them with care."
      footer={
        <>
          <Button variant="ghost" onClick={() => onOpenChange(false)}>Cancel</Button>
          <Button type="submit" form={formId} variant="primary" loading={create.isPending} disabled={!valid}>Create account</Button>
        </>
      }
    >
      <form id={formId} onSubmit={submit} className="space-y-4" noValidate>
        {errors.form && <Callout tone="neg" title="The account was not created">{errors.form}</Callout>}

        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Type" error={errors.type}>
            {(props) => (
              <Select {...props} value={type} onChange={(e) => chooseType(e.target.value as Account["type"])} autoFocus>
                {ACCOUNT_TYPES.map((t) => <option key={t} value={t}>{TYPE_SINGULAR[t]}</option>)}
              </Select>
            )}
          </Field>
          <Field label="Subtype" hint={SUBTYPE_EFFECT[type]} error={errors.subtype}>
            {(props) => (
              <Select {...props} value={subtype} onChange={(e) => { chooseSubtype(e.target.value); clear("subtype"); }}>
                {(subtypes[type] ?? []).map((s) => <option key={s} value={s}>{subtypeLabel(s)}</option>)}
              </Select>
            )}
          </Field>
        </div>

        <div className="grid gap-4 sm:grid-cols-[10rem_1fr]">
          <Field label="Code" error={codeError ?? errors.code}
            hint={suggestion && !trimmedCode ? (
              <>Next free in {ACCOUNT_TYPE_LABEL[type].toLowerCase()}:{" "}
                <button type="button" className="num font-medium text-accent hover:underline" onClick={() => setCode(suggestion)}>{suggestion}</button>
              </>
            ) : "Shown beside the name everywhere."}>
            {(props) => <Input {...props} value={code} onChange={(e) => { setCode(e.target.value); clear("code"); }} maxLength={20} autoComplete="off" spellCheck={false} className="num" placeholder={suggestion ?? "e.g. 6115"} />}
          </Field>
          <Field label="Name" error={errors.name}>
            {(props) => <Input {...props} value={name} onChange={(e) => { setName(e.target.value); clear("name"); }} maxLength={160} autoComplete="off" placeholder="e.g. Design Tools and Licences" />}
          </Field>
        </div>

        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Cash-flow category" error={errors.cash_flow_category}
            hint={CASH_FLOW_CATEGORIES.find((c) => c.value === category)?.hint}>
            {(props) => (
              <Select {...props} value={category} onChange={(e) => { setCategory(e.target.value as CashFlowCategory); setCategoryTouched(true); }}>
                {CASH_FLOW_CATEGORIES.map((c) => <option key={c.value} value={c.value}>{c.label}</option>)}
              </Select>
            )}
          </Field>
          <Field label="Schedule III head" optional error={errors.schedule_iii_head} hint="Where this account lands in the Schedule III view. Your CA can change it later.">
            {(props) => (
              <Select {...props} value={head} onChange={(e) => setHead(e.target.value)}>
                <option value="">Not mapped yet</option>
                {headOptions(accounts, type).map((h) => <option key={h} value={h}>{h}</option>)}
              </Select>
            )}
          </Field>
        </div>

        <fieldset className="space-y-2.5 rounded-[10px] border border-line bg-surface-2/40 px-3.5 py-3">
          <legend className="sr-only">Account behaviour</legend>
          {type === "asset" && (
            <label className="flex items-start gap-2.5 text-[13.5px] text-ink">
              <Checkbox checked={isCash} onChange={(e) => setIsCash(e.target.checked)} className="mt-0.5" />
              <span><span className="font-medium">Cash or bank account</span><span className="block text-xs text-ink-3">Its balance counts as cash, and entries through it drive the cash-flow statement.</span></span>
            </label>
          )}
          <label className="flex items-start gap-2.5 text-[13.5px] text-ink">
            <Checkbox checked={isContra} onChange={(e) => setIsContra(e.target.checked)} className="mt-0.5" />
            <span><span className="font-medium">Contra account</span><span className="block text-xs text-ink-3">Normally carries the opposite balance and reduces its group — like accumulated depreciation or sales returns.</span></span>
          </label>
        </fieldset>

        <Field label="Description" optional error={errors.description} hint="What belongs here, for whoever codes entries next.">
          {(props) => <Textarea {...props} value={description} onChange={(e) => setDescription(e.target.value)} maxLength={500} rows={2} />}
        </Field>
      </form>
    </Dialog>
  );
}

/* ---------------------------------- Edit ---------------------------------- */

/** Plain-language reasons for the refusals the API can give when an account is changed. */
function refusal(error: unknown, account: Account): Errors {
  if (error instanceof ApiError) {
    if (error.code === "system_account") {
      return { form: `${account.name} cannot be deactivated: automated postings (invoices, payroll, taxes, bank activity) are booked to it by its system key. You can still rename it or change how it is reported.` };
    }
    if (error.code === "account_frozen") {
      return { form: `${account.name} already has postings, so its type, currency and cash flag are frozen — changing them would rewrite past statements. Create a new account and move the balance with a journal entry instead.` };
    }
    if (error.status === 404) return { form: "This account no longer exists. Close this dialog and refresh the chart." };
  }
  return toErrors(error, account.code);
}

export function EditAccountDialog({
  account, accounts, onOpenChange,
}: { account: Account; accounts: Account[]; onOpenChange: (open: boolean) => void }) {
  const formId = useId();
  const activeId = useId();
  const queryClient = useQueryClient();
  const [name, setName] = useState(account.name);
  const [head, setHead] = useState(account.schedule_iii_head ?? "");
  const [category, setCategory] = useState(account.cash_flow_category);
  const [description, setDescription] = useState(account.description ?? "");
  const [active, setActive] = useState(account.is_active);
  const [errors, setErrors] = useState<Errors>({});

  // Only what changed is sent, so the audit log records exactly what was edited.
  const changes: Record<string, string | boolean> = {};
  if (name.trim() !== account.name) changes.name = name.trim();
  if (head !== (account.schedule_iii_head ?? "")) changes.schedule_iii_head = head;
  if (category !== account.cash_flow_category) changes.cash_flow_category = category;
  if (description.trim() !== (account.description ?? "")) changes.description = description.trim();
  if (active !== account.is_active) changes.is_active = active;
  const dirty = Object.keys(changes).length > 0;
  const valid = name.trim().length > 0;
  const system = Boolean(account.system_key);
  const balance = account.balance_minor ?? 0;

  const save = useMutation({
    mutationFn: () => api.patch<Account>(`/ledger/accounts/${account.id}`, changes),
    onSuccess: (updated) => {
      invalidateBooks(queryClient);
      toast.success(changes.is_active === false ? "Account deactivated" : changes.is_active === true ? "Account reactivated" : "Account updated", { description: `${updated.code} · ${updated.name}` });
      onOpenChange(false);
    },
    onError: (error) => setErrors(refusal(error, account)),
  });

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!dirty || !valid || save.isPending) return;
    setErrors({});
    save.mutate();
  };

  return (
    <Dialog
      open
      onOpenChange={onOpenChange}
      size="lg"
      title={<span className="flex items-baseline gap-2"><span className="num font-normal text-ink-3">{account.code}</span> Edit account</span>}
      description={`${TYPE_SINGULAR[account.type]} · ${subtypeLabel(account.subtype)}${account.is_cash ? " · Cash or bank" : ""}${account.is_contra ? " · Contra" : ""}`}
      footer={
        <>
          <Button variant="ghost" onClick={() => onOpenChange(false)}>Cancel</Button>
          <Button type="submit" form={formId} variant="primary" loading={save.isPending} disabled={!dirty || !valid}>Save changes</Button>
        </>
      }
    >
      <form id={formId} onSubmit={submit} className="space-y-4" noValidate>
        {errors.form && <Callout tone="neg" title="The change was not saved">{errors.form}</Callout>}

        <Field label="Name" error={errors.name}>
          {(props) => <Input {...props} value={name} onChange={(e) => setName(e.target.value)} maxLength={160} autoComplete="off" />}
        </Field>

        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Schedule III head" error={errors.schedule_iii_head} hint="Where this account lands in the Schedule III view.">
            {(props) => (
              <Select {...props} value={head} onChange={(e) => setHead(e.target.value)}>
                <option value="">Not mapped</option>
                {headOptions(accounts, account.type, account.schedule_iii_head).map((h) => <option key={h} value={h}>{h}</option>)}
              </Select>
            )}
          </Field>
          <Field label="Cash-flow category" error={errors.cash_flow_category}
            hint={CASH_FLOW_CATEGORIES.find((c) => c.value === category)?.hint}>
            {(props) => (
              <Select {...props} value={category} onChange={(e) => setCategory(e.target.value)}>
                {CASH_FLOW_CATEGORIES.map((c) => <option key={c.value} value={c.value}>{c.label}</option>)}
              </Select>
            )}
          </Field>
        </div>

        <Field label="Description" optional error={errors.description}>
          {(props) => <Textarea {...props} value={description} onChange={(e) => setDescription(e.target.value)} maxLength={500} rows={2} />}
        </Field>

        <div className="rounded-[10px] border border-line bg-surface-2/40 px-3.5 py-3">
          <div className="flex items-start justify-between gap-4">
            <div className="min-w-0">
              <label htmlFor={activeId} className="text-[13.5px] font-medium text-ink">Active</label>
              <p className="mt-0.5 text-xs leading-relaxed text-ink-3">
                {system
                  ? <>Automated postings use this account through its system key <span className="code text-ink-2">{account.system_key}</span>, so it must stay active. You can rename it and change how it is reported.</>
                  : "Inactive accounts keep their history and still appear on statements, but cannot be chosen for new entries."}
              </p>
            </div>
            <Switch id={activeId} aria-label="Active" checked={active} onCheckedChange={setActive} disabled={system} />
          </div>
          {!active && account.is_active && balance !== 0 && (
            <p className="mt-2 border-t border-line/70 pt-2 text-xs text-warn">
              This account still carries a balance of <span className="num whitespace-nowrap font-medium">{inr(Math.abs(balance))}</span>. It will stay on your statements; consider moving the balance first.
            </p>
          )}
        </div>

        <p className="flex items-start gap-2 text-xs leading-relaxed text-ink-3">
          <Lock className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
          <span>Code, type, subtype and the cash flag cannot be edited. Once an account has postings its nature is frozen so that past statements never change. To reclassify, create a new account and move the balance with a journal entry.</span>
        </p>
      </form>
    </Dialog>
  );
}
