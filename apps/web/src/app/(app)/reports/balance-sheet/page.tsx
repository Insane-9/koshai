import type { Metadata } from "next";
import { Suspense } from "react";
import { BalanceSheetReport } from "@/components/reports/balance-sheet";

export const metadata: Metadata = { title: "Balance sheet" };

export default function Page() {
  // The statement reads its filters from the URL (useSearchParams), hence the Suspense boundary.
  return <Suspense><BalanceSheetReport /></Suspense>;
}
