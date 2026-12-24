/**
 * The permission catalogue as the browser needs it: keys, descriptions and module labels for
 * pickers and explanations. Mirrors `apps/api/koshai/core/permissions.py` — the API remains the
 * authority (it rejects unknown or over-broad grants); keep the two in step when a module adds
 * permissions.
 */

export interface PermissionDef {
  key: string;
  description: string;
}

export interface PermissionModule {
  module: string;
  label: string;
  permissions: PermissionDef[];
}

export const PERMISSION_MODULES: PermissionModule[] = [
  {
    module: "org", label: "Workspace & organisation",
    permissions: [
      { key: "org.read", description: "View workspace, entities and org structure" },
      { key: "org.manage", description: "Edit workspace settings, entities, org tree and positions" },
      { key: "org.members.manage", description: "Invite, suspend and change roles of members" },
      { key: "org.roles.manage", description: "Create and edit custom roles" },
      { key: "org.policies.manage", description: "Create and edit approval policies and delegations" },
    ],
  },
  {
    module: "approvals", label: "Approvals",
    permissions: [
      { key: "approvals.read", description: "View approval requests" },
      { key: "approvals.decide", description: "Approve or reject requests routed to you" },
      { key: "approvals.delegate", description: "Delegate your own approval authority" },
    ],
  },
  {
    module: "ledger", label: "Ledger & reports",
    permissions: [
      { key: "ledger.read", description: "View accounts, journals and reports" },
      { key: "ledger.journal.create", description: "Propose journal entries" },
      { key: "ledger.journal.reverse", description: "Propose reversals of posted entries" },
      { key: "ledger.accounts.manage", description: "Maintain the chart of accounts and dimensions" },
      { key: "ledger.periods.manage", description: "Close, lock and request re-opening of fiscal periods" },
      { key: "ledger.budgets.manage", description: "Maintain budgets and forecasts" },
      { key: "ledger.export", description: "Export ledgers and reports" },
    ],
  },
  {
    module: "capture", label: "Capture",
    permissions: [
      { key: "capture.create", description: "Capture by voice, text, photo or document" },
      { key: "capture.read", description: "View capture drafts" },
      { key: "capture.review", description: "Confirm, edit or discard capture drafts" },
    ],
  },
  {
    module: "commerce", label: "Payables, receivables & cards",
    permissions: [
      { key: "commerce.read", description: "View vendors, customers, bills, invoices, orders and cards" },
      { key: "commerce.vendors.manage", description: "Create and edit vendors and customers" },
      { key: "commerce.vendors.bank", description: "Request changes to vendor bank details" },
      { key: "commerce.bills.manage", description: "Create and edit bills and purchase orders" },
      { key: "commerce.invoices.manage", description: "Create and edit invoices, credit and debit notes" },
      { key: "commerce.payments.manage", description: "Record payments, receipts and allocations" },
      { key: "commerce.cards.manage", description: "Manage cards, statements and reconciliation" },
    ],
  },
  {
    module: "payroll", label: "Payroll & people",
    permissions: [
      { key: "payroll.read", description: "View payroll runs, structures and statutory rules" },
      { key: "payroll.employees.manage", description: "Create and edit employees and salary structures" },
      { key: "payroll.pii.read", description: "Reveal decrypted employee identifiers and bank details" },
      { key: "payroll.run.manage", description: "Prepare and compute payroll runs" },
      { key: "payroll.advances.manage", description: "Manage salary advances" },
      { key: "payroll.contracts.manage", description: "Generate contracts and request signatures" },
      { key: "payroll.claims.manage", description: "Review and settle expense claims" },
      { key: "payroll.rules.manage", description: "Curate statutory rules and mark them verified" },
      { key: "payroll.self", description: "Own payslips, claims and advance requests" },
    ],
  },
  {
    module: "copilot", label: "Personal CA copilot",
    permissions: [
      { key: "copilot.ask", description: "Ask the Personal CA copilot" },
      { key: "copilot.brief", description: "Generate CA review briefs and run pre-audit scans" },
      { key: "copilot.corpus.manage", description: "Curate the regulatory corpus and verification status" },
    ],
  },
  {
    module: "mail", label: "Email intelligence",
    permissions: [
      { key: "mail.read", description: "View captured financial email metadata" },
      { key: "mail.manage", description: "Connect mailboxes and manage the privacy gate" },
    ],
  },
  {
    module: "connectors", label: "Connectors",
    permissions: [
      { key: "connectors.read", description: "View connectors, webhooks and sync runs" },
      { key: "connectors.manage", description: "Configure connectors, webhooks, imports and exports" },
    ],
  },
  {
    module: "audit", label: "Audit",
    permissions: [
      { key: "audit.read", description: "View audit findings, audit log and chain verification" },
      { key: "audit.manage", description: "Run audits, resolve findings and manage auditor access" },
    ],
  },
  {
    module: "trust", label: "Trust & security",
    permissions: [
      { key: "trust.read", description: "View sessions, API keys, access logs and security events" },
      { key: "trust.manage", description: "Revoke sessions, manage API keys and incidents" },
    ],
  },
  {
    module: "platform", label: "Workflows & plugins",
    permissions: [
      { key: "platform.workflows.read", description: "View workflows and runs" },
      { key: "platform.workflows.manage", description: "Create, enable and run workflows" },
      { key: "platform.plugins.manage", description: "Install and configure plugins and MCP access" },
    ],
  },
];

export const PERMISSION_DESCRIPTIONS: Record<string, string> = Object.fromEntries(
  PERMISSION_MODULES.flatMap((m) => m.permissions.map((p) => [p.key, p.description])),
);

/** Scopes the API refuses to put on an API key: security and membership administration. */
const API_KEY_FORBIDDEN_PREFIXES = ["trust.", "org.members", "org.roles"];

export function isApiKeyScope(permission: string): boolean {
  return !API_KEY_FORBIDDEN_PREFIXES.some((prefix) => permission.startsWith(prefix));
}

/** The catalogue minus what machine credentials may never hold. */
export const API_KEY_SCOPE_MODULES: PermissionModule[] = PERMISSION_MODULES
  .map((m) => ({ ...m, permissions: m.permissions.filter((p) => isApiKeyScope(p.key)) }))
  .filter((m) => m.permissions.length > 0);

export interface SystemRole {
  key: string;
  name: string;
  description: string;
}

export const SYSTEM_ROLES: SystemRole[] = [
  { key: "owner", name: "Owner", description: "Full control of the workspace, including members, policies and security." },
  { key: "admin", name: "Admin", description: "Runs the workspace day to day. Cannot remove the owner." },
  { key: "finance_manager", name: "Finance manager", description: "Owns the books: approves, closes periods, runs payroll." },
  { key: "accountant", name: "Accountant", description: "Prepares entries, bills, invoices and payroll. Does not approve their own work." },
  { key: "approver", name: "Approver", description: "A manager who approves spend routed to them and sees their team's numbers." },
  { key: "employee", name: "Employee", description: "Captures expenses and sees their own payslips, claims and advances." },
  { key: "auditor", name: "External auditor", description: "Time-boxed, read-only access. Enforced by a read-only database role, not just the API." },
];

export const SYSTEM_ROLE_NAMES: Record<string, string> = Object.fromEntries(SYSTEM_ROLES.map((r) => [r.key, r.name]));
