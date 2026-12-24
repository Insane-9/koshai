"use client";

import { ChevronRight, Info, Landmark, Pencil, Plus, Search } from "lucide-react";
import { useRouter, useSearchParams } from "next/navigation";
import { useMemo, useState, type ReactNode } from "react";
import { Balance } from "@/components/reports/statement";
import { Button } from "@/components/ui/button";
import { Badge, Card, EmptyState } from "@/components/ui/card";
import { Checkbox, Input, Select } from "@/components/ui/input";
import { DataState, Table, TableSkeleton, Td, Th, THead, Tr } from "@/components/ui/table";
import { Tooltip } from "@/components/ui/tooltip";
import { ACCOUNT_TYPE_LABEL, ACCOUNT_TYPES, useAccounts, type Account } from "@/lib/accounts";
import { cn } from "@/lib/cn";
import { CreateAccountDialog, EditAccountDialog } from "./account-dialogs";
import { subtypeLabel } from "./labels";

/** How many ancestors an account has, following `parent_id` (bounded, so a bad link can never loop). */
function depthOf(account: Account, byId: Map<string, Account>): number {
  let depth = 0;
  let parent = account.parent_id ? byId.get(account.parent_id) : undefined;
  while (parent && depth < 6) {
    depth += 1;
    parent = parent.parent_id ? byId.get(parent.parent_id) : undefined;
  }
  return depth;
}

/** Keyboard-reachable tag with an explanation. Clicks and key presses stay on the tag instead of opening the row. */
function ExplainedTag({ tone, label, children }: { tone: "neutral" | "info" | "accent"; label: string; children: ReactNode }) {
  return (
    <Tooltip content={children}>
      <span tabIndex={0} className="inline-flex rounded-full" onClick={(e) => e.stopPropagation()} onKeyDown={(e) => e.stopPropagation()}>
        <Badge tone={tone}>{label}</Badge>
      </span>
    </Tooltip>
  );
}

export function AccountsTab({
  canManage, creating, onCreate, onCreateClose,
}: {
  canManage: boolean;
  /** Set while the create dialog is open; carries the type to preselect. */
  creating: { type?: Account["type"] } | null;
  onCreate: (type?: Account["type"]) => void;
  onCreateClose: () => void;
}) {
  const router = useRouter();
  const params = useSearchParams();
  // Inactive accounts are always fetched: the toggle is instant, and new codes are checked against them too.
  const query = useAccounts({ withBalances: true, includeInactive: true });
  const [q, setQ] = useState(() => params.get("q") ?? "");
  const [type, setType] = useState<Account["type"] | "">("");
  const [showInactive, setShowInactive] = useState(false);
  const [collapsed, setCollapsed] = useState<ReadonlySet<string>>(new Set());
  const [editingId, setEditingId] = useState<string | null>(null);

  const all = useMemo(() => query.data?.items ?? [], [query.data]);
  const byId = useMemo(() => new Map(all.map((a) => [a.id, a])), [all]);
  const inactiveCount = all.filter((a) => !a.is_active).length;
  const needle = q.trim().toLowerCase();
  const visible = all.filter((a) =>
    (showInactive || a.is_active)
    && (!type || a.type === type)
    && (!needle || [a.code, a.name, subtypeLabel(a.subtype), a.schedule_iii_head, a.system_key, a.description].some((v) => v?.toLowerCase().includes(needle))));
  const groups = ACCOUNT_TYPES
    .map((t) => ({ type: t, label: ACCOUNT_TYPE_LABEL[t], accounts: visible.filter((a) => a.type === t) }))
    .filter((g) => g.accounts.length > 0);
  const filtered = Boolean(needle || type);
  const editing = editingId ? byId.get(editingId) ?? null : null;
  const cols = canManage ? 6 : 5;

  const toggle = (key: string) => setCollapsed((prev) => {
    const next = new Set(prev);
    if (next.has(key)) next.delete(key); else next.add(key);
    return next;
  });

  return (
    <>
      <Card className="overflow-hidden">
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2 border-b border-line p-3">
          <div className="relative min-w-52 flex-1">
            <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-ink-3" aria-hidden="true" />
            <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search code, name, subtype or Schedule III head" aria-label="Search accounts" className="pl-9" maxLength={100} type="search" />
          </div>
          <Select value={type} onChange={(e) => setType(e.target.value as Account["type"] | "")} aria-label="Account type" className="w-40">
            <option value="">All types</option>
            {ACCOUNT_TYPES.map((t) => <option key={t} value={t}>{ACCOUNT_TYPE_LABEL[t]}</option>)}
          </Select>
          <label className="flex h-9 items-center gap-2 whitespace-nowrap text-[13.5px] text-ink-2">
            <Checkbox checked={showInactive} onChange={(e) => setShowInactive(e.target.checked)} />
            Show inactive{inactiveCount > 0 && <span className="num text-ink-3">({inactiveCount})</span>}
          </label>
        </div>

        <DataState
          loading={query.isPending}
          error={query.error}
          onRetry={() => void query.refetch()}
          skeleton={<TableSkeleton rows={10} cols={4} />}
          empty={groups.length === 0}
          emptyState={
            filtered ? (
              <EmptyState icon={<Search className="h-5 w-5" />} title="No accounts match"
                description={!showInactive && inactiveCount > 0 ? "Try a different search, or include inactive accounts." : "Try a different search or account type."}
                action={<Button onClick={() => { setQ(""); setType(""); }}>Clear filters</Button>} />
            ) : all.length > 0 ? (
              <EmptyState icon={<Landmark className="h-5 w-5" />} title="Every account is inactive"
                description="Inactive accounts are hidden by default. Show them to review or reactivate one."
                action={<Button onClick={() => setShowInactive(true)}>Show inactive accounts</Button>} />
            ) : (
              <EmptyState icon={<Landmark className="h-5 w-5" />} title="No accounts yet"
                description="The chart of accounts is the list of buckets every entry is posted to. Add your first account to start keeping books."
                action={canManage ? <Button variant="primary" icon={<Plus className="h-4 w-4" />} onClick={() => onCreate()}>New account</Button> : undefined} />
            )
          }
        >
          <Table className="min-w-[620px]">
            <THead>
              <tr>
                <Th className="w-24">Code</Th>
                <Th>Account</Th>
                <Th className="hidden md:table-cell">Subtype</Th>
                <Th className="hidden lg:table-cell">Schedule III head</Th>
                <Th num>
                  <span className="inline-flex items-center gap-1">
                    Balance
                    <Tooltip content="Everything posted so far, shown on the account's normal side: Dr for assets and expenses, Cr for liabilities, equity and income. A balance on the other side is shown in red.">
                      <button type="button" aria-label="About balances" className="rounded-full text-ink-3 hover:text-ink"><Info className="h-3.5 w-3.5" /></button>
                    </Tooltip>
                  </span>
                </Th>
                {canManage && <Th className="w-12"><span className="sr-only">Edit</span></Th>}
              </tr>
            </THead>
            {groups.map((group) => {
              const open = filtered || !collapsed.has(group.type);
              return (
                <tbody key={group.type}>
                  <tr className="border-b border-line bg-surface-2/50">
                    <th scope="colgroup" colSpan={cols} className="px-3 py-1.5 pl-3.5 text-left">
                      <div className="flex items-center justify-between gap-3">
                        <button type="button" onClick={() => toggle(group.type)} aria-expanded={open} disabled={filtered}
                          className="inline-flex items-center gap-1.5 rounded-[6px] px-1.5 py-0.5 text-[11.5px] font-semibold uppercase tracking-wider text-ink-2 hover:bg-surface-3 disabled:hover:bg-transparent">
                          <ChevronRight className={cn("h-3.5 w-3.5 text-ink-3 transition-transform", open && "rotate-90")} aria-hidden="true" />
                          {group.label}
                          <span className="num font-normal normal-case tracking-normal text-ink-3">{group.accounts.length}</span>
                        </button>
                        {canManage && (
                          <button type="button" onClick={() => onCreate(group.type)}
                            className="inline-flex items-center gap-1 rounded-[6px] px-1.5 py-0.5 text-xs font-medium text-ink-3 hover:bg-surface-3 hover:text-ink">
                            <Plus className="h-3.5 w-3.5" aria-hidden="true" /> Add<span className="sr-only"> to {group.label.toLowerCase()}</span>
                          </button>
                        )}
                      </div>
                    </th>
                  </tr>
                  {open && group.accounts.map((account) => {
                    const depth = depthOf(account, byId);
                    const balance = account.balance_minor ?? 0;
                    return (
                      <Tr key={account.id} interactive={account.is_postable}
                        onClick={account.is_postable ? () => router.push(`/reports/general-ledger?account=${account.id}`) : undefined}
                        aria-label={account.is_postable ? `${account.code} ${account.name}: open ledger` : undefined}>
                        <Td className={cn("num whitespace-nowrap text-left", account.is_active ? "text-ink-2" : "text-ink-3")}>{account.code}</Td>
                        <Td>
                          <div className="flex flex-wrap items-center gap-x-2 gap-y-1" style={depth ? { paddingLeft: depth * 18 } : undefined}>
                            <span className={cn(account.is_active ? "text-ink" : "text-ink-3", !account.is_postable && "font-semibold")}>{account.name}</span>
                            {account.is_cash && <Badge tone="info">Cash/Bank</Badge>}
                            {account.is_contra && (
                              <ExplainedTag tone="neutral" label="Contra">Carries the opposite balance and reduces its group on the statements.</ExplainedTag>
                            )}
                            {account.system_key && (
                              <ExplainedTag tone="accent" label="System">
                                Automated postings — invoices, bills, payroll, taxes, bank activity — are booked here by its system key ({account.system_key}), so it cannot be deactivated. You can rename it freely.
                              </ExplainedTag>
                            )}
                            {!account.is_postable && <Badge tone="neutral">Group</Badge>}
                            {!account.is_active && <Badge tone="neutral">Inactive</Badge>}
                          </div>
                          <div className="mt-0.5 text-xs text-ink-3 md:hidden" style={depth ? { paddingLeft: depth * 18 } : undefined}>{subtypeLabel(account.subtype)}</div>
                          {account.description && <div className="mt-0.5 line-clamp-1 max-w-xl text-xs text-ink-3" style={depth ? { paddingLeft: depth * 18 } : undefined}>{account.description}</div>}
                        </Td>
                        <Td muted className="hidden whitespace-nowrap md:table-cell">{subtypeLabel(account.subtype)}</Td>
                        <Td muted className="hidden lg:table-cell">{account.schedule_iii_head || "Not mapped"}</Td>
                        <Td num className={cn(balance < 0 && "text-neg")}>
                          {balance === 0 ? <span className="text-ink-3">—<span className="ml-1 inline-block w-[1.4em]" /></span> : <Balance type={account.type} value={balance} />}
                        </Td>
                        {canManage && (
                          <Td className="py-1 text-right">
                            <Button size="icon" variant="ghost" aria-label={`Edit ${account.name}`} className="h-8 w-8"
                              onClick={(e) => { e.stopPropagation(); setEditingId(account.id); }} onKeyDown={(e) => e.stopPropagation()}>
                              <Pencil className="h-3.5 w-3.5" />
                            </Button>
                          </Td>
                        )}
                      </Tr>
                    );
                  })}
                </tbody>
              );
            })}
          </Table>
          <div className="border-t border-line px-5 py-2.5 text-xs text-ink-3">
            <span className="num">{visible.length}</span> {visible.length === 1 ? "account" : "accounts"}
            {!showInactive && inactiveCount > 0 && <> · <span className="num">{inactiveCount}</span> inactive hidden</>}
            {" "}· Select an account to open its ledger.
          </div>
        </DataState>
      </Card>

      {creating && canManage && query.data && (
        <CreateAccountDialog open onOpenChange={(open) => { if (!open) onCreateClose(); }} accounts={all} subtypes={query.data.subtypes} initialType={creating.type} />
      )}
      {editing && canManage && (
        <EditAccountDialog key={editing.id} account={editing} accounts={all} onOpenChange={(open) => { if (!open) setEditingId(null); }} />
      )}
    </>
  );
}
