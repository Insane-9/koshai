import type { Metadata } from "next";
import { Suspense } from "react";
import { BudgetVsActualReport } from "@/components/reports/budget-vs-actual";

export const metadata: Metadata = { title: "Budget vs actual" };

export default function Page() {
  // The report reads its filters from the URL (useSearchParams), hence the Suspense boundary.
  return <Suspense><BudgetVsActualReport /></Suspense>;
}
