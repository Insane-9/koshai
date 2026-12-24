import type { Metadata } from "next";
import { Suspense } from "react";
import { ForecastReport } from "@/components/reports/forecast";

export const metadata: Metadata = { title: "Forecast & runway" };

export default function Page() {
  // The report reads its filters from the URL (useSearchParams), hence the Suspense boundary.
  return <Suspense><ForecastReport /></Suspense>;
}
