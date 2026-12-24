"use client";

import { useQueryClient } from "@tanstack/react-query";
import { ArrowDown, ArrowUp, Plus, Quote, Trash2, TriangleAlert, X } from "lucide-react";
import { useMemo, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Callout } from "@/components/ui/card";
import { Checkbox, Field, Input, MoneyInput, Select } from "@/components/ui/input";
import { Dialog, Segmented } from "@/components/ui/overlay";
import { api, errorMessage } from "@/lib/api";
import type { Directory } from "./directory";
import { approverLabel, describeEscalation, describePolicy, type NameLookup } from "./policy-text";
import {
  approvalKeys, DEFAULT_ESCALATION_HOURS, subjectPlural,
  type ApproverSpec, type Policy, type PolicyInput, type StepMode, type StepSpec,
} from "./types";

const MAX_STEPS = 8;
const MAX_APPROVERS = 20;
const ESCALATION_CHOICES = [4, 8, 24, 48, 72, 168, 336];

interface StepDraft extends StepSpec { key: number }
let stepKey = 0;
const newStep = (): StepDraft => ({ key: ++stepKey, mode: "any", quorum: 2, approvers: [], escalate_after_hours: DEFAULT_ESCALATION_HOURS });

/** A stored step, with the defaults the engine would apply filled in. */
export function normalizeStep(step: Partial<StepSpec>): StepSpec {
  const mode: StepMode = step.mode === "all" || step.mode === "quorum" ? step.mode : "any";
  return {
    mode,
    quorum: mode === "quorum" ? Math.max(2, Number(step.quorum) || 2) : 1,
    approvers: (step.approvers ?? []).map((a) => ({ type: a.type, ...(a.ref ? { ref: a.ref } : {}) })),
    escalate_after_hours: Number(step.escalate_after_hours) || DEFAULT_ESCALATION_HOURS,
  };
}

/** The full body the API expects, rebuilt from a stored policy (used for edits and the active toggle). */
export function policyToInput(policy: Policy): PolicyInput {
  return {
    name: policy.name,
    subject_type: policy.subject_type,
    priority: policy.priority,
    conditions: { ...(policy.conditions ?? {}) },
    steps: policy.steps.map(normalizeStep),
    require_sod: policy.require_sod,
    active: policy.active,
  };
}

const sameApprover = (a: ApproverSpec, b: ApproverSpec) => a.type === b.type && (a.ref ?? null) === (b.ref ?? null);
const encode = (a: ApproverSpec) => (a.ref ? `${a.type}:${a.ref}` : a.type);
function decode(value: string): ApproverSpec {
  const at = value.indexOf(":");
  return at < 0 ? { type: value as ApproverSpec["type"] } : { type: value.slice(0, at) as ApproverSpec["type"], ref: value.slice(at + 1) };
}

const MODE_HELP: Record<StepMode, string> = {
  any: "The first approval completes this step.",
  all: "Everyone listed must approve.",
  quorum: "Completes when this many different people have approved.",
};

function StepEditor({
  step, index, count, directory, names, onChange, onMove, onRemove,
}: {
  step: StepDraft; index: number; count: number; directory: Directory; names: NameLookup;
  onChange: (patch: Partial<StepDraft>) => void; onMove: (delta: -1 | 1) => void; onRemove: () => void;
}) {
  const n = index + 1;
  const has = (spec: ApproverSpec) => step.approvers.some((a) => sameApprover(a, spec));
  const add = (value: string) => {
    if (!value) return;
    const spec = decode(value);
    if (!has(spec) && step.approvers.length < MAX_APPROVERS) onChange({ approvers: [...step.approvers, spec] });
  };
  const emptyRoles = step.approvers
    .filter((a) => a.type === "role")
    .map((a) => directory.roles.find((r) => r.key === a.ref))
    .filter((r) => r && r.member_count !== undefined && Number(r.member_count) === 0)
    .map((r) => r!.name);
  const escalationChoices = ESCALATION_CHOICES.includes(step.escalate_after_hours)
    ? ESCALATION_CHOICES
    : [...ESCALATION_CHOICES, step.escalate_after_hours].sort((a, b) => a - b);

  return (
    <li className="rounded-[12px] border border-line bg-surface p-3.5 shadow-sm">
      <div className="flex items-center gap-2">
        <span className="num flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-ink text-xs font-semibold text-ink-inverse" aria-hidden="true">{n}</span>
        <h4 className="text-[13.5px] font-semibold text-ink">Step {n}</h4>
        <div className="ml-auto flex items-center">
          <Button size="icon" variant="ghost" className="h-8 w-8" aria-label={`Move step ${n} earlier`} disabled={index === 0} onClick={() => onMove(-1)}><ArrowUp className="h-4 w-4" /></Button>
          <Button size="icon" variant="ghost" className="h-8 w-8" aria-label={`Move step ${n} later`} disabled={index === count - 1} onClick={() => onMove(1)}><ArrowDown className="h-4 w-4" /></Button>
          <Button size="icon" variant="ghost" className="h-8 w-8 hover:text-neg" aria-label={`Remove step ${n}`} disabled={count <= 1} onClick={onRemove}><Trash2 className="h-4 w-4" /></Button>
        </div>
      </div>

      <div className="mt-3 space-y-3">
        <div>
          <span id={`step-${step.key}-approvers`} className="text-[13px] font-medium text-ink-2">Who can approve</span>
          {step.approvers.length > 0 && (
            <ul className="mt-1.5 flex flex-wrap gap-1.5" aria-labelledby={`step-${step.key}-approvers`}>
              {step.approvers.map((approver) => (
                <li key={encode(approver)} className="inline-flex items-center gap-1 rounded-full border border-line bg-surface-2 py-0.5 pl-2.5 pr-1 text-[12.5px] text-ink">
                  <span className="max-w-[14rem] truncate">{approverLabel(approver, names)}</span>
                  <button type="button" className="rounded-full p-0.5 text-ink-3 hover:bg-surface-3 hover:text-neg"
                    aria-label={`Remove ${approverLabel(approver, names)} from step ${n}`}
                    onClick={() => onChange({ approvers: step.approvers.filter((a) => !sameApprover(a, approver)) })}>
                    <X className="h-3 w-3" />
                  </button>
                </li>
              ))}
            </ul>
          )}
          <Select className="mt-2" value="" onChange={(e) => add(e.target.value)} aria-label={`Add an approver to step ${n}`} disabled={step.approvers.length >= MAX_APPROVERS}>
            <option value="">{step.approvers.length === 0 ? "Choose who approves…" : "Add another approver…"}</option>
            <optgroup label="Anyone holding a role">
              {directory.roles.map((role) => (
                <option key={role.key} value={`role:${role.key}`} disabled={has({ type: "role", ref: role.key })}>
                  {role.name}{role.member_count !== undefined ? ` · ${role.member_count} ${Number(role.member_count) === 1 ? "person" : "people"}` : ""}
                </option>
              ))}
            </optgroup>
            {directory.members && directory.members.length > 0 && (
              <optgroup label="A specific member">
                {directory.members.map((member) => (
                  <option key={member.user_id} value={`user:${member.user_id}`} disabled={has({ type: "user", ref: member.user_id })}>
                    {member.name} · {member.role_name}
                  </option>
                ))}
              </optgroup>
            )}
            <optgroup label="Worked out from the request">
              <option value="manager_of_submitter" disabled={has({ type: "manager_of_submitter" })}>The submitter’s manager</option>
              <option value="cost_center_owner" disabled={has({ type: "cost_center_owner" })}>The cost-centre owner</option>
              <option value="any_approver" disabled={has({ type: "any_approver" })}>Any other approver (everyone eligible)</option>
            </optgroup>
          </Select>
          {emptyRoles.length > 0 && (
            <p className="mt-1.5 flex items-start gap-1.5 text-xs text-warn">
              <TriangleAlert className="mt-px h-3.5 w-3.5 shrink-0" aria-hidden="true" />
              Nobody holds {emptyRoles.join(" or ")} yet. Until someone does, this step falls through to the escalation contact and then the owners.
            </p>
          )}
        </div>

        <div className="grid gap-3 sm:grid-cols-2">
          <div>
            <span id={`step-${step.key}-mode`} className="mb-1.5 block text-[13px] font-medium text-ink-2">How many must approve</span>
            <div className="flex flex-wrap items-center gap-2">
              <Segmented<StepMode> size="sm" value={step.mode} onChange={(mode) => onChange({ mode })}
                options={[{ value: "any", label: "Any one" }, { value: "all", label: "All" }, { value: "quorum", label: "At least…" }]} />
              {step.mode === "quorum" && (
                <Input type="number" inputMode="numeric" min={2} max={20} value={step.quorum} aria-label={`Approvals needed in step ${n}`}
                  onChange={(e) => onChange({ quorum: Math.max(0, Math.min(20, Math.trunc(Number(e.target.value)) || 0)) })} className="num h-8 w-16 text-center" />
              )}
            </div>
            <p className="mt-1.5 text-xs text-ink-3">{MODE_HELP[step.mode]}</p>
          </div>
          <Field label="Escalate if nobody acts within" hint="The escalation contact and owners are then added as approvers.">
            {(props) => (
              <Select {...props} value={step.escalate_after_hours} onChange={(e) => onChange({ escalate_after_hours: Number(e.target.value) })}>
                {escalationChoices.map((hours) => <option key={hours} value={hours}>{describeEscalation(hours)}{hours === DEFAULT_ESCALATION_HOURS ? " (standard)" : ""}</option>)}
              </Select>
            )}
          </Field>
        </div>
      </div>
    </li>
  );
}

/** Create or edit an approval policy, with a live plain-English reading of what it will do. */
export function PolicyForm({
  policy, subjectTypes, directory, names, onClose,
}: {
  policy: Policy | null; subjectTypes: string[]; directory: Directory; names: NameLookup; onClose: () => void;
}) {
  const queryClient = useQueryClient();
  const initial = useMemo(() => (policy ? policyToInput(policy) : null), [policy]);
  const [name, setName] = useState(initial?.name ?? "");
  const [subjectType, setSubjectType] = useState(initial?.subject_type ?? (subjectTypes.includes("journal") ? "journal" : subjectTypes[0] ?? "*"));
  const [priority, setPriority] = useState(String(initial?.priority ?? 100));
  const [min, setMin] = useState<number | null>(initial?.conditions.min_amount_minor ?? null);
  const [max, setMax] = useState<number | null>(initial?.conditions.max_amount_minor ?? null);
  const [steps, setSteps] = useState<StepDraft[]>(() => (initial ? initial.steps.map((s) => ({ ...s, quorum: Math.max(2, s.quorum), key: ++stepKey })) : [newStep()]));
  const [requireSod, setRequireSod] = useState(initial?.require_sod ?? true);
  const [active, setActive] = useState(initial?.active ?? true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Keep a type that exists on the policy but is no longer offered by the API selectable.
  const types = subjectTypes.includes(subjectType) || subjectType === "*" ? subjectTypes : [...subjectTypes, subjectType];
  const priorityNumber = /^\d+$/.test(priority.trim()) ? Number(priority) : NaN;
  const scoped = Boolean(initial?.conditions.entity_ids?.length || initial?.conditions.cost_center_ids?.length);

  const problem =
    name.trim().length === 0 ? "Give the policy a name"
      : !(priorityNumber >= 1 && priorityNumber <= 10_000) ? "Priority must be between 1 and 10,000"
        : min !== null && max !== null && min > max ? "The lower amount is above the upper amount"
          : steps.map((s, i) => (s.approvers.length === 0 ? `Choose who approves step ${i + 1}`
            : s.mode === "quorum" && (s.quorum < 2 || s.quorum > 20) ? `Step ${i + 1} needs between 2 and 20 approvals` : null)).find(Boolean) ?? null;

  const body: PolicyInput = {
    name: name.trim(),
    subject_type: subjectType,
    priority: Number.isFinite(priorityNumber) ? priorityNumber : 100,
    conditions: { ...(initial?.conditions ?? {}), min_amount_minor: min && min > 0 ? min : null, max_amount_minor: max },
    steps: steps.map((s) => normalizeStep(s)),
    require_sod: requireSod,
    active,
  };

  const update = (key: number, patch: Partial<StepDraft>) => setSteps((prev) => prev.map((s) => (s.key === key ? { ...s, ...patch } : s)));
  const move = (index: number, delta: -1 | 1) => setSteps((prev) => {
    const next = [...prev];
    const [moved] = next.splice(index, 1);
    if (moved) next.splice(index + delta, 0, moved);
    return next;
  });

  const save = async () => {
    setBusy(true);
    setError(null);
    try {
      if (policy) await api.put<Policy>(`/approval-policies/${policy.id}`, body);
      else await api.post<Policy>("/approval-policies", body);
      await queryClient.invalidateQueries({ queryKey: approvalKeys.policies });
      toast.success(policy ? "Policy updated" : "Policy created", {
        description: active ? "It applies to requests submitted from now on. Requests already in flight keep their route." : "It is saved but switched off.",
      });
      onClose();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog
      open
      onOpenChange={(open) => { if (!open && !busy) onClose(); }}
      size="lg"
      title={policy ? "Edit approval policy" : "New approval policy"}
      description="Say what the policy covers and who must approve, step by step. Saving asks for your authenticator code."
      footer={
        <>
          <p className="mr-auto min-w-0 truncate text-[13px] text-ink-3" aria-live="polite">{problem ?? ""}</p>
          <Button variant="ghost" disabled={busy} onClick={onClose}>Cancel</Button>
          <Button variant="primary" loading={busy} disabled={problem !== null} onClick={() => void save()}>{policy ? "Save changes" : "Create policy"}</Button>
        </>
      }
    >
      <div className="space-y-5">
        <Field label="Policy name">
          {(props) => <Input {...props} value={name} onChange={(e) => setName(e.target.value)} maxLength={160} autoFocus={!policy} placeholder="e.g. Large journals need finance and the owner" />}
        </Field>

        <div className="grid gap-4 sm:grid-cols-[minmax(0,1fr)_8rem]">
          <Field label="Applies to">
            {(props) => (
              <Select {...props} value={subjectType} onChange={(e) => setSubjectType(e.target.value)}>
                <option value="*">Everything that needs approval</option>
                {types.map((type) => <option key={type} value={type}>{subjectPlural(type)}</option>)}
              </Select>
            )}
          </Field>
          <Field label="Priority" hint="Lowest is checked first.">
            {(props) => <Input {...props} type="number" inputMode="numeric" min={1} max={10000} value={priority} onChange={(e) => setPriority(e.target.value)} className="num" />}
          </Field>
        </div>

        <fieldset>
          <legend className="text-[13px] font-medium text-ink-2">Amount range</legend>
          <div className="mt-1.5 grid gap-3 sm:grid-cols-2">
            <Field label="From" optional hint="Leave empty for no lower limit.">
              {(props) => <MoneyInput {...props} value={min} onValueChange={setMin} placeholder="No minimum" />}
            </Field>
            <Field label="Up to" optional hint="Leave empty for no upper limit." error={min !== null && max !== null && min > max ? "Must be at least the lower amount." : null}>
              {(props) => <MoneyInput {...props} value={max} onValueChange={setMax} placeholder="No maximum" />}
            </Field>
          </div>
          {scoped && <p className="mt-2 text-xs text-ink-3">This policy is also limited to specific entities or cost centres. That scope is kept as it is.</p>}
        </fieldset>

        <div>
          <div className="mb-2 flex items-end justify-between gap-3">
            <div>
              <h3 className="text-[13px] font-medium text-ink-2">Approval steps</h3>
              <p className="text-xs text-ink-3">Steps run in order. A rejection at any step ends the request.</p>
            </div>
          </div>
          <ol className="space-y-2.5">
            {steps.map((step, index) => (
              <StepEditor key={step.key} step={step} index={index} count={steps.length} directory={directory} names={names}
                onChange={(patch) => update(step.key, patch)} onMove={(delta) => move(index, delta)}
                onRemove={() => setSteps((prev) => prev.filter((s) => s.key !== step.key))} />
            ))}
          </ol>
          <Button variant="ghost" size="sm" className="mt-2" icon={<Plus className="h-3.5 w-3.5" />} disabled={steps.length >= MAX_STEPS} onClick={() => setSteps((prev) => [...prev, newStep()])}>
            Add a step
          </Button>
          {directory.members === null && !directory.membersLoading && (
            <p className="mt-1 text-xs text-ink-3">The member list is not available right now, so steps can name roles and relationships but not individual people.</p>
          )}
        </div>

        <div className="space-y-2.5">
          <label className="flex items-start gap-2.5 text-[13px] text-ink-2">
            <Checkbox checked={requireSod} onChange={(e) => setRequireSod(e.target.checked)} className="mt-0.5" />
            <span><span className="font-medium text-ink">Keep maker and checker separate.</span> The person who submits a request can never approve it, even if they hold an approving role.</span>
          </label>
          {!requireSod && (
            <Callout tone="warn" icon={<TriangleAlert className="h-4 w-4 text-warn" />} title="Submitters will be able to approve their own requests">
              Without this, one person can prepare and approve the same item. Auditors look for exactly this gap — leave it on unless you have a specific reason.
            </Callout>
          )}
          <label className="flex items-start gap-2.5 text-[13px] text-ink-2">
            <Checkbox checked={active} onChange={(e) => setActive(e.target.checked)} className="mt-0.5" />
            <span><span className="font-medium text-ink">Active.</span> Switched-off policies are kept but never matched.</span>
          </label>
        </div>

        <div className="rounded-[12px] border border-accent-line bg-accent-soft px-4 py-3" aria-live="polite">
          <p className="eyebrow flex items-center gap-1.5 text-accent"><Quote className="h-3 w-3" aria-hidden="true" /> In plain words</p>
          <p className="mt-1.5 text-[14px] leading-relaxed text-ink">{describePolicy(body, names)}</p>
          <p className="mt-1 text-xs leading-relaxed text-ink-2">
            {requireSod ? "Never the person who submitted it." : "The submitter may approve it themselves."}{" "}
            {steps.length === 1
              ? `If nobody acts within ${describeEscalation(steps[0]?.escalate_after_hours)}, it escalates.`
              : "Each step escalates if nobody acts in time."}
          </p>
        </div>

        {error && <Callout tone="neg" title="The policy was not saved">{error}</Callout>}
      </div>
    </Dialog>
  );
}
