import type { Metadata } from "next";
import { Suspense } from "react";
import { TrialBalanceReport } from "@/components/reports/trial-balance";

export const metadata: Metadata = { title: "Trial balance" };

export default function Page() {
  // The statement reads its filters from the URL (useSearchParams), hence the Suspense boundary.
  return <Suspense><TrialBalanceReport /></Suspense>;
}
