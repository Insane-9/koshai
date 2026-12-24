import type { Metadata } from "next";
import { Suspense } from "react";
import { CashFlowReport } from "@/components/reports/cash-flow";

export const metadata: Metadata = { title: "Cash flow" };

export default function Page() {
  // The statement reads its filters from the URL (useSearchParams), hence the Suspense boundary.
  return <Suspense><CashFlowReport /></Suspense>;
}
