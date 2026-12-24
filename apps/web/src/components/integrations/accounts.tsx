"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import { CreditCard, FileUp, MoreHorizontal, Pencil, Plus, RefreshCw, Unplug } from "lucide-react";
import Link from "next/link";
import { useState, type ReactNode } from "react";
import { toast } from "sonner";
import { ImportDialog } from "@/components/commerce/cards";
import { commerceKeys, type Card as CompanyCard } from "@/components/commerce/types";
import { Button } from "@/components/ui/button";
import { Badge, Card, EmptyState } from "@/components/ui/card";
import { ConfirmDialog } from "@/components/ui/confirm";
import { Field, Input } from "@/components/ui/input";
import { Dialog, Menu, MenuContent, MenuItem, MenuTrigger } from "@/components/ui/overlay";
import { DataState, Money } from "@/components/ui/table";
import { api, errorMessage, type Page as Paged } from "@/lib/api";
import { relativeTime } from "@/lib/format";
import { useSession } from "@/lib/session";
import { useSignIn } from "./add-account";
import { AccountIcon } from "./logos";
import { StatementImport } from "./statement-import";
import { keys, PROVIDER_LABEL, TAKES_STATEMENT, useIntegrationsSync, type Connector, type Mailbox, type Totals } from "./types";

const STATUS: Record<string, { label: string; tone: "pos" | "warn" | "neg" | "neutral" }> = {
  active: { label: "Connected", tone: "pos" }, needs_reauth: { label: "Sign in again", tone: "warn" }, paused: { label: "Paused", tone: "neutral" },
  error: { label: "Problem", tone: "neg" }, disconnected: { label: "Disconnected", tone: "neutral" }, disabled: { label: "Disconnected", tone: "neutral" },
  quarantined: { label: "Quarantined", tone: "neg" }, closed: { label: "Closed", tone: "neutral" },
};

export function useMailboxes() {
  const { can } = useSession();
  return useQuery({ queryKey: keys.mailboxes, queryFn: () => api.get<{ items: Mailbox[] }>("/mail/mailboxes"), enabled: can("mail.read") });
}
export function useConnectors() {
  const { can } = useSession();
  return useQuery({ queryKey: keys.connectors, queryFn: () => api.get<{ items: Connector[] }>("/connectors"), enabled: can("connectors.read") });
}
export function useTotals() {
  const { can } = useSession();
  return useQuery({ queryKey: keys.totals, queryFn: () => api.get<Totals>("/connectors/transactions/totals"), enabled: can("connectors.read") });
}

function Tile({ icon, title, subtitle, status, facts, error, actions, menu, live }: {
  icon: ReactNode; title: string; subtitle: string; status: string; facts: ReactNode; error?: string | null; actions?: ReactNode; menu?: ReactNode; /** What "active" is called here. */ live?: string;
}) {
  const s = STATUS[status] ?? { label: status, tone: "neutral" as const };
  return (
    <Card className="flex min-w-0 flex-col p-4" role="group" aria-label={title}>
      <div className="flex items-start gap-3">
        {icon}
        <div className="min-w-0 flex-1"><div className="truncate text-[15px] font-medium text-ink" title={title}>{title}</div><div className="truncate text-[13px] text-ink-3">{subtitle}</div></div>
        {menu}
      </div>
      <div className="mt-3 flex flex-wrap items-center gap-x-3 gap-y-1.5 text-[13px] text-ink-3"><Badge tone={s.tone} dot>{status === "active" && live ? live : s.label}</Badge>{facts}</div>
      {error && <p className="mt-2 text-[13px] text-warn">{error}</p>}
      {actions && <div className="mt-auto flex flex-wrap gap-2 pt-3">{actions}</div>}
    </Card>
  );
}

const More = ({ name, children }: { name: string; children: ReactNode }) => (
  <Menu><MenuTrigger asChild><Button size="icon" variant="ghost" aria-label={`More for ${name}`} className="-mr-1.5 -mt-1.5"><MoreHorizontal className="h-4 w-4" /></Button></MenuTrigger><MenuContent>{children}</MenuContent></Menu>
);

function MailboxTile({ m }: { m: Mailbox }) {
  const { can } = useSession();
  const sync = useIntegrationsSync();
  const signIn = useSignIn();
  const [asking, setAsking] = useState(false);
  const [naming, setNaming] = useState(false);
  const manage = can("mail.manage");
  const provider = m.provider === "gmail" ? "google" : m.provider === "microsoft365" ? "microsoft" : null;
  const fetchNow = useMutation({ mutationFn: () => api.post(`/mail/mailboxes/${m.id}/poll`), onSuccess: () => { sync(true); toast.success("Checking for new mail"); }, onError: (e) => toast.error(errorMessage(e)) });
  const disconnect = useMutation({ mutationFn: () => api.post(`/mail/mailboxes/${m.id}/disconnect`), onSuccess: () => { sync(); setAsking(false); toast.success(`${m.email} disconnected`); } });
  const live = m.status === "active";
  return (
    <>
      <Tile icon={<AccountIcon provider={m.provider} />} title={m.email} subtitle={[m.label, PROVIDER_LABEL[m.provider]].filter(Boolean).join(" · ")} status={m.status}
        error={m.status === "disconnected" ? null : m.last_error}
        facts={<><span>{m.financial_count} financial</span><span>{m.dropped_non_financial} personal, not kept</span><span>{m.last_synced_at ? `Checked ${relativeTime(m.last_synced_at)}` : live && m.provider !== "manual_relay" ? "First check is running" : "Nothing received yet"}</span></>}
        actions={manage && (<>
          {!live && provider && <Button size="sm" variant="primary" loading={signIn.isPending || signIn.isSuccess} onClick={() => signIn.mutate({ provider, mailbox_id: m.id })}>Sign in again</Button>}
          {live && m.provider !== "manual_relay" && <Button size="sm" icon={<RefreshCw className="h-3.5 w-3.5" />} loading={fetchNow.isPending} onClick={() => fetchNow.mutate()}>Check now</Button>}
        </>)}
        menu={manage && <More name={m.email}><MenuItem onSelect={() => setNaming(true)}><Pencil className="h-4 w-4" />Change label</MenuItem>{m.status !== "disconnected" && <MenuItem tone="danger" onSelect={() => setAsking(true)}><Unplug className="h-4 w-4" />Disconnect</MenuItem>}</More>} />
      {naming && <LabelDialog m={m} onClose={() => setNaming(false)} />}
      <ConfirmDialog open={asking} onOpenChange={setAsking} title="Disconnect this mailbox?" description="KoshAI stops reading it and forgets the sign-in. Bills already received stay." confirmLabel="Disconnect" busy={disconnect.isPending}
        error={disconnect.error ? errorMessage(disconnect.error) : null} onConfirm={() => disconnect.mutate()}><span className="font-medium text-ink">{m.email}</span></ConfirmDialog>
    </>
  );
}

function LabelDialog({ m, onClose }: { m: Mailbox; onClose: () => void }) {
  const sync = useIntegrationsSync();
  const [label, setLabel] = useState(m.label ?? "");
  const go = useMutation({ mutationFn: () => api.patch(`/mail/mailboxes/${m.id}`, { label: label.trim() }), onSuccess: () => { sync(); onClose(); }, onError: (e) => toast.error(errorMessage(e)) });
  return (
    <Dialog open onOpenChange={(o) => { if (!o) onClose(); }} size="sm" title="Whose mailbox is this?" description={m.email}
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" type="submit" form="label-form" loading={go.isPending}>Save</Button></>}>
      <form id="label-form" onSubmit={(e) => { e.preventDefault(); go.mutate(); }}><Field label="Label" optional>{(p) => <Input {...p} value={label} maxLength={80} onChange={(e) => setLabel(e.target.value)} placeholder="Client: Northwind" autoFocus />}</Field></form>
    </Dialog>
  );
}

function ChannelTile({ c, totals }: { c: Connector; totals?: Totals["items"][number] }) {
  const { can } = useSession();
  const sync = useIntegrationsSync();
  const signIn = useSignIn();
  const [asking, setAsking] = useState(false);
  const [uploading, setUploading] = useState(false);
  const manage = can("connectors.manage");
  const live = c.status === "active";
  const pulls = c.auth_kind !== null || c.provider === "notion";
  const run = useMutation({
    mutationFn: () => api.post<{ status: string; items_processed: number; error: string | null }>(`/connectors/${c.id}/sync`),
    onSuccess: (r) => { sync(); if (r.status === "completed") toast.success(r.items_processed ? `${r.items_processed} new` : "Up to date"); else toast.error(r.error ?? "Could not sync"); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const disconnect = useMutation({ mutationFn: () => api.post(`/connectors/${c.id}/disconnect`), onSuccess: () => { sync(); setAsking(false); toast.success(`${c.display_name} disconnected`); } });
  const how = c.auth_kind === "oauth" ? "Signed in" : c.auth_kind === "api_key" ? `API key ${c.account_ref?.startsWith("rzp_test") ? "(test)" : "(live)"}` : c.config.type === "bank" ? "Bank account" : null;
  return (
    <>
      <Tile icon={<AccountIcon provider={c.provider} bank={c.config.type === "bank"} />} title={c.display_name} subtitle={[c.provider === "channel" && how ? null : PROVIDER_LABEL[c.provider] ?? c.provider, how].filter(Boolean).join(" · ")} status={c.status} error={c.last_error}
        facts={totals ? <><span>In <Money value={totals.in_minor} /></span><span>Out <Money value={totals.out_minor} /></span><span>last 30 days</span></> : <span>{c.last_sync_at ? `Updated ${relativeTime(c.last_sync_at)}` : "No transactions yet"}</span>}
        actions={<>
          {(totals?.to_review ?? 0) > 0 && <Link href={`/integrations?tab=transactions&channel=${c.id}`} className="inline-flex h-8 items-center rounded-[8px] bg-accent-soft px-3 text-[13px] font-medium text-accent hover:underline">{totals!.to_review} to review</Link>}
          {manage && !live && c.auth_kind === "oauth" && c.status !== "quarantined" && <Button size="sm" variant="primary" loading={signIn.isPending || signIn.isSuccess} onClick={() => signIn.mutate({ provider: "razorpay", connector_id: c.id, label: c.display_name })}>Sign in again</Button>}
          {manage && live && pulls && <Button size="sm" icon={<RefreshCw className="h-3.5 w-3.5" />} loading={run.isPending} onClick={() => run.mutate()}>Check now</Button>}
          {manage && live && TAKES_STATEMENT.has(c.provider) && !pulls && <Button size="sm" icon={<FileUp className="h-3.5 w-3.5" />} onClick={() => setUploading(true)}>Upload statement</Button>}
        </>}
        menu={manage && c.status !== "disabled" && <More name={c.display_name}><MenuItem tone="danger" onSelect={() => setAsking(true)}><Unplug className="h-4 w-4" />Disconnect</MenuItem></More>} />
      {uploading && <StatementImport connector={c} onClose={() => setUploading(false)} />}
      <ConfirmDialog open={asking} onOpenChange={setAsking} title="Disconnect this account?" description="KoshAI stops reading it and forgets its sign-in, key and webhook secret. Transactions already received stay." confirmLabel="Disconnect" busy={disconnect.isPending}
        error={disconnect.error ? errorMessage(disconnect.error) : null} onConfirm={() => disconnect.mutate()}><span className="font-medium text-ink">{c.display_name}</span></ConfirmDialog>
    </>
  );
}

function CardTile({ card }: { card: CompanyCard }) {
  const { can } = useSession();
  const [uploading, setUploading] = useState(false);
  return (
    <>
      <Tile icon={<span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-[10px] border border-line bg-surface-2 text-ink-2"><CreditCard className="h-5 w-5" /></span>}
        title={card.nickname} subtitle={`${card.issuer} · ${card.masked_number}`} status={card.status} live="Active" facts={<span>Outstanding <Money value={card.balance_minor} /></span>}
        actions={<>{can("commerce.cards.manage") && card.status === "active" && <Button size="sm" icon={<FileUp className="h-3.5 w-3.5" />} onClick={() => setUploading(true)}>Upload statement</Button>}<Link href="/cards?tab=reconcile" className="inline-flex h-8 items-center px-2 text-[13px] font-medium text-accent hover:underline">Match spending</Link></>} />
      {uploading && <ImportDialog card={card} onClose={() => setUploading(false)} />}
    </>
  );
}

function Group({ title, children }: { title: string; children: ReactNode }) {
  return <section aria-label={title}><h2 className="eyebrow mb-2.5">{title}</h2><div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3">{children}</div></section>;
}

/** Everything connected, of every kind, in one place. */
export function Accounts({ onAdd }: { onAdd: (() => void) | null }) {
  const { can } = useSession();
  const boxes = useMailboxes();
  const connectors = useConnectors();
  const totals = useTotals();
  const cards = useQuery({ queryKey: commerceKeys.cards, queryFn: () => api.get<Paged<CompanyCard>>("/cards"), enabled: can("commerce.read") });
  const channels = (connectors.data?.items ?? []).filter((c) => ["razorpay", "stripe", "channel"].includes(c.provider));
  const others = (connectors.data?.items ?? []).filter((c) => !channels.includes(c));
  const mail = boxes.data?.items ?? [];
  const company = cards.data?.items ?? [];
  const of = (id: string) => totals.data?.items.find((t) => t.connector_id === id);
  return (
    <DataState loading={connectors.isLoading || boxes.isLoading} error={connectors.error ?? boxes.error} onRetry={() => { void connectors.refetch(); void boxes.refetch(); }}
      empty={!mail.length && !channels.length && !others.length && !company.length}
      emptyState={<Card><EmptyState icon={<Plus className="h-5 w-5" />} title="Nothing connected yet" description="Add your mailboxes, payment channels, banks and cards. Bills and transactions then arrive by themselves." action={onAdd ? <Button variant="primary" icon={<Plus className="h-4 w-4" />} onClick={onAdd}>Add an account</Button> : undefined} /></Card>}>
      <div className="space-y-7">
        {mail.length > 0 && <Group title="Email">{mail.map((m) => <MailboxTile key={m.id} m={m} />)}</Group>}
        {channels.length > 0 && <Group title="Payment channels and banks">{channels.map((c) => <ChannelTile key={c.id} c={c} totals={of(c.id)} />)}</Group>}
        {company.length > 0 && <Group title="Cards">{company.map((c) => <CardTile key={c.id} card={c} />)}</Group>}
        {others.length > 0 && <Group title="Other systems">{others.map((c) => <ChannelTile key={c.id} c={c} totals={of(c.id)} />)}</Group>}
      </div>
    </DataState>
  );
}
