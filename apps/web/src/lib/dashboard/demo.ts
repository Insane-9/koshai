import type { WidgetInfo } from "./spec";

/** The dashboard visitors rearrange on the front page. Every suggestion below is run in the tests. */
export const DEMO_WIDGETS: WidgetInfo[] = [
  { id: "cash", title: "Cash in the bank", aliases: ["cash", "bank", "balance", "cash balance"], size: "quarter" },
  { id: "spend", title: "Spent this month", aliases: ["spend", "spending", "spent", "kharcha"], size: "quarter" },
  { id: "late", title: "Late to pay you", aliases: ["late customers", "late payments", "who owes me", "owed", "dues", "udhaar"], size: "quarter" },
  { id: "tax", title: "Tax to pay", aliases: ["tax", "taxes", "gst"], size: "quarter" },
  { id: "chart", title: "Money in, money out", aliases: ["chart", "graph", "cash flow", "trend"], size: "wide", minSize: "half", views: ["bars", "lines", "table"] },
  { id: "expenses", title: "Where the money went", aliases: ["expenses", "top expenses", "costs"], size: "third", minSize: "third" },
];

export const DEMO_TRIES = ["Put tax first", "Show the chart as lines", "Hide spending", "Chart ko upar karo", "Highlight tax", "Undo"];
