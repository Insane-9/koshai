import type { Metadata } from "next";
import { Suspense } from "react";
import { GeneralLedgerReport } from "@/components/reports/general-ledger";

export const metadata: Metadata = { title: "General ledger" };

export default function Page() {
  // The statement reads its filters from the URL (useSearchParams), hence the Suspense boundary.
  return <Suspense><GeneralLedgerReport /></Suspense>;
}
