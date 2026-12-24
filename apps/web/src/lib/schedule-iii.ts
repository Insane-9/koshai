/**
 * Companies Act 2013, Schedule III (Division I) — the line items of a balance sheet and a
 * statement of profit and loss, in the order the Act prints them. Used only to order and
 * group heads on screen and to offer sensible choices when mapping an account; the mapping
 * itself is stored per account and regrouped by the API.
 */
import type { Account } from "@/lib/accounts";

export interface ScheduleGroup {
  label: string;
  heads: string[];
}

export const SCHEDULE_III_BALANCE_SHEET: { equity_and_liabilities: ScheduleGroup[]; assets: ScheduleGroup[] } = {
  equity_and_liabilities: [
    { label: "Shareholders' funds", heads: ["Share capital", "Reserves and surplus", "Money received against share warrants"] },
    { label: "Non-current liabilities", heads: ["Long-term borrowings", "Deferred tax liabilities (net)", "Other long-term liabilities", "Long-term provisions"] },
    { label: "Current liabilities", heads: ["Short-term borrowings", "Trade payables", "Other current liabilities", "Short-term provisions"] },
  ],
  assets: [
    {
      label: "Non-current assets",
      heads: ["Property, plant and equipment", "Intangible assets", "Capital work-in-progress", "Intangible assets under development",
        "Non-current investments", "Deferred tax assets (net)", "Long-term loans and advances", "Other non-current assets"],
    },
    {
      label: "Current assets",
      heads: ["Current investments", "Inventories", "Trade receivables", "Cash and cash equivalents", "Short-term loans and advances",
        "Current tax assets (net)", "Other current assets"],
    },
  ],
};

export const SCHEDULE_III_PROFIT_AND_LOSS: { income: string[]; expense: string[] } = {
  income: ["Revenue from operations", "Other income"],
  expense: ["Cost of materials consumed", "Purchases of stock-in-trade", "Changes in inventories", "Employee benefits expense",
    "Finance costs", "Depreciation and amortisation expense", "Other expenses"],
};

/** The heads an account of this type would normally be mapped to. */
export function scheduleHeadsFor(type: Account["type"]): string[] {
  const { equity_and_liabilities: el, assets } = SCHEDULE_III_BALANCE_SHEET;
  switch (type) {
    case "asset":
      return assets.flatMap((g) => g.heads);
    case "liability":
      return el.slice(1).flatMap((g) => g.heads);
    case "equity":
      return el[0]!.heads;
    case "income":
      return SCHEDULE_III_PROFIT_AND_LOSS.income;
    case "expense":
      return SCHEDULE_III_PROFIT_AND_LOSS.expense;
  }
}

/** The API's placeholder head for accounts that have no mapping. */
export const UNMAPPED_HEAD = "Unmapped";
