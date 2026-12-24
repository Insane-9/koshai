import { BookOpenText, Gauge, type LucideIcon, Landmark, ListTree, Network, Scale, Target, Telescope, TrendingUp, Waves } from "lucide-react";

/**
 * Every report the hub lists and the in-report switcher links to.
 *
 * `kind` says which controls a report understands, so filters can be carried across when the
 * reader hops between statements: `period` reports read `period`/`from`/`to`, `as_of` reports
 * read `as_of`, and all of them read `entity`.
 */
export interface ReportDefinition {
  key: string;
  href: string;
  title: string;
  /** Short label for the switcher. */
  short: string;
  purpose: string;
  /** What the statement proves about itself, shown on the hub card with the live result. */
  proof?: string;
  /** For reports without a self-check: what makes this one worth opening. */
  note?: string;
  icon: LucideIcon;
  kind: "period" | "as_of";
}

export const STATEMENTS: ReportDefinition[] = [
  {
    key: "trial-balance", href: "/reports/trial-balance", title: "Trial balance", short: "Trial balance", icon: Scale, kind: "as_of",
    purpose: "Every account's closing debit or credit balance on a date — the starting point of any audit.",
    proof: "Total debits = total credits",
  },
  {
    key: "profit-loss", href: "/reports/profit-loss", title: "Profit & loss", short: "Profit & loss", icon: TrendingUp, kind: "period",
    purpose: "What you earned and spent over a period, from revenue down to net profit, with margins.",
    note: "Compare with the previous period or last year",
  },
  {
    key: "balance-sheet", href: "/reports/balance-sheet", title: "Balance sheet", short: "Balance sheet", icon: Landmark, kind: "as_of",
    purpose: "What the business owns and owes on a date, and what is left for its owners.",
    proof: "Assets = liabilities + equity",
  },
  {
    key: "cash-flow", href: "/reports/cash-flow", title: "Cash flow", short: "Cash flow", icon: Waves, kind: "period",
    purpose: "Where cash came from and where it went, split into operating, investing and financing.",
    proof: "Opening + net change = closing cash",
  },
  {
    key: "general-ledger", href: "/reports/general-ledger", title: "General ledger", short: "General ledger", icon: BookOpenText, kind: "period",
    purpose: "Every posting to one account with a running balance, each traceable to its sealed voucher.",
    note: "Opens the source voucher and its hash seal",
  },
  {
    key: "schedule-iii", href: "/reports/schedule-iii", title: "Schedule III view", short: "Schedule III", icon: ListTree, kind: "as_of",
    purpose: "The balance sheet regrouped under Companies Act 2013 line items, ready for your CA to finalise.",
    proof: "Assets = liabilities + equity",
  },
];

/**
 * Management reports (apps/api/koshai/modules/accounting). To add another, append a definition
 * here and create its route at `src/app/(app)/reports/<key>/page.tsx` on top of `ReportPage`.
 */
export const MANAGEMENT_REPORTS: ReportDefinition[] = [
  {
    key: "budget-vs-actual", href: "/reports/budget-vs-actual", title: "Budget vs actual", short: "Budget", icon: Target, kind: "period",
    purpose: "This month and the year so far against the budget, with every variance marked favourable or not.",
    note: "By account or by cost centre",
  },
  {
    key: "cost-centers", href: "/reports/cost-centers", title: "Cost centres", short: "Cost centres", icon: Network, kind: "period",
    purpose: "Income, cost and net result for every team and department, rolled up through the org tree.",
    note: "Ties back to the profit & loss",
  },
  {
    key: "ratios", href: "/reports/ratios", title: "Ratios", short: "Ratios", icon: Gauge, kind: "as_of",
    purpose: "Liquidity, leverage, margins and efficiency — each shown with its formula and the figures behind it.",
    note: "Every ratio is explainable",
  },
  {
    key: "forecast", href: "/reports/forecast", title: "Forecast & runway", short: "Forecast", icon: Telescope, kind: "as_of",
    purpose: "Burn, runway and a month-by-month projection from your recent actuals. A projection, not a promise.",
    note: "Assumptions listed in full",
  },
];

export const ALL_REPORTS: ReportDefinition[] = [...STATEMENTS, ...MANAGEMENT_REPORTS];
