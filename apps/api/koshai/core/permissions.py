"""Permission catalogue and system roles.

Permissions are flat ``<module>.<resource>.<verb>`` strings checked by
``require(...)`` in :mod:`koshai.core.deps`. ``*`` grants everything (owner only);
``<module>.*`` grants a whole module.

Adding a module: declare its permissions in ``PERMISSIONS`` and decide which system
roles get them in ``SYSTEM_ROLES``. ``koshai migrate`` pushes the result to every
tenant (``app.sync_system_roles``), so a deploy never leaves roles stale.

Segregation of duties is *not* expressed here. Holding ``approvals.decide`` lets a
person approve in general; whether they may approve *this* item (maker ≠ checker,
amount limits, entity scope) is decided by the approval engine at decision time.
"""

from __future__ import annotations

from typing import Any

PERMISSIONS: dict[str, str] = {
    # --- workspace / org -----------------------------------------------------------
    "org.read": "View workspace, entities and org structure",
    "org.manage": "Edit workspace settings, entities, org tree and positions",
    "org.members.manage": "Invite, suspend and change roles of members",
    "org.roles.manage": "Create and edit custom roles",
    "org.policies.manage": "Create and edit approval policies and delegations",
    # --- approvals -----------------------------------------------------------------
    "approvals.read": "View approval requests",
    "approvals.decide": "Approve or reject requests routed to you",
    "approvals.delegate": "Delegate your own approval authority",
    # --- ledger --------------------------------------------------------------------
    "ledger.read": "View accounts, journals and reports",
    "ledger.journal.create": "Propose journal entries",
    "ledger.journal.reverse": "Propose reversals of posted entries",
    "ledger.accounts.manage": "Maintain the chart of accounts and dimensions",
    "ledger.periods.manage": "Close, lock and request re-opening of fiscal periods",
    "ledger.budgets.manage": "Maintain budgets and forecasts",
    "ledger.export": "Export ledgers and reports",
    # --- capture -------------------------------------------------------------------
    "capture.create": "Capture by voice, text, photo or document",
    "capture.read": "View capture drafts",
    "capture.review": "Confirm, edit or discard capture drafts",
    # --- payables / receivables / cards -----------------------------------------------
    "commerce.read": "View vendors, customers, bills, invoices, orders and cards",
    "commerce.vendors.manage": "Create and edit vendors and customers",
    "commerce.vendors.bank": "Request changes to vendor bank details",
    "commerce.bills.manage": "Create and edit bills and purchase orders",
    "commerce.invoices.manage": "Create and edit invoices, credit and debit notes",
    "commerce.payments.manage": "Record payments, receipts and allocations",
    "commerce.cards.manage": "Manage cards, statements and reconciliation",
    # --- payroll -------------------------------------------------------------------
    "payroll.read": "View payroll runs, structures and statutory rules",
    "payroll.employees.manage": "Create and edit employees and salary structures",
    "payroll.pii.read": "Reveal decrypted employee identifiers and bank details",
    "payroll.run.manage": "Prepare and compute payroll runs",
    "payroll.advances.manage": "Manage salary advances",
    "payroll.contracts.manage": "Generate contracts and request signatures",
    "payroll.claims.manage": "Review and settle expense claims",
    "payroll.rules.manage": "Curate statutory rules and mark them verified",
    "payroll.self": "Own payslips, claims and advance requests",
    # --- copilot -------------------------------------------------------------------
    "copilot.ask": "Ask the Personal CA copilot",
    "copilot.brief": "Generate CA review briefs and run pre-audit scans",
    "copilot.corpus.manage": "Curate the regulatory corpus and verification status",
    # --- mail & connectors -------------------------------------------------------------
    "mail.read": "View captured financial email metadata",
    "mail.manage": "Connect mailboxes and manage the privacy gate",
    "connectors.read": "View connectors, webhooks and sync runs",
    "connectors.manage": "Configure connectors, webhooks, imports and exports",
    # --- audit / trust -----------------------------------------------------------------
    "audit.read": "View audit findings, audit log and chain verification",
    "audit.manage": "Run audits, resolve findings and manage auditor access",
    "trust.read": "View sessions, API keys, access logs and security events",
    "trust.manage": "Revoke sessions, manage API keys and incidents",
    # --- platform ----------------------------------------------------------------------
    "platform.workflows.read": "View workflows and runs",
    "platform.workflows.manage": "Create, enable and run workflows",
    "platform.plugins.manage": "Install and configure plugins and MCP access",
}


def _all(prefixes: list[str]) -> list[str]:
    return sorted(p for p in PERMISSIONS if any(p == x or p.startswith(x) for x in prefixes))


_READ_ALL = sorted(p for p in PERMISSIONS if p.endswith(".read"))

SYSTEM_ROLES: list[dict[str, Any]] = [
    {
        "key": "owner",
        "name": "Owner",
        "description": "Full control of the workspace, including members, policies and security.",
        "permissions": ["*"],
    },
    {
        "key": "admin",
        "name": "Admin",
        "description": "Runs the workspace day to day. Cannot remove the owner.",
        "permissions": sorted(PERMISSIONS.keys()),
    },
    {
        "key": "finance_manager",
        "name": "Finance manager",
        "description": "Owns the books: approves, closes periods, runs payroll.",
        "permissions": sorted(
            set(
                _all(["ledger.", "capture.", "commerce.", "payroll.", "copilot.", "approvals.", "mail.", "connectors."])
                + ["org.read", "audit.read", "trust.read", "platform.workflows.read", "platform.workflows.manage"]
            )
            - {"payroll.rules.manage", "copilot.corpus.manage"}
        ),
    },
    {
        "key": "accountant",
        "name": "Accountant",
        "description": "Prepares entries, bills, invoices and payroll. Does not approve their own work.",
        "permissions": sorted(
            {
                "org.read", "approvals.read",
                "ledger.read", "ledger.journal.create", "ledger.journal.reverse", "ledger.export",
                "capture.create", "capture.read", "capture.review",
                "commerce.read", "commerce.vendors.manage", "commerce.vendors.bank", "commerce.bills.manage",
                "commerce.invoices.manage", "commerce.payments.manage", "commerce.cards.manage",
                "payroll.read", "payroll.employees.manage", "payroll.run.manage", "payroll.claims.manage",
                "payroll.self", "copilot.ask", "copilot.brief", "mail.read", "connectors.read",
                "platform.workflows.read",
            }
        ),
    },
    {
        "key": "approver",
        "name": "Approver",
        "description": "A manager who approves spend routed to them and sees their team's numbers.",
        "permissions": sorted(
            {
                "org.read", "approvals.read", "approvals.decide", "approvals.delegate",
                "ledger.read", "capture.create", "capture.read", "commerce.read", "payroll.self", "copilot.ask",
            }
        ),
    },
    {
        "key": "employee",
        "name": "Employee",
        "description": "Captures expenses and sees their own payslips, claims and advances.",
        "permissions": ["capture.create", "payroll.self"],
    },
    {
        "key": "auditor",
        "name": "External auditor",
        "description": "Time-boxed, read-only access. Enforced by a read-only database role, not just the API.",
        "permissions": sorted(set(_READ_ALL) - {"trust.read", "mail.read", "connectors.read"} | {"ledger.export"}),
    },
]

AUDITOR_ROLE_KEY = "auditor"


def system_roles_payload() -> list[dict[str, Any]]:
    return SYSTEM_ROLES


def has_permission(granted: frozenset[str] | set[str], needed: str) -> bool:
    if "*" in granted or needed in granted:
        return True
    module = needed.split(".", 1)[0]
    return f"{module}.*" in granted


def validate_catalogue() -> None:
    for role in SYSTEM_ROLES:
        for perm in role["permissions"]:
            if perm != "*" and perm not in PERMISSIONS:
                raise RuntimeError(f"role {role['key']} references unknown permission {perm}")


validate_catalogue()
