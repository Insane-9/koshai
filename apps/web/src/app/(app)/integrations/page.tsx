"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import { Download, Inbox, Plus, ShieldAlert } from "lucide-react";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";
import { toast } from "sonner";
import { Accounts, useTotals } from "@/components/integrations/accounts";
import { AddAccount } from "@/components/integrations/add-account";
import { Transactions } from "@/components/integrations/transactions";
import { keys } from "@/components/integrations/types";
import { Button } from "@/components/ui/button";
import { Badge, Card, EmptyState, StatusBadge } from "@/components/ui/card";
import { Field, Input, Select } from "@/components/ui/input";
import { Dialog, Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/overlay";
import { Page, PageHeader } from "@/components/ui/page";
import { DataState, Table, Td, Th, THead, Tr } from "@/components/ui/table";
import { api, errorMessage, type Page as Paged } from "@/lib/api";
import { fmtDate, fmtDateTime, fyStart, titleCase, todayIST } from "@/lib/format";
import { useSession } from "@/lib/session";

interface MailMessageRow { id: string; sender_masked: string; subject: string; classification: string; bec_flagged: boolean; status: string; received_at: string }

const EXPORTS = {
  tally: { label: "Tally (XML)", file: "koshai-tally-export.xml" },
  zoho: { label: "Zoho Books (CSV)", file: "koshai-zoho-journals.csv" },
} as const;
const TABS = ["accounts", "transactions", "messages"];

function Integrations() {
  const { can } = useSession();
  const router = useRouter();
  const params = useSearchParams();
  const tab = TABS.find((t) => t === params.get("tab")) ?? "accounts";
  const channel = params.get("channel") ?? "";
  const go = (next: string, id = "") => router.push(`/integrations${next === "accounts" ? "" : `?tab=${next}${id ? `&channel=${id}` : ""}`}`, { scroll: false });
  const [adding, setAdding] = useState(false);
  const [exporting, setExporting] = useState(false);
  const totals = useTotals();
  const mayAdd = can("mail.manage") || can("connectors.manage") || can("commerce.cards.manage");

  return (
    <Page>
      <PageHeader eyebrow="Control" title="Connect accounts" description="Every mailbox, payment channel, bank and card KoshAI listens to. Add any of them, as many as you need."
        actions={
          <div className="flex flex-wrap gap-2">
            {can("ledger.export") && <Button icon={<Download className="h-4 w-4" />} onClick={() => setExporting(true)}>Export books</Button>}
            {mayAdd && <Button variant="primary" icon={<Plus className="h-4 w-4" />} onClick={() => setAdding(true)}>Add an account</Button>}
          </div>
        } />

      <Tabs value={tab} onValueChange={(v) => go(v)}>
        <TabsList className="mb-5" aria-label="Integrations sections">
          <TabsTrigger value="accounts">Accounts</TabsTrigger>
          <TabsTrigger value="transactions">Transactions{totals.data?.to_review ? <span className="num ml-1.5 rounded-full bg-accent-soft px-1.5 text-[11.5px] text-accent" aria-label={`${totals.data.to_review} to review`}>{totals.data.to_review}</span> : null}</TabsTrigger>
          {can("mail.read") && <TabsTrigger value="messages">Financial mail</TabsTrigger>}
        </TabsList>
        <TabsContent value="accounts">{tab === "accounts" && <Accounts onAdd={mayAdd ? () => setAdding(true) : null} />}</TabsContent>
        <TabsContent value="transactions">{tab === "transactions" && <Transactions channel={channel} onChannel={(id) => go("transactions", id)} />}</TabsContent>
        <TabsContent value="messages">{tab === "messages" && <Messages />}</TabsContent>
      </Tabs>

      {adding && <AddAccount onClose={() => setAdding(false)} />}
      {exporting && <ExportBooks onClose={() => setExporting(false)} />}
    </Page>
  );
}

function Messages() {
  const messages = useQuery({ queryKey: keys.messages, queryFn: () => api.get<Paged<MailMessageRow>>("/mail/messages") });
  return (
    <Card>
      <DataState loading={messages.isPending} error={messages.error} onRetry={() => void messages.refetch()} empty={messages.data?.items.length === 0}
        emptyState={<EmptyState icon={<Inbox className="h-5 w-5" />} title="No financial mail yet" description="Invoices, receipts and bank alerts from your mailboxes are listed here. Other mail is dropped without being stored." />}>
        <Table>
          <THead><tr><Th>Received</Th><Th>Sender</Th><Th>Subject</Th><Th>Type</Th><Th>Status</Th></tr></THead>
          <tbody>
            {(messages.data?.items ?? []).map((msg) => (
              <Tr key={msg.id}>
                <Td>{fmtDateTime(msg.received_at)}</Td>
                <Td className="font-mono text-[12px]">{msg.sender_masked}</Td>
                <Td className="font-medium text-ink">{msg.subject}</Td>
                <Td>{titleCase(msg.classification)}</Td>
                <Td>{msg.bec_flagged ? <Badge tone="neg"><ShieldAlert className="h-3 w-3" aria-hidden="true" />Held: possible fraud</Badge> : <StatusBadge status={msg.status} />}</Td>
              </Tr>
            ))}
          </tbody>
        </Table>
      </DataState>
    </Card>
  );
}

function ExportBooks({ onClose }: { onClose: () => void }) {
  const [format, setFormat] = useState<keyof typeof EXPORTS>("tally");
  const [from, setFrom] = useState(() => fyStart());
  const [to, setTo] = useState(() => todayIST());
  const go = useMutation({
    mutationFn: () => api.download(`/connectors/export/${format}`, { date_from: from, date_to: to }, EXPORTS[format].file),
    onSuccess: () => { onClose(); toast.success("Export downloaded", { description: `${fmtDate(from)} to ${fmtDate(to)}` }); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  return (
    <Dialog open onOpenChange={(o) => { if (!o) onClose(); }} title="Export books" size="sm" description="Every posted entry between these dates, both included."
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" icon={<Download className="h-4 w-4" />} disabled={!from || !to || from > to} loading={go.isPending} onClick={() => go.mutate()}>Download</Button></>}>
      <div className="space-y-4">
        <Field label="Format">{(field) => <Select {...field} value={format} onChange={(e) => setFormat(e.target.value as keyof typeof EXPORTS)}>{Object.entries(EXPORTS).map(([key, item]) => <option key={key} value={key}>{item.label}</option>)}</Select>}</Field>
        <div className="grid grid-cols-2 gap-3">
          <Field label="From">{(field) => <Input {...field} type="date" value={from} onChange={(e) => setFrom(e.target.value)} />}</Field>
          <Field label="To" error={from && to && from > to ? "Must be on or after From" : undefined}>{(field) => <Input {...field} type="date" value={to} onChange={(e) => setTo(e.target.value)} />}</Field>
        </div>
      </div>
    </Dialog>
  );
}

export default function IntegrationsPage() {
  return <Suspense><Integrations /></Suspense>;
}
