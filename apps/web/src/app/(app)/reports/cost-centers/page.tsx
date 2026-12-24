import type { Metadata } from "next";
import { Suspense } from "react";
import { CostCentersReport } from "@/components/reports/cost-centers";

export const metadata: Metadata = { title: "Cost centres" };

export default function Page() {
  // The report reads its filters from the URL (useSearchParams), hence the Suspense boundary.
  return <Suspense><CostCentersReport /></Suspense>;
}
