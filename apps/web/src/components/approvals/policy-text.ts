import { inr } from "@/lib/format";
import { SYSTEM_ROLE_NAMES } from "@/lib/permission-catalogue";
import { DEFAULT_ESCALATION_HOURS, subjectPlural, type ApproverSpec, type PolicyConditions, type StepSpec } from "./types";

/** Names the sentence builder needs: role key -> role, user id -> person. */
export interface NameLookup {
  roleName: (key: string) => { name: string; isSystem: boolean } | null;
  memberName: (userId: string) => string | null;
}

export const SYSTEM_ONLY_LOOKUP: NameLookup = {
  roleName: (key) => (SYSTEM_ROLE_NAMES[key] ? { name: SYSTEM_ROLE_NAMES[key], isSystem: true } : null),
  memberName: () => null,
};

function join(items: string[], word: "or" | "and"): string {
  if (items.length <= 1) return items[0] ?? "";
  if (items.length === 2) return `${items[0]} ${word} ${items[1]}`;
  return `${items.slice(0, -1).join(", ")} ${word} ${items[items.length - 1]}`;
}

function plural(noun: string): string {
  return /(s|x|ch|sh)$/.test(noun) ? `${noun}es` : `${noun}s`;
}

type Form = "any" | "every" | "group";

/** One approver in a sentence: "any finance manager", "every admin", "the finance managers", "Asha Verma". */
function approverPhrase(approver: ApproverSpec, form: Form, names: NameLookup): string {
  switch (approver.type) {
    case "role": {
      const role = approver.ref ? names.roleName(approver.ref) : null;
      if (role?.isSystem) {
        const noun = role.name.toLowerCase();
        return form === "any" ? `any ${noun}` : form === "every" ? `every ${noun}` : `the ${plural(noun)}`;
      }
      const label = `“${role?.name ?? approver.ref ?? "unknown"}” role`;
      return form === "any" ? `anyone with the ${label}` : form === "every" ? `everyone with the ${label}` : `people with the ${label}`;
    }
    case "user":
      return (approver.ref && names.memberName(approver.ref)) || "a named member";
    case "position":
      return "the holder of a named position";
    case "manager_of_submitter":
      return "the submitter’s manager";
    case "cost_center_owner":
      return "the cost-centre owner";
    case "any_approver":
      return form === "every" ? "every other approver" : form === "group" ? "the other approvers" : "any other approver";
    default:
      return "an approver";
  }
}

/** Label for an approver chip: "Finance manager", "Asha Verma", "Submitter’s manager". */
export function approverLabel(approver: ApproverSpec, names: NameLookup): string {
  switch (approver.type) {
    case "role":
      return (approver.ref && names.roleName(approver.ref)?.name) || approver.ref || "Unknown role";
    case "user":
      return (approver.ref && names.memberName(approver.ref)) || "A member";
    case "position":
      return "A position";
    case "manager_of_submitter":
      return "Submitter’s manager";
    case "cost_center_owner":
      return "Cost-centre owner";
    case "any_approver":
      return "Any other approver";
    default:
      return "Approver";
  }
}

/** "any 2 of the finance managers and the admins", "any owner", "every admin and the submitter’s manager". */
export function describeStep(step: Partial<StepSpec>, names: NameLookup): string {
  const approvers = step.approvers ?? [];
  if (approvers.length === 0) return "nobody yet";
  const mode = step.mode ?? "any";
  if (mode === "all") return join(approvers.map((a) => approverPhrase(a, "every", names)), "and");
  if (mode === "quorum") {
    const quorum = Math.max(2, step.quorum ?? 2);
    const only = approvers[0];
    if (approvers.length === 1 && only?.type === "role") {
      const role = only.ref ? names.roleName(only.ref) : null;
      if (role?.isSystem) return `any ${quorum} ${plural(role.name.toLowerCase())}`;
    }
    return `any ${quorum} of ${join(approvers.map((a) => approverPhrase(a, "group", names)), "and")}`;
  }
  return join(approvers.map((a) => approverPhrase(a, "any", names)), "or");
}

/** "of ₹1,00,000 or more", "up to ₹50,000", "between ₹10,000 and ₹1,00,000", "" (any amount). */
export function describeAmountBand(conditions: PolicyConditions | null | undefined): string {
  const min = conditions?.min_amount_minor ?? null;
  const max = conditions?.max_amount_minor ?? null;
  const fmt = (minor: number) => inr(minor, { paise: "auto" });
  if (min !== null && min > 0 && max !== null) return `between ${fmt(min)} and ${fmt(max)}`;
  if (min !== null && min > 0) return `of ${fmt(min)} or more`;
  if (max !== null) return `up to ${fmt(max)}`;
  return "";
}

/** Short band for table cells: "₹1,00,000 and above", "Up to ₹50,000", "Any amount". */
export function amountBandLabel(conditions: PolicyConditions | null | undefined): string {
  const min = conditions?.min_amount_minor ?? null;
  const max = conditions?.max_amount_minor ?? null;
  const fmt = (minor: number) => inr(minor, { paise: "auto" });
  if (min !== null && min > 0 && max !== null) return `${fmt(min)} – ${fmt(max)}`;
  if (min !== null && min > 0) return `${fmt(min)} and above`;
  if (max !== null) return `Up to ${fmt(max)}`;
  return "Any amount";
}

/**
 * The whole policy as one sentence a founder can check at a glance:
 * "Journal entries of ₹1,00,000 or more: any 2 finance managers, then any owner."
 */
export function describePolicy(
  policy: { subject_type: string; conditions?: PolicyConditions | null; steps: Partial<StepSpec>[] },
  names: NameLookup,
): string {
  const band = describeAmountBand(policy.conditions);
  const subject = policy.subject_type === "*" ? (band ? "Anything" : "Everything") : subjectPlural(policy.subject_type);
  const scoped = Boolean(policy.conditions?.entity_ids?.length || policy.conditions?.cost_center_ids?.length);
  const head = [subject, band, scoped ? "(selected entities or cost centres)" : ""].filter(Boolean).join(" ");
  const steps = policy.steps.map((step) => describeStep(step, names));
  if (steps.length === 0) return `${head}: add a step to say who approves.`;
  return `${head}: ${steps.join(", then ")}.`;
}

/** An escalation timeout in words: "4 hours", "2 days". */
export function describeEscalation(hours: number | undefined): string {
  const h = hours ?? DEFAULT_ESCALATION_HOURS;
  if (h % 24 === 0 && h >= 48) return `${h / 24} days`;
  return h === 1 ? "1 hour" : `${h} hours`;
}
