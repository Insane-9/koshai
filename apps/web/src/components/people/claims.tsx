"use client";

import { keepPreviousData, useMutation, useQuery } from "@tanstack/react-query";
import { AlertTriangle, Ban, FileUp, Paperclip, Plus, Receipt, Send, Trash2, Wallet } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { AccountSelect } from "@/components/account-select";
import { outcomeText, rateFromE8, rateToE8, useLedgerSync } from "@/components/control/shared";
import { EntrySheet } from "@/components/ledger/entry-sheet";
import { Fact, FormError, LockHint } from "@/components/org/shared";
import { formErrors } from "@/components/org/types";
import { Button } from "@/components/ui/button";
import { Badge, Callout, Card, EmptyState } from "@/components/ui/card";
import { Field, Input, MoneyInput, Select, Textarea } from "@/components/ui/input";
import { Dialog, Sheet } from "@/components/ui/overlay";
import { DataState, Money, Pagination, Table, Td, Th, THead, Tr } from "@/components/ui/table";
import { api, ApiError, type Page as Paged } from "@/lib/api";
import { fmtDate, inr, parseRupees, rupeesInput, todayIST } from "@/lib/format";
import { useSession } from "@/lib/session";
import {
  blockingFlags, CLAIM_STATUS_LABEL, CLAIM_STATUS_TONE, peopleKeys, type Claim, type ClaimFlag, type EmployeeRef,
} from "./types";

const LIMIT = 50;
const CURRENCIES = ["INR", "USD", "EUR", "GBP", "AED", "SGD", "AUD", "CAD", "JPY"];

/** Amount in the claim's own currency (minor units), e.g. "USD 120.00". */
const foreign = (minor: number | null | undefined, currency: string) =>
  minor === null || minor === undefined ? "—" : `${currency} ${inr(minor, { symbol: false })}`;

export function ClaimStatusBadge({ status }: { status: Claim["status"] }) {
  return <Badge tone={CLAIM_STATUS_TONE[status]} dot>{CLAIM_STATUS_LABEL[status]}</Badge>;
}

export function FlagList({ flags }: { flags: ClaimFlag[] }) {
  if (flags.length === 0) return null;
  return (
    <div className="space-y-2">
      {flags.map((flag, i) => (
        <Callout key={`${flag.code}-${i}`} tone={flag.severity === "block" ? "neg" : "warn"}
          icon={flag.severity === "block" ? <Ban className="h-4 w-4" /> : <AlertTriangle className="h-4 w-4" />}
          title={flag.severity === "block" ? "Blocks submission" : "Shown to the approver"}>
          {flag.message}
        </Callout>
      ))}
    </div>
  );
}

/* ------------------------------------ list ----------------------------------- */

export function ClaimsTab({ openId, onOpen, onCreate }: { openId: string | null; onOpen: (id: string | null) => void; onCreate: (() => void) | null }) {
  const [offset, setOffset] = useState(0);
  const list = useQuery({
    queryKey: peopleKeys.claims(offset),
    queryFn: () => api.get<Paged<Claim>>("/people/claims", { limit: LIMIT, offset }),
    placeholderData: keepPreviousData,
  });
  const rows = list.data?.items ?? [];
  return (
    <>
      <Card>
        <DataState loading={list.isPending} error={list.error} onRetry={() => list.refetch()} empty={rows.length === 0}
          emptyState={<EmptyState icon={<Receipt className="h-6 w-6" />} title="No expense claims yet"
            description="Out-of-pocket spend — travel, client meals, supplies — is claimed here, approved, posted and reimbursed."
            action={onCreate ? <Button variant="primary" icon={<Plus className="h-4 w-4" />} onClick={onCreate}>New claim</Button> : undefined} />}>
          <Table>
            <THead><tr><Th>Claim</Th><Th>Claimant</Th><Th>Date</Th><Th>Settles</Th><Th num>Amount</Th><Th>Status</Th></tr></THead>
            <tbody>
              {rows.map((c) => {
                const blocks = blockingFlags(c.flags).length;
                const warns = (c.flags ?? []).length - blocks;
                return (
                  <Tr key={c.id} interactive onClick={() => onOpen(c.id)} aria-label={`Open claim ${c.title}`}>
                    <Td>
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-medium text-ink">{c.title}</span>
                        {c.receipt_object_id && <Paperclip className="h-3.5 w-3.5 text-ink-3" aria-label="Receipt attached" />}
                        {blocks > 0 && <Badge tone="neg">{blocks} blocking</Badge>}
                        {warns > 0 && <Badge tone="warn">{warns} flag{warns > 1 ? "s" : ""}</Badge>}
                      </div>
                    </Td>
                    <Td>{c.claimant_name}</Td>
                    <Td>{fmtDate(c.claim_date)}</Td>
                    <Td muted>{c.settlement_mode === "payroll" ? "With salary" : "Bank transfer"}</Td>
                    <Td num>
                      <Money value={c.total_minor} />
                      {c.currency !== "INR" && <div className="text-xs text-ink-3">{foreign(c.txn_total_minor, c.currency)}</div>}
                    </Td>
                    <Td><ClaimStatusBadge status={c.status} /></Td>
                  </Tr>
                );
              })}
            </tbody>
          </Table>
          <Pagination total={list.data?.total ?? 0} limit={LIMIT} offset={offset} onChange={setOffset} />
        </DataState>
      </Card>
      <ClaimSheet claimId={openId} onClose={() => onOpen(null)} />
    </>
  );
}

/* ----------------------------------- detail ---------------------------------- */

function ClaimSheet({ claimId, onClose }: { claimId: string | null; onClose: () => void }) {
  const { can, session } = useSession();
  const sync = useLedgerSync();
  const [entry, setEntry] = useState<string | null>(null);
  const [paying, setPaying] = useState(false);
  const [submitError, setSubmitError] = useState<ClaimFlag[] | string | null>(null);
  const detail = useQuery({
    queryKey: peopleKeys.claim(claimId),
    queryFn: () => api.get<Claim>(`/people/claims/${claimId}`),
    enabled: Boolean(claimId),
  });
  const claim = detail.data;
  const mine = claim?.claimant_user_id === session?.user.id;
  const manage = can("payroll.claims.manage");
  const editable = claim && (claim.status === "draft" || claim.status === "rejected") && (mine || manage);

  const upload = useMutation({
    mutationFn: (file: File) => {
      const form = new FormData();
      form.append("file", file, file.name);
      return api.upload<Claim>(`/people/claims/${claimId}/receipt`, form);
    },
    onSuccess: (c) => {
      sync(peopleKeys.all);
      setSubmitError(null);
      toast.success(blockingFlags(c.flags).length ? "Receipt attached — the claim still has a blocking flag" : "Receipt attached");
    },
    onError: (e) => toast.error(e instanceof Error ? e.message : "Upload failed"),
  });

  const submit = useMutation({
    mutationFn: () => api.post<Claim>(`/people/claims/${claimId}/submit`),
    onSuccess: (c) => {
      sync(peopleKeys.all);
      setSubmitError(null);
      toast.success(outcomeText(c.status, "Approved and posted to the books"));
    },
    onError: (e) => {
      const flags = e instanceof ApiError ? (e.details as { flags?: ClaimFlag[] } | null)?.flags : undefined;
      setSubmitError(flags?.length ? flags : e instanceof Error ? e.message : "Could not submit");
      void detail.refetch();
    },
  });

  const blocks = blockingFlags(claim?.flags);

  return (
    <>
      <Sheet open={Boolean(claimId)} onOpenChange={(open) => { if (!open) { setSubmitError(null); onClose(); } }}
        title={claim?.title ?? "Expense claim"}
        description={claim ? `${claim.claimant_name} · ${fmtDate(claim.claim_date)}` : undefined}
        footer={claim && (
          <>
            {editable && (
              <label className="inline-flex">
                <span className="sr-only">Attach receipt</span>
                <input type="file" className="sr-only" accept="application/pdf,image/png,image/jpeg,image/webp"
                  onChange={(e) => { const f = e.target.files?.[0]; e.target.value = ""; if (f) upload.mutate(f); }} />
                <span className="inline-flex h-9 cursor-pointer items-center gap-2 rounded-[8px] border border-line-strong bg-surface px-3.5 text-sm font-medium text-ink shadow-sm hover:bg-surface-2 focus-within:ring-2 focus-within:ring-accent/30">
                  <FileUp className="h-4 w-4" />{upload.isPending ? "Uploading…" : claim.receipt_object_id ? "Replace receipt" : "Attach receipt"}
                </span>
              </label>
            )}
            {editable && (
              <Button variant="primary" icon={<Send className="h-4 w-4" />} loading={submit.isPending} disabled={blocks.length > 0}
                title={blocks.length ? blocks[0]!.message : undefined} onClick={() => submit.mutate()}>
                {claim.status === "rejected" ? "Resubmit for approval" : "Submit for approval"}
              </Button>
            )}
            {claim.status === "posted" && claim.settlement_mode === "direct" && manage && !claim.payout_approval_id && (
              <Button variant="primary" icon={<Wallet className="h-4 w-4" />} onClick={() => setPaying(true)}>Reimburse</Button>
            )}
          </>
        )}>
        <DataState loading={detail.isPending} error={detail.error} onRetry={() => detail.refetch()} empty={!claim} emptyState={null}>
          {claim && (
            <div className="space-y-5">
              <div className="flex flex-wrap items-center gap-2">
                <ClaimStatusBadge status={claim.status} />
                {claim.receipt_object_id ? <Badge tone="pos"><Paperclip className="h-3 w-3" />Receipt attached</Badge> : <Badge>No receipt</Badge>}
                {claim.currency !== "INR" && <Badge tone="info">{claim.currency}</Badge>}
              </div>

              {typeof submitError === "string" && <FormError message={submitError} />}
              {Array.isArray(submitError) && <FlagList flags={submitError} />}
              {!submitError && <FlagList flags={claim.flags ?? []} />}

              <dl className="grid grid-cols-2 gap-4">
                <Fact label="Total (INR)"><Money value={claim.total_minor} className="text-base font-medium" /></Fact>
                <Fact label="Settles">{claim.settlement_mode === "payroll" ? "With the next salary" : "Bank transfer"}</Fact>
                {claim.currency !== "INR" && (
                  <>
                    <Fact label={`Total (${claim.currency})`}>{foreign(claim.txn_total_minor, claim.currency)}</Fact>
                    <Fact label="Booking rate">₹{rateFromE8(claim.fx_rate_e8)} per {claim.currency}</Fact>
                  </>
                )}
                {claim.status === "paid" && <Fact label="Paid on">{fmtDate(claim.paid_on)}</Fact>}
                {claim.payout_minor !== null && claim.payout_minor !== claim.total_minor && (
                  <Fact label="Paid (INR)"><Money value={claim.payout_minor} />
                    <span className="block text-xs text-ink-3">Difference booked as realised exchange {claim.payout_minor > claim.total_minor ? "loss" : "gain"}{claim.payout_fx_rate_e8 ? ` at ₹${rateFromE8(claim.payout_fx_rate_e8)}` : ""}.</span>
                  </Fact>
                )}
              </dl>
              {claim.notes && <p className="whitespace-pre-wrap rounded-[10px] bg-surface-2 px-3 py-2 text-[13px] text-ink-2">{claim.notes}</p>}

              <div>
                <h3 className="eyebrow mb-2">Lines</h3>
                <div className="rounded-[10px] border border-line">
                  <Table>
                    <THead><tr><Th>#</Th><Th>Expense</Th><Th>Account</Th><Th num>Amount</Th></tr></THead>
                    <tbody>
                      {(claim.lines ?? []).map((ln) => {
                        const flagged = (claim.flags ?? []).some((f) => f.line_no === ln.line_no);
                        return (
                          <Tr key={ln.id}>
                            <Td muted>{ln.line_no}</Td>
                            <Td>
                              <div className="flex items-center gap-1.5 text-ink">{ln.description}{flagged && <AlertTriangle className="h-3.5 w-3.5 text-warn" aria-label="Flagged" />}</div>
                              <div className="text-xs text-ink-3">{fmtDate(ln.expense_date)}</div>
                            </Td>
                            <Td muted><span className="code text-xs">{ln.account_code}</span> {ln.account_name}</Td>
                            <Td num>
                              <Money value={ln.amount_minor} />
                              {ln.txn_amount_minor !== null && <div className="text-xs text-ink-3">{foreign(ln.txn_amount_minor, claim.currency)}</div>}
                            </Td>
                          </Tr>
                        );
                      })}
                    </tbody>
                  </Table>
                </div>
              </div>

              {claim.status === "submitted" && <Callout tone="warn" title="Awaiting approval">A second person must approve this claim before it is posted. Find it in Approvals.</Callout>}
              {claim.status === "posted" && claim.settlement_mode === "payroll" && <Callout tone="info">Approved. It will be added to this employee’s next payslip as a reimbursement.</Callout>}
              {claim.status === "posted" && claim.payout_approval_id && <Callout tone="warn" title="Payout awaiting approval">The reimbursement was sent for approval; it posts once approved.</Callout>}

              <div className="flex flex-wrap gap-2">
                {claim.posted_entry_id && <Button size="sm" variant="ghost" onClick={() => setEntry(claim.posted_entry_id)}>View expense entry</Button>}
                {claim.payout_entry_id && <Button size="sm" variant="ghost" onClick={() => setEntry(claim.payout_entry_id)}>View payout entry</Button>}
              </div>
            </div>
          )}
        </DataState>
      </Sheet>
      {paying && claim && <PayoutDialog claim={claim} onClose={() => setPaying(false)} />}
      <EntrySheet entryId={entry} onClose={() => setEntry(null)} onNavigate={setEntry} />
    </>
  );
}

function PayoutDialog({ claim, onClose }: { claim: Claim; onClose: () => void }) {
  const sync = useLedgerSync();
  const [bank, setBank] = useState("");
  const [paidOn, setPaidOn] = useState(todayIST());
  const [rate, setRate] = useState("");
  const isForeign = claim.currency !== "INR";
  const rateE8 = rate.trim() ? rateToE8(rate) : null;
  const pay = useMutation({
    mutationFn: () => api.post<Claim>(`/people/claims/${claim.id}/payout`, {
      bank_account_id: bank || null, paid_on: paidOn, fx_rate_e8: isForeign ? rateE8 : null,
    }),
    onSuccess: (c) => {
      sync(peopleKeys.all);
      toast.success(c.status === "paid" ? "Reimbursed and posted" : "Sent for approval — a second person must approve");
      onClose();
    },
  });
  const errors = formErrors(pay.error, ["bank_account_id", "paid_on", "fx_rate_e8"]);
  const valid = Boolean(paidOn) && (!isForeign || !rate.trim() || rateE8 !== null);
  return (
    <Dialog open onOpenChange={(o) => { if (!o && !pay.isPending) onClose(); }} title={`Reimburse ${claim.claimant_name}`}
      description="Pays the approved claim from a bank account and clears the reimbursement payable."
      footer={<><LockHint className="mr-auto" /><Button variant="ghost" onClick={onClose}>Cancel</Button>
        <Button variant="primary" disabled={!valid} loading={pay.isPending} onClick={() => pay.mutate()}>Record payout</Button></>}>
      <div className="space-y-3">
        <DescriptionRow label="Approved amount"><Money value={claim.total_minor} />{isForeign && <span className="text-ink-3"> · {foreign(claim.txn_total_minor, claim.currency)}</span>}</DescriptionRow>
        <Field label="Paid from" hint="Leave blank to use the primary bank account." error={errors.fields.bank_account_id}>
          {(p) => <AccountSelect {...p} value={bank} onChange={(e) => setBank(e.target.value)} filter={(a) => a.type === "asset" && a.is_cash} placeholder="Primary bank account" />}
        </Field>
        <Field label="Paid on" error={errors.fields.paid_on}>{(p) => <Input {...p} type="date" value={paidOn} max={todayIST()} onChange={(e) => setPaidOn(e.target.value)} />}</Field>
        {isForeign && (
          <Field label={`Settlement rate (₹ per ${claim.currency})`} optional error={errors.fields.fx_rate_e8 ?? (rate.trim() && rateE8 === null ? "Enter a positive rate, up to 8 decimals." : null)}
            hint="Leave blank to use the rate on file for the payment date. Any difference from the booking rate is posted as realised exchange gain or loss.">
            {(p) => <Input {...p} inputMode="decimal" value={rate} onChange={(e) => setRate(e.target.value)} placeholder={rateFromE8(claim.fx_rate_e8)} />}
          </Field>
        )}
        <FormError message={errors.general} />
      </div>
    </Dialog>
  );
}

function DescriptionRow({ label, children }: { label: string; children: React.ReactNode }) {
  return <div className="flex items-baseline justify-between gap-4 rounded-[10px] bg-surface-2 px-3 py-2 text-sm"><span className="text-ink-3">{label}</span><span>{children}</span></div>;
}

/* ----------------------------------- create ---------------------------------- */

interface LineDraft { key: number; description: string; expense_date: string; account: string; amount: string }

const blankLine = (key: number): LineDraft => ({ key, description: "", expense_date: todayIST(), account: "", amount: "" });

export function NewClaimDialog({ onClose, onCreated }: { onClose: () => void; onCreated: (id: string) => void }) {
  const { can } = useSession();
  const sync = useLedgerSync();
  const manage = can("payroll.claims.manage");
  const [title, setTitle] = useState("");
  const [claimDate, setClaimDate] = useState(todayIST());
  const [currency, setCurrency] = useState("INR");
  const [rate, setRate] = useState("");
  const [mode, setMode] = useState<"direct" | "payroll">("direct");
  const [employee, setEmployee] = useState("");
  const [notes, setNotes] = useState("");
  const [lines, setLines] = useState<LineDraft[]>([blankLine(1)]);
  const [nextKey, setNextKey] = useState(2);

  const employees = useQuery({
    queryKey: ["payroll", "employees", "picker"],
    queryFn: () => api.get<Paged<EmployeeRef>>("/payroll/employees", { status: "active", limit: 200 }),
    enabled: manage,
    staleTime: 60_000,
  });

  const isForeign = currency !== "INR";
  const rateE8 = rate.trim() ? rateToE8(rate) : null;
  // Minor units of the claim currency (two decimals), parsed the same way as rupees.
  const parsed = lines.map((l) => parseRupees(l.amount));
  const linesValid = lines.every((l, i) => l.description.trim() && l.expense_date && (parsed[i] ?? 0) > 0);
  const valid = title.trim() && claimDate && linesValid && (!isForeign || !rate.trim() || rateE8 !== null);
  const total = parsed.reduce<number>((sum, v) => sum + (v ?? 0), 0);

  const create = useMutation({
    mutationFn: () => api.post<Claim>("/people/claims", {
      title: title.trim(), claim_date: claimDate, currency, fx_rate_e8: isForeign ? rateE8 : null, settlement_mode: mode,
      employee_id: manage && employee ? employee : null, notes: notes.trim() || null,
      lines: lines.map((l, i) => ({
        description: l.description.trim(), expense_date: l.expense_date, amount_minor: parsed[i],
        ...(l.account ? { account: l.account } : {}),
      })),
    }),
    onSuccess: (c) => {
      sync(peopleKeys.all);
      toast.success(blockingFlags(c.flags).length ? "Claim saved — attach the receipt before submitting" : "Claim saved as a draft");
      onCreated(c.id);
    },
  });
  const errors = formErrors(create.error, ["title", "claim_date", "currency", "fx_rate_e8", "settlement_mode", "employee_id", "notes"]);
  const update = (key: number, patch: Partial<LineDraft>) => setLines((ls) => ls.map((l) => (l.key === key ? { ...l, ...patch } : l)));

  return (
    <Dialog open size="lg" onOpenChange={(o) => { if (!o && !create.isPending) onClose(); }} title="New expense claim"
      description="Saved as a draft. Attach the receipt and submit it for approval from the claim."
      footer={<>
        <span className="mr-auto text-sm text-ink-3">Total <span className="num font-medium text-ink">{isForeign ? foreign(total, currency) : inr(total)}</span></span>
        <Button variant="ghost" onClick={onClose}>Cancel</Button>
        <Button variant="primary" disabled={!valid} loading={create.isPending} onClick={() => create.mutate()}>Save draft</Button>
      </>}>
      <div className="space-y-4">
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="What was it for" error={errors.fields.title} className="sm:col-span-2">
            {(p) => <Input {...p} value={title} maxLength={200} onChange={(e) => setTitle(e.target.value)} placeholder="Client visit — Bengaluru" autoFocus />}
          </Field>
          <Field label="Claim date" error={errors.fields.claim_date}>{(p) => <Input {...p} type="date" value={claimDate} max={todayIST()} onChange={(e) => setClaimDate(e.target.value)} />}</Field>
          <Field label="Settle" error={errors.fields.settlement_mode} hint={mode === "payroll" ? "Added to the next payslip; needs a linked employee profile." : "Paid by bank transfer once approved."}>
            {(p) => (
              <Select {...p} value={mode} onChange={(e) => setMode(e.target.value as "direct" | "payroll")}>
                <option value="direct">Bank transfer</option>
                <option value="payroll">With salary</option>
              </Select>
            )}
          </Field>
          <Field label="Currency" error={errors.fields.currency}>
            {(p) => <Select {...p} value={currency} onChange={(e) => setCurrency(e.target.value)}>{CURRENCIES.map((c) => <option key={c} value={c}>{c}</option>)}</Select>}
          </Field>
          {isForeign && (
            <Field label={`Rate (₹ per ${currency})`} optional error={errors.fields.fx_rate_e8 ?? (rate.trim() && rateE8 === null ? "Enter a positive rate, up to 8 decimals." : null)}
              hint="Blank uses the latest rate on file on or before the claim date.">
              {(p) => <Input {...p} inputMode="decimal" value={rate} onChange={(e) => setRate(e.target.value)} placeholder="e.g. 83.25" />}
            </Field>
          )}
          {manage && (
            <Field label="On behalf of" optional error={errors.fields.employee_id} className={isForeign ? "" : "sm:col-span-2"} hint="Leave blank to claim for yourself.">
              {(p) => (
                <Select {...p} value={employee} onChange={(e) => setEmployee(e.target.value)} disabled={employees.isPending}>
                  <option value="">Myself</option>
                  {(employees.data?.items ?? []).map((emp) => <option key={emp.id} value={emp.id}>{emp.full_name} ({emp.employee_code})</option>)}
                </Select>
              )}
            </Field>
          )}
        </div>

        <fieldset className="space-y-2">
          <legend className="eyebrow mb-1">Expenses{isForeign ? ` (in ${currency})` : ""}</legend>
          {lines.map((l, i) => (
            <div key={l.key} className="grid grid-cols-12 items-start gap-2 rounded-[10px] border border-line p-2.5">
              <Input className="col-span-12 sm:col-span-5" aria-label={`Line ${i + 1} description`} placeholder="Flight, cab, meals…" value={l.description} maxLength={500}
                onChange={(e) => update(l.key, { description: e.target.value })} />
              <Input className="col-span-6 sm:col-span-3" aria-label={`Line ${i + 1} date`} type="date" value={l.expense_date} max={todayIST()} onChange={(e) => update(l.key, { expense_date: e.target.value })} />
              {isForeign ? (
                <Input className="num col-span-5 text-right sm:col-span-3" aria-label={`Line ${i + 1} amount in ${currency}`} inputMode="decimal" placeholder="0.00" value={l.amount}
                  onChange={(e) => update(l.key, { amount: e.target.value })} />
              ) : (
                <div className="col-span-5 sm:col-span-3">
                  <MoneyInput aria-label={`Line ${i + 1} amount`} value={parseRupees(l.amount)} onValueChange={(v) => update(l.key, { amount: v === null ? "" : rupeesInput(v) })} />
                </div>
              )}
              <Button className="col-span-1" size="icon" variant="ghost" aria-label={`Remove line ${i + 1}`} disabled={lines.length === 1}
                onClick={() => setLines((ls) => ls.filter((x) => x.key !== l.key))}><Trash2 className="h-4 w-4" /></Button>
              <div className="col-span-12">
                <AccountSelect aria-label={`Line ${i + 1} expense account`} value={l.account} onChange={(e) => update(l.key, { account: e.target.value })}
                  filter={(a) => a.type === "expense"} placeholder="Reimbursement expense (default)" />
              </div>
            </div>
          ))}
          <Button size="sm" variant="ghost" icon={<Plus className="h-3.5 w-3.5" />} disabled={lines.length >= 100}
            onClick={() => { setLines((ls) => [...ls, blankLine(nextKey)]); setNextKey((k) => k + 1); }}>Add line</Button>
        </fieldset>

        <Field label="Notes" optional error={errors.fields.notes}>{(p) => <Textarea {...p} rows={2} value={notes} maxLength={2000} onChange={(e) => setNotes(e.target.value)} />}</Field>
        <FormError message={errors.general} />
      </div>
    </Dialog>
  );
}

