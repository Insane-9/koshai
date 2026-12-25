"use client";

import { Suspense } from "react";
import { InvoicesTab } from "@/components/commerce/invoices";
import { PartiesTab } from "@/components/commerce/parties";
import { PaymentsTab } from "@/components/commerce/payments";
import { PromisesTab } from "@/components/commerce/promises";
import { AgingView } from "@/components/commerce/shared";
import { TabbedPage, WorkingCapitalStrip } from "@/components/commerce/tabbed-page";

function Receivables() {
  return (
    <TabbedPage title="Get paid" description="GST invoices, credit notes, receipts with the customer's TDS, and who owes you what."
      strip={<WorkingCapitalStrip side="ar" />}
      tabs={[
        { value: "invoices", label: "Invoices", render: () => <InvoicesTab /> },
        { value: "customers", label: "Customers", render: () => <PartiesTab kind="customer" /> },
        { value: "receipts", label: "Receipts", render: () => <PaymentsTab direction="inbound" /> },
        { value: "promises", label: "Promises", render: () => <PromisesTab /> },
        { value: "aging", label: "Aging", render: () => <AgingView side="ar" /> },
      ]} />
  );
}

export default function ReceivablesPage() {
  return <Suspense><Receivables /></Suspense>;
}
