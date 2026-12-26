import {
  AlarmClock, Banknote, CalendarRange, BookOpenText, Bot, Building2, CalendarCheck, CircleHelp, ChartNoAxesCombined, CreditCard, FileSignature, FileText, HandCoins,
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
  /** Closed until opened, or until the current page is inside it. */
  folded?: boolean;
  items: NavItem[];
}

export const NAV: NavGroup[] = [
  {
    label: null,
    items: [
      { href: "/home", label: "Home", icon: Home, permissions: [], keywords: "dashboard overview cash runway" },
      { href: "/capture", label: "Tell Mira", icon: Inbox, permissions: ["capture.read", "capture.create"], badge: "drafts", keywords: "capture voice whisper drafts receipts inbox" },
      { href: "/cash-plan", label: "Cash plan", icon: CalendarRange, permissions: ["ledger.read"], keywords: "enough money run out short salaries cash next weeks" },
      { href: "/receivables", label: "Get paid", icon: FileText, permissions: ["commerce.read"], keywords: "receivables invoices customers receipts aging" },
      { href: "/payables", label: "Bills to pay", icon: ReceiptText, permissions: ["commerce.read"], keywords: "payables bills vendors purchase orders tds" },
      { href: "/payroll", label: "Salaries", icon: Banknote, permissions: ["payroll.read", "payroll.self"], keywords: "payroll salary payslips pf esi pt tds gratuity" },
      { href: "/approvals", label: "Approvals", icon: ListChecks, permissions: ["approvals.read"], badge: "approvals", keywords: "approve reject maker checker" },
      { href: "/reminders", label: "Reminders", icon: AlarmClock, permissions: ["capture.create", "copilot.ask"], badge: "reminders", keywords: "remind later snooze alarm upload invoice" },
    ],
  },
  {
    label: "Books",
    folded: true,
    items: [
      { href: "/ledger", label: "Journal", icon: BookOpenText, permissions: ["ledger.read"], keywords: "ledger entries vouchers" },
      { href: "/ledger/accounts", label: "Chart of accounts", icon: Landmark, permissions: ["ledger.read"], keywords: "coa accounts cost centres projects" },
      { href: "/reports", label: "Reports", icon: ChartNoAxesCombined, permissions: ["ledger.read"], keywords: "trial balance profit loss balance sheet cash flow budget forecast" },
      { href: "/cards", label: "Cards", icon: CreditCard, permissions: ["commerce.read"], keywords: "credit card statements reconciliation subscriptions" },
      { href: "/ledger/close", label: "Month end", icon: CalendarCheck, permissions: ["ledger.read"], keywords: "periods fiscal year lock close fx revaluation" },
    ],
  },
  {
    label: "Tax and papers",
    folded: true,
    items: [
      { href: "/compliance", label: "Due dates", icon: ScrollText, permissions: ["copilot.ask", "payroll.read"], keywords: "compliance calendar due dates red flags statutory rules simulator" },
      { href: "/copilot", label: "CA Copilot", icon: Bot, permissions: ["copilot.ask"], keywords: "ask ca questions tax gst tds advice" },
      { href: "/contracts", label: "Contracts", icon: FileSignature, permissions: ["payroll.read"], keywords: "offer letter e-sign nda employment" },
      { href: "/people", label: "Claims & advances", icon: HandCoins, permissions: ["payroll.read", "payroll.self"], keywords: "reimbursement expense claims salary advance" },
    ],
  },
  {
    label: "Team and control",
    folded: true,
    items: [
      { href: "/org", label: "Team", icon: Network, permissions: ["org.read"], keywords: "organisation team members roles entities hierarchy policies delegation" },
      { href: "/integrations", label: "Connect accounts", icon: Plug, permissions: ["connectors.read", "mail.read"], keywords: "integrations connect account email mailbox gmail outlook microsoft google bank card upi stripe phonepe paytm tally zoho razorpay webhooks notion" },
      { href: "/workflows", label: "Automatic rules", icon: Workflow, permissions: ["platform.workflows.read"], keywords: "workflows automation plugins rules" },
      { href: "/audit", label: "Audit", icon: ShieldCheck, permissions: ["audit.read"], keywords: "audit log findings benford chain verify auditor" },
      { href: "/trust", label: "Trust & security", icon: Fingerprint, permissions: ["trust.read"], keywords: "sessions api keys incidents security" },
    ],
  },
];

export const SECONDARY: NavItem[] = [
  { href: "/guide", label: "How to use KoshAI", icon: CircleHelp, permissions: [], keywords: "guide help docs manual tutorial" },
  { href: "/settings", label: "Settings", icon: Settings, permissions: [], keywords: "profile password security theme assistant cowork agent mcp" },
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
