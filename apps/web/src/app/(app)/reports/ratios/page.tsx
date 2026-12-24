import type { Metadata } from "next";
import { Suspense } from "react";
import { RatiosReport } from "@/components/reports/ratios";

export const metadata: Metadata = { title: "Ratios" };

export default function Page() {
  // The report reads its filters from the URL (useSearchParams), hence the Suspense boundary.
  return <Suspense><RatiosReport /></Suspense>;
}
