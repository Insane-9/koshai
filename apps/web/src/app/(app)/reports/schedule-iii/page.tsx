import type { Metadata } from "next";
import { Suspense } from "react";
import { ScheduleIIIReport } from "@/components/reports/schedule-iii";

export const metadata: Metadata = { title: "Schedule III view" };

export default function Page() {
  // The statement reads its filters from the URL (useSearchParams), hence the Suspense boundary.
  return <Suspense><ScheduleIIIReport /></Suspense>;
}
