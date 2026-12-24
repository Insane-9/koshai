import type { Metadata } from "next";
import { Suspense } from "react";
import { ChartOfAccounts } from "@/components/accounts/chart-of-accounts";

export const metadata: Metadata = { title: "Chart of accounts" };

export default function ChartOfAccountsPage() {
  // The screen keeps its tab and search in the URL (useSearchParams), hence the Suspense boundary.
  return <Suspense><ChartOfAccounts /></Suspense>;
}
