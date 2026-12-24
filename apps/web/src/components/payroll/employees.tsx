"use client";

import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Landmark, Plus, Search, Trash2, Users, Wallet } from "lucide-react";
import { useEffect, useState } from "react";
import { toast } from "sonner";
import { Fact, FormError, LockHint } from "@/components/org/shared";
import { formErrors } from "@/components/org/types";
import { Button } from "@/components/ui/button";
import { Badge, Callout, Card, EmptyState, StatusBadge } from "@/components/ui/card";
import { Field, Input, MoneyInput, Select } from "@/components/ui/input";
import { Dialog, Sheet } from "@/components/ui/overlay";
import { DataState, Money, Pagination, Table, Td, Th, THead, Tr } from "@/components/ui/table";
import { api, type Page as Paged } from "@/lib/api";
import { fmtDate, inr, titleCase, todayIST } from "@/lib/format";
import { STATES } from "@/lib/india";
import { useSession } from "@/lib/session";
import { payrollKeys, type Employee, type PayComponent, type SalaryRevision } from "./types";

const LIMIT = 50;
const TYPES = [
  { value: "permanent", label: "Permanent" }, { value: "fixed_term", label: "Fixed-term" },
  { value: "contract", label: "Contract" }, { value: "intern", label: "Intern" },
];

export function EmployeesTab({ openId, onOpen, onCreate }: { openId: string | null; onOpen: (id: string | null) => void; onCreate: (() => void) | null }) {
  const [typed, setTyped] = useState("");
  const [q, setQ] = useState("");
  const [status, setStatus] = useState("active");
  const [offset, setOffset] = useState(0);
  useEffect(() => {
    const t = setTimeout(() => { setQ(typed.trim()); setOffset(0); }, 250);
    return () => clearTimeout(t);
  }, [typed]);
  const list = useQuery({
    queryKey: payrollKeys.employees(q, status, offset),
    queryFn: () => api.get<Paged<Employee>>("/payroll/employees", { q, status, limit: LIMIT, offset }),
    placeholderData: keepPreviousData,
  });
  const rows = list.data?.items ?? [];
  return (
    <>
      <Card>
        <div className="flex flex-wrap items-center gap-2 border-b border-line px-5 py-3">
          <div className="relative w-full max-w-xs">
            <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-ink-3" aria-hidden="true" />
            <Input aria-label="Search employees" className="pl-9" placeholder="Name or code" value={typed} onChange={(e) => setTyped(e.target.value)} />
          </div>
          <Select aria-label="Filter by status" className="w-40" value={status} onChange={(e) => { setStatus(e.target.value); setOffset(0); }}>
            <option value="active">Active</option><option value="exited">Exited</option><option value="">Everyone</option>
          </Select>
        </div>
        <DataState loading={list.isPending} error={list.error} onRetry={() => list.refetch()} empty={rows.length === 0}
          emptyState={<EmptyState icon={<Users className="h-6 w-6" />} title={q || status !== "active" ? "No one matches" : "No employees yet"}
            description="Add employees, give each a salary structure and bank details, then run payroll."
            action={onCreate && !q ? <Button variant="primary" icon={<Plus className="h-4 w-4" />} onClick={onCreate}>Add employee</Button> : undefined} />}>
          <Table>
            <THead><tr><Th>Employee</Th><Th>Type</Th><Th>Joined</Th><Th>State</Th><Th num>Monthly gross</Th><Th>Bank</Th><Th>Status</Th></tr></THead>
            <tbody>
              {rows.map((e) => (
                <Tr key={e.id} interactive onClick={() => onOpen(e.id)} aria-label={`Open ${e.full_name}`}>
                  <Td><span className="font-medium text-ink">{e.full_name}</span> <span className="code text-xs text-ink-3">{e.employee_code}</span>
                    {e.designation && <span className="block text-xs text-ink-3">{e.designation}</span>}</Td>
                  <Td muted>{titleCase(e.employment_type.replace(/_/g, " "))}</Td>
                  <Td>{fmtDate(e.joining_date)}</Td>
                  <Td muted>{e.work_state}</Td>
                  <Td num><Money value={e.monthly_gross_minor} /></Td>
                  <Td>{e.has_bank_details ? <span className="code text-xs">{e.bank_account_masked}</span> : <Badge tone="warn">Missing</Badge>}</Td>
                  <Td><StatusBadge status={e.status} /></Td>
                </Tr>
              ))}
            </tbody>
          </Table>
          <Pagination total={list.data?.total ?? 0} limit={LIMIT} offset={offset} onChange={setOffset} />
        </DataState>
      </Card>
      <EmployeeSheet employeeId={openId} onClose={() => onOpen(null)} />
    </>
  );
}

function EmployeeSheet({ employeeId, onClose }: { employeeId: string | null; onClose: () => void }) {
  const { can, session } = useSession();
  const manage = can("payroll.employees.manage") && session?.role !== "auditor";
  const [dialog, setDialog] = useState<"salary" | "bank" | null>(null);
  const detail = useQuery({ queryKey: payrollKeys.employee(employeeId), queryFn: () => api.get<Employee>(`/payroll/employees/${employeeId}`), enabled: Boolean(employeeId) });
  const salary = useQuery({
    queryKey: payrollKeys.salary(employeeId),
    queryFn: () => api.get<Paged<SalaryRevision> & { current_id: string | null }>(`/payroll/employees/${employeeId}/salary`),
    enabled: Boolean(employeeId),
  });
  const e = detail.data;
  const revisions = salary.data?.items ?? [];
  const current = revisions.find((r) => r.id === salary.data?.current_id) ?? null;
  return (
    <>
      <Sheet open={Boolean(employeeId)} onOpenChange={(o) => { if (!o) onClose(); }} title={e?.full_name ?? "Employee"}
        description={e ? `${e.employee_code}${e.designation ? ` · ${e.designation}` : ""}` : undefined}
        footer={e && manage && e.status === "active" && (
          <>
            <Button icon={<Landmark className="h-4 w-4" />} disabled={e.payroll_locked || e.pending_bank_change} onClick={() => setDialog("bank")}>Change bank details</Button>
            <Button variant="primary" icon={<Wallet className="h-4 w-4" />} disabled={e.payroll_locked} onClick={() => setDialog("salary")}>Revise salary</Button>
          </>
        )}>
        <DataState loading={detail.isPending} error={detail.error} onRetry={() => detail.refetch()} empty={!e} emptyState={null}>
          {e && (
            <div className="space-y-5">
              <div className="flex flex-wrap gap-2">
                <StatusBadge status={e.status} />
                {e.payroll_locked && <Badge tone="warn">Locked by a payroll run awaiting approval</Badge>}
                {e.pending_bank_change && <Badge tone="warn">Bank change awaiting approval</Badge>}
              </div>
              <dl className="grid grid-cols-2 gap-4">
                <Fact label="Type">{titleCase(e.employment_type.replace(/_/g, " "))}</Fact>
                <Fact label="Joined">{fmtDate(e.joining_date)}{e.contract_end_date ? ` · ends ${fmtDate(e.contract_end_date)}` : ""}</Fact>
                <Fact label="Work state">{STATES.find((s) => s.code === e.work_state)?.name ?? e.work_state}</Fact>
                <Fact label="Work email">{e.work_email ?? "—"}</Fact>
                <Fact label="PAN"><span className="code">{e.pan_masked ?? "Not given"}</span></Fact>
                <Fact label="UAN"><span className="code">{e.uan_masked ?? "Not given"}</span></Fact>
                <Fact label="Bank"><span className="code">{e.bank_account_masked ?? "Not given"}</span>{e.bank_name ? ` · ${e.bank_name}` : ""}</Fact>
                <Fact label="Cost centre">{e.cost_center_name ?? "—"}</Fact>
                <Fact label="Statutory cover" className="col-span-2">
                  <span className="flex flex-wrap gap-1.5">
                    {([["PF", e.pf_applicable], ["ESI", e.esi_applicable], ["PT", e.pt_applicable], ["LWF", e.lwf_applicable]] as const).map(([k, on]) => (
                      <Badge key={k} tone={on ? "info" : "neutral"}>{k} {on ? "applies" : "off"}</Badge>
                    ))}
                  </span>
                </Fact>
              </dl>
              <section>
                <h3 className="eyebrow mb-1.5">Salary structure</h3>
                <DataState loading={salary.isPending} error={salary.error} onRetry={() => salary.refetch()} empty={revisions.length === 0}
                  emptyState={<Callout tone="warn">No salary structure yet — this person is skipped by payroll until one is added.</Callout>}>
                  {current && (
                    <dl className="divide-y divide-line/70 rounded-[10px] border border-line text-sm">
                      {current.lines.map((l) => (
                        <div key={l.component_code} className="flex justify-between px-3 py-2"><dt className="text-ink-2">{l.name}{l.is_wage && <span className="ml-1.5 text-xs text-ink-3">wage</span>}</dt><dd><Money value={l.monthly_minor} /></dd></div>
                      ))}
                      <div className="flex justify-between bg-surface-2/60 px-3 py-2 font-medium"><dt>Monthly gross from {fmtDate(current.effective_from)}</dt><dd><Money value={current.monthly_gross_minor} /></dd></div>
                    </dl>
                  )}
                  {revisions.length > 1 && (
                    <ul className="mt-2 space-y-1 text-xs text-ink-3">
                      {revisions.filter((r) => r.id !== current?.id).map((r) => <li key={r.id}>From {fmtDate(r.effective_from)}: {inr(r.monthly_gross_minor)} a month{r.reason ? ` — ${r.reason}` : ""}</li>)}
                    </ul>
                  )}
                </DataState>
              </section>
            </div>
          )}
        </DataState>
      </Sheet>
      {e && dialog === "salary" && <SalaryDialog employee={e} current={current} onClose={() => setDialog(null)} />}
      {e && dialog === "bank" && <BankDialog employee={e} onClose={() => setDialog(null)} />}
    </>
  );
}

interface SalaryLine { key: number; code: string; amount: number | null }

function SalaryDialog({ employee, current, onClose }: { employee: Employee; current: SalaryRevision | null; onClose: () => void }) {
  const queryClient = useQueryClient();
  const components = useQuery({ queryKey: payrollKeys.components, queryFn: () => api.get<Paged<PayComponent>>("/payroll/components"), staleTime: 60_000 });
  const earning = (components.data?.items ?? []).filter((c) => c.kind === "earning" && c.recurring !== false && c.active !== false);
  const [from, setFrom] = useState(todayIST());
  const [reason, setReason] = useState("");
  const [lines, setLines] = useState<SalaryLine[]>(() =>
    current ? current.lines.map((l, i) => ({ key: i, code: l.component_code, amount: l.monthly_minor })) : [{ key: 0, code: "BASIC", amount: null }]);
  const [nextKey, setNextKey] = useState(lines.length + 1);
  const save = useMutation({
    mutationFn: () => api.post(`/payroll/employees/${employee.id}/salary`, {
      effective_from: from, reason: reason.trim() || null, lines: lines.map((l) => ({ component_code: l.code, monthly_minor: l.amount ?? 0 })),
    }),
    onSuccess: () => { void queryClient.invalidateQueries({ queryKey: payrollKeys.all }); toast.success("Salary saved"); onClose(); },
  });
  const errors = formErrors(save.error, ["effective_from", "reason"]);
  const codes = lines.map((l) => l.code);
  const dup = codes.some((c, i) => codes.indexOf(c) !== i);
  const total = lines.reduce((s, l) => s + (l.amount ?? 0), 0);
  const valid = from && !dup && lines.length > 0 && lines.every((l) => l.code && l.amount !== null);
  return (
    <Dialog open size="lg" onOpenChange={(o) => { if (!o && !save.isPending) onClose(); }} title={`Salary for ${employee.full_name}`}
      description="A new revision from the date you choose. Earlier months keep the structure they were paid on."
      footer={<><span className="mr-auto text-sm text-ink-3">Monthly gross <span className="num font-medium text-ink">{inr(total)}</span></span><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" disabled={!valid} loading={save.isPending} onClick={() => save.mutate()}>Save revision</Button></>}>
      <div className="space-y-3">
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Effective from" error={errors.fields.effective_from}>{(p) => <Input {...p} type="date" value={from} onChange={(e) => setFrom(e.target.value)} />}</Field>
          <Field label="Reason" optional error={errors.fields.reason}>{(p) => <Input {...p} value={reason} maxLength={500} onChange={(e) => setReason(e.target.value)} placeholder="Annual increment" />}</Field>
        </div>
        <fieldset className="space-y-2">
          <legend className="eyebrow mb-1">Monthly components</legend>
          {lines.map((l, i) => (
            <div key={l.key} className="grid grid-cols-12 gap-2">
              <Select className="col-span-6" aria-label={`Component ${i + 1}`} value={l.code} onChange={(e) => setLines((ls) => ls.map((x) => (x.key === l.key ? { ...x, code: e.target.value } : x)))}>
                {!earning.some((c) => c.code === l.code) && <option value={l.code}>{l.code}</option>}
                {earning.map((c) => <option key={c.code} value={c.code}>{c.name} ({c.code})</option>)}
              </Select>
              <div className="col-span-5"><MoneyInput aria-label={`Component ${i + 1} monthly amount`} value={l.amount} onValueChange={(v) => setLines((ls) => ls.map((x) => (x.key === l.key ? { ...x, amount: v } : x)))} /></div>
              <Button className="col-span-1" size="icon" variant="ghost" aria-label={`Remove component ${i + 1}`} disabled={lines.length === 1} onClick={() => setLines((ls) => ls.filter((x) => x.key !== l.key))}><Trash2 className="h-4 w-4" /></Button>
            </div>
          ))}
          {dup && <p role="alert" className="text-xs text-neg">Each component may appear only once.</p>}
          <Button size="sm" variant="ghost" icon={<Plus className="h-3.5 w-3.5" />} disabled={lines.length >= 40}
            onClick={() => { setLines((ls) => [...ls, { key: nextKey, code: earning.find((c) => !codes.includes(c.code))?.code ?? "", amount: null }]); setNextKey((k) => k + 1); }}>Add component</Button>
        </fieldset>
        <FormError message={errors.general} />
      </div>
    </Dialog>
  );
}

function BankDialog({ employee, onClose }: { employee: Employee; onClose: () => void }) {
  const queryClient = useQueryClient();
  const [account, setAccount] = useState("");
  const [ifsc, setIfsc] = useState("");
  const [bankName, setBankName] = useState("");
  const [reason, setReason] = useState("");
  const save = useMutation({
    mutationFn: () => api.post<{ approval_status: string }>(`/payroll/employees/${employee.id}/bank-change`, {
      account_number: account.trim(), ifsc: ifsc.trim().toUpperCase(), bank_name: bankName.trim() || null, reason: reason.trim() || null,
    }),
    onSuccess: (r) => {
      void queryClient.invalidateQueries({ queryKey: payrollKeys.all });
      toast.success(r.approval_status === "pending" ? "Sent for approval — a second person must approve" : "Bank details changed");
      onClose();
    },
  });
  const errors = formErrors(save.error, ["account_number", "ifsc", "bank_name", "reason"]);
  const valid = /^[0-9A-Za-z]{6,20}$/.test(account.trim()) && /^[A-Za-z]{4}0[A-Za-z0-9]{6}$/.test(ifsc.trim());
  return (
    <Dialog open onOpenChange={(o) => { if (!o && !save.isPending) onClose(); }} title={`New bank details for ${employee.full_name}`}
      description="Salary bank changes are a common fraud route, so they always go through approval. Confirm the change with the employee by phone first."
      footer={<><LockHint className="mr-auto" /><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" disabled={!valid} loading={save.isPending} onClick={() => save.mutate()}>Request change</Button></>}>
      <div className="space-y-3">
        <Field label="Account number" error={errors.fields.account_number}>{(p) => <Input {...p} className="code" autoComplete="off" value={account} onChange={(e) => setAccount(e.target.value)} />}</Field>
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="IFSC" error={errors.fields.ifsc}>{(p) => <Input {...p} className="code uppercase" autoComplete="off" value={ifsc} onChange={(e) => setIfsc(e.target.value)} placeholder="HDFC0001234" />}</Field>
          <Field label="Bank" optional error={errors.fields.bank_name}>{(p) => <Input {...p} value={bankName} onChange={(e) => setBankName(e.target.value)} />}</Field>
        </div>
        <Field label="Note" optional error={errors.fields.reason}>{(p) => <Input {...p} value={reason} maxLength={500} onChange={(e) => setReason(e.target.value)} />}</Field>
        <FormError message={errors.general} />
      </div>
    </Dialog>
  );
}

export function NewEmployeeDialog({ onClose, onCreated }: { onClose: () => void; onCreated: (id: string) => void }) {
  const queryClient = useQueryClient();
  const [code, setCode] = useState("");
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [designation, setDesignation] = useState("");
  const [type, setType] = useState("permanent");
  const [joined, setJoined] = useState(todayIST());
  const [ends, setEnds] = useState("");
  const [state, setState] = useState("KA");
  const [pan, setPan] = useState("");
  const [uan, setUan] = useState("");
  const create = useMutation({
    mutationFn: () => api.post<Employee>("/payroll/employees", {
      employee_code: code.trim(), full_name: name.trim(), work_email: email.trim() || null, designation: designation.trim() || null,
      employment_type: type, joining_date: joined, contract_end_date: ends || null, work_state: state,
      pan: pan.trim().toUpperCase() || null, uan: uan.trim() || null,
    }),
    onSuccess: (e) => { void queryClient.invalidateQueries({ queryKey: payrollKeys.all }); toast.success("Employee added — add a salary structure next"); onCreated(e.id); },
  });
  const known = ["employee_code", "full_name", "work_email", "designation", "employment_type", "joining_date", "contract_end_date", "work_state", "pan", "uan"];
  const errors = formErrors(create.error, known);
  const valid = code.trim() && name.trim() && joined && state && (type !== "fixed_term" || ends);
  return (
    <Dialog open size="lg" onOpenChange={(o) => { if (!o && !create.isPending) onClose(); }} title="Add employee"
      description="PAN and UAN are encrypted and shown masked. Aadhaar is never collected."
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" disabled={!valid} loading={create.isPending} onClick={() => create.mutate()}>Add employee</Button></>}>
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Full name" error={errors.fields.full_name}>{(p) => <Input {...p} value={name} maxLength={200} onChange={(e) => setName(e.target.value)} autoFocus />}</Field>
        <Field label="Employee code" error={errors.fields.employee_code}>{(p) => <Input {...p} className="code" value={code} maxLength={32} onChange={(e) => setCode(e.target.value)} placeholder="E001" />}</Field>
        <Field label="Work email" optional error={errors.fields.work_email}>{(p) => <Input {...p} type="email" value={email} onChange={(e) => setEmail(e.target.value)} />}</Field>
        <Field label="Designation" optional error={errors.fields.designation}>{(p) => <Input {...p} value={designation} maxLength={120} onChange={(e) => setDesignation(e.target.value)} />}</Field>
        <Field label="Employment type" error={errors.fields.employment_type}>{(p) => <Select {...p} value={type} onChange={(e) => setType(e.target.value)}>{TYPES.map((t) => <option key={t.value} value={t.value}>{t.label}</option>)}</Select>}</Field>
        <Field label="Work state" error={errors.fields.work_state} hint="Decides professional tax and labour welfare fund.">{(p) => <Select {...p} value={state} onChange={(e) => setState(e.target.value)}>{STATES.map((s) => <option key={s.code} value={s.code}>{s.name}</option>)}</Select>}</Field>
        <Field label="Joining date" error={errors.fields.joining_date}>{(p) => <Input {...p} type="date" value={joined} onChange={(e) => setJoined(e.target.value)} />}</Field>
        <Field label="Contract ends" optional={type !== "fixed_term"} error={errors.fields.contract_end_date}>{(p) => <Input {...p} type="date" value={ends} min={joined} onChange={(e) => setEnds(e.target.value)} />}</Field>
        <Field label="PAN" optional error={errors.fields.pan}>{(p) => <Input {...p} className="code uppercase" autoComplete="off" maxLength={10} value={pan} onChange={(e) => setPan(e.target.value)} />}</Field>
        <Field label="UAN" optional error={errors.fields.uan}>{(p) => <Input {...p} className="code" autoComplete="off" inputMode="numeric" maxLength={12} value={uan} onChange={(e) => setUan(e.target.value)} />}</Field>
        <FormError message={errors.general} className="sm:col-span-2" />
      </div>
    </Dialog>
  );
}
