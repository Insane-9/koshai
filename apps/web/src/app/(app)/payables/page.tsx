"use client";

import { Suspense } from "react";
import { BillsTab } from "@/components/commerce/bills";
import { PartiesTab } from "@/components/commerce/parties";
import { PaymentsTab } from "@/components/commerce/payments";
import { AgingView } from "@/components/commerce/shared";
import { TabbedPage, WorkingCapitalStrip } from "@/components/commerce/tabbed-page";

function Payables() {
  return (
    <TabbedPage title="Bills to pay" description="Vendor bills with GST and TDS worked out, duplicate and bank-change checks, approvals and payouts."
      strip={<WorkingCapitalStrip side="ap" />}
      tabs={[
        { value: "bills", label: "Bills", render: () => <BillsTab /> },
        { value: "vendors", label: "Vendors", render: () => <PartiesTab kind="vendor" /> },
        { value: "payments", label: "Payments", render: () => <PaymentsTab direction="outbound" /> },
        { value: "aging", label: "Aging", render: () => <AgingView side="ap" /> },
      ]} />
  );
}

export default function PayablesPage() {
  return <Suspense><Payables /></Suspense>;
}
