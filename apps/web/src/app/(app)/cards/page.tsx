"use client";

import { Suspense } from "react";
import { CardsRegistry, ReconciliationQueue, SubscriptionsTab } from "@/components/commerce/cards";
import { TabbedPage } from "@/components/commerce/tabbed-page";

function Cards() {
  return (
    <TabbedPage title="Cards" description="Company cards by their last four digits, statement imports, matching to bills and receipts, and the subscriptions hiding in them."
      tabs={[
        { value: "cards", label: "Cards", render: () => <CardsRegistry /> },
        { value: "reconcile", label: "Reconciliation", render: () => <ReconciliationQueue /> },
        { value: "subscriptions", label: "Subscriptions & alerts", render: () => <SubscriptionsTab /> },
      ]} />
  );
}

export default function CardsPage() {
  return <Suspense><Cards /></Suspense>;
}
