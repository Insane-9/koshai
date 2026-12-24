import type { Metadata } from "next";
import { Suspense } from "react";
import { ProfitLossReport } from "@/components/reports/profit-loss";

export const metadata: Metadata = { title: "Profit & loss" };

export default function Page() {
  // The statement reads its filters from the URL (useSearchParams), hence the Suspense boundary.
  return <Suspense><ProfitLossReport /></Suspense>;
}
