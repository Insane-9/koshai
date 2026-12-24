import type { Account } from "@/lib/accounts";
import { titleCase } from "@/lib/format";

/** Human names for the API's subtype keys. Unknown keys fall back to title case. */
const SUBTYPE_LABEL: Record<string, string> = {
  cash: "Cash", bank: "Bank", receivable: "Receivables", tax_asset: "Tax assets", prepaid: "Prepaid expenses", advance: "Advances",
  deposit: "Deposits", inventory: "Inventory", fixed_asset: "Fixed assets", intangible: "Intangible assets",
  other_current_asset: "Other current assets", suspense: "Suspense",
  payable: "Payables", card: "Credit cards", tax_payable: "Taxes payable", statutory_payable: "Statutory dues",
  payroll_payable: "Payroll payable", provision_long: "Long-term provisions", customer_advance: "Customer advances",
  deferred_revenue: "Deferred revenue", accrual: "Accruals", loan_long: "Long-term loans", director_loan: "Director loans",
  capital: "Capital", reserves: "Reserves", retained_earnings: "Retained earnings", drawings: "Drawings",
  revenue: "Revenue", other_income: "Other income",
  cogs: "Cost of revenue", payroll: "People", opex: "Operating expenses", depreciation: "Depreciation", interest: "Finance costs",
  fx: "Foreign exchange", other_expense: "Other expenses",
};
export const subtypeLabel = (subtype: string): string => SUBTYPE_LABEL[subtype] ?? titleCase(subtype);

export const TYPE_SINGULAR: Record<Account["type"], string> = {
  asset: "Asset", liability: "Liability", equity: "Equity", income: "Income", expense: "Expense",
};

/** What choosing a subtype changes downstream, shown as the field's hint. */
export const SUBTYPE_EFFECT: Record<Account["type"], string> = {
  asset: "Decides whether it is reported as a current or non-current asset.",
  liability: "Decides whether it is reported as a current or non-current liability.",
  equity: "Groups the account within equity.",
  income: "Decides whether it counts as revenue or as other income on the P&L.",
  expense: "Decides the P&L section it falls under — and so gross profit, EBITDA and operating profit.",
};

export const CASH_FLOW_CATEGORIES = [
  { value: "operating", label: "Operating", hint: "Day-to-day trading: customers, suppliers, salaries, taxes." },
  { value: "investing", label: "Investing", hint: "Buying or selling long-term assets and investments." },
  { value: "financing", label: "Financing", hint: "Money from or to owners and lenders." },
] as const;
export type CashFlowCategory = (typeof CASH_FLOW_CATEGORIES)[number]["value"];

const INVESTING = new Set(["fixed_asset", "intangible", "deposit"]);
const FINANCING = new Set(["loan_long", "director_loan", "capital", "reserves", "drawings"]);
/** A sensible starting category for a new account; the user can change it. */
export function defaultCashFlowCategory(subtype: string): CashFlowCategory {
  return INVESTING.has(subtype) ? "investing" : FINANCING.has(subtype) ? "financing" : "operating";
}

export const ACCOUNT_CODE = /^[0-9A-Za-z][0-9A-Za-z.-]{0,19}$/;
export const DIMENSION_CODE = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,39}$/;

/**
 * The next unused numeric code after the highest one of this type — "1530" after "1520".
 * Null when the type has no purely numeric codes to continue from.
 */
export function suggestCode(accounts: Account[], type: Account["type"]): string | null {
  const taken = new Set(accounts.map((a) => a.code));
  const numeric = accounts.filter((a) => a.type === type && /^[1-9]\d{0,8}$/.test(a.code)).map((a) => Number(a.code));
  if (numeric.length === 0) return null;
  let next = Math.max(...numeric) + 10;
  next -= next % 10;
  while (taken.has(String(next))) next += 10;
  return String(next);
}

export interface Dimension {
  id: string; kind: "project" | "sku" | "job"; code: string; name: string; standard_cost_minor: number | null;
  status: "active" | "archived"; created_at: string;
}
export const DIMENSION_KINDS = [
  { value: "project", label: "Project", plural: "Projects", hint: "A client engagement or internal initiative." },
  { value: "sku", label: "SKU", plural: "SKUs", hint: "A product or plan you sell." },
  { value: "job", label: "Job", plural: "Jobs", hint: "A work order or production batch." },
] as const;
