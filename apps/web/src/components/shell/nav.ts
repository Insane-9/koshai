import {
  AlarmClock, Banknote, BookOpenText, Bot, Building2, CalendarCheck, ChartNoAxesCombined, CreditCard, FileSignature, FileText, HandCoins,
  Home, Inbox, Landmark, ListChecks, type LucideIcon, Network, Plug, ReceiptText, ScrollText, Settings, ShieldCheck, Users, Workflow, Fingerprint,
} from "lucide-react";

export interface NavItem {
  href: string;
  label: string;
  icon: LucideIcon;
  /** Any one of these permissions makes the item visible. Empty = everyone. */
  permissions: string[];
  badge?: "drafts" | "approvals" | "reminders";
  keywords?: string;
}

export interface NavGroup {
  label: string | null;
  items: NavItem[];
}

export const NAV: NavGroup[] = [
  {
    label: null,
    items: [
      { href: "/home", label: "Home", icon: Home, permissions: [], keywords: "dashboard overview cash runway" },
      { href: "/capture", label: "Capture", icon: Inbox, permissions: ["capture.read", "capture.create"], badge: "drafts", keywords: "voice whisper drafts receipts inbox" },
      { href: "/approvals", label: "Approvals", icon: ListChecks, permissions: ["approvals.read"], badge: "approvals", keywords: "approve reject maker checker" },
      { href: "/reminders", label: "Reminders", icon: AlarmClock, permissions: ["capture.create", "copilot.ask"], badge: "reminders", keywords: "remind later snooze alarm upload invoice" },
    ],
  },
  {
    label: "Books",
    items: [
      { href: "/ledger", label: "Journal", icon: BookOpenText, permissions: ["ledger.read"], keywords: "ledger entries vouchers" },
      { href: "/ledger/accounts", label: "Chart of accounts", icon: Landmark, permissions: ["ledger.read"], keywords: "coa accounts cost centres projects" },
      { href: "/reports", label: "Reports", icon: ChartNoAxesCombined, permissions: ["ledger.read"], keywords: "trial balance profit loss balance sheet cash flow budget forecast" },
      { href: "/ledger/close", label: "Periods & close", icon: CalendarCheck, permissions: ["ledger.read"], keywords: "fiscal year lock close fx revaluation" },
    ],
  },
  {
    label: "Money",
    items: [
      { href: "/payables", label: "Payables", icon: ReceiptText, permissions: ["commerce.read"], keywords: "bills vendors purchase orders tds" },
      { href: "/receivables", label: "Receivables", icon: FileText, permissions: ["commerce.read"], keywords: "invoices customers receipts aging" },
      { href: "/cards", label: "Cards", icon: CreditCard, permissions: ["commerce.read"], keywords: "credit card statements reconciliation subscriptions" },
    ],
  },
  {
    label: "People",
    items: [
      { href: "/payroll", label: "Payroll", icon: Banknote, permissions: ["payroll.read", "payroll.self"], keywords: "salary payslips pf esi pt tds gratuity" },
      { href: "/people", label: "Claims & advances", icon: HandCoins, permissions: ["payroll.read", "payroll.self"], keywords: "reimbursement expense claims salary advance" },
      { href: "/contracts", label: "Contracts", icon: FileSignature, permissions: ["payroll.read"], keywords: "offer letter e-sign nda employment" },
    ],
  },
  {
    label: "Advisor",
    items: [
      { href: "/copilot", label: "CA Copilot", icon: Bot, permissions: ["copilot.ask"], keywords: "ask ca questions tax gst tds advice" },
      { href: "/compliance", label: "Compliance", icon: ScrollText, permissions: ["copilot.ask", "payroll.read"], keywords: "calendar due dates red flags statutory rules simulator" },
    ],
  },
  {
    label: "Control",
    items: [
      { href: "/org", label: "Organisation", icon: Network, permissions: ["org.read"], keywords: "team members roles entities hierarchy policies delegation" },
      { href: "/audit", label: "Audit", icon: ShieldCheck, permissions: ["audit.read"], keywords: "audit log findings benford chain verify auditor" },
      { href: "/trust", label: "Trust & security", icon: Fingerprint, permissions: ["trust.read"], keywords: "sessions api keys incidents security" },
      { href: "/integrations", label: "Integrations", icon: Plug, permissions: ["connectors.read", "mail.read"], keywords: "connect account email mailbox gmail outlook microsoft google bank card upi stripe phonepe paytm tally zoho razorpay webhooks notion" },
      { href: "/workflows", label: "Workflows", icon: Workflow, permissions: ["platform.workflows.read"], keywords: "automation plugins rules" },
    ],
  },
];

export const SECONDARY: NavItem[] = [
  { href: "/settings", label: "Settings", icon: Settings, permissions: [], keywords: "profile password security theme" },
];

export const ENTITY_ICON = Building2;
export const MEMBERS_ICON = Users;

export function visibleNav(can: (permission: string) => boolean): NavGroup[] {
  return NAV.map((group) => ({
    ...group,
    items: group.items.filter((item) => item.permissions.length === 0 || item.permissions.some(can)),
  })).filter((group) => group.items.length > 0);
}

/** Longest matching nav href for the current path (so /ledger/accounts beats /ledger). */
export function activeHref(pathname: string): string | null {
  const all = [...NAV.flatMap((g) => g.items), ...SECONDARY].map((i) => i.href);
  const matches = all.filter((href) => pathname === href || pathname.startsWith(`${href}/`));
  return matches.sort((a, b) => b.length - a.length)[0] ?? null;
}
