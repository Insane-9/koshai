"use client";

import { Plus, UserPlus } from "lucide-react";
import { Suspense, useState, type ReactNode } from "react";
import { useUrlState } from "@/components/control/shared";
import { EmployeesTab, NewEmployeeDialog } from "@/components/payroll/employees";
import { MyPayslipsTab, RulesTab } from "@/components/payroll/rules";
import { NewRunDialog, RunsTab } from "@/components/payroll/runs";
import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/overlay";
import { Page, PageHeader } from "@/components/ui/page";
import { useSession } from "@/lib/session";

type TabValue = "runs" | "employees" | "rules" | "mine";

function Payroll() {
  const { can, session } = useSession();
  const url = useUrlState();
  const [creating, setCreating] = useState<"run" | "employee" | null>(null);
  const readOnly = session?.role === "auditor";
  const reader = can("payroll.read");
  const mayRun = !readOnly && can("payroll.run.manage");
  const mayHire = !readOnly && can("payroll.employees.manage");

  const tabs: { value: TabValue; label: string; render: () => ReactNode }[] = [
    ...(reader ? [
      { value: "runs" as const, label: "Runs", render: () => <RunsTab openId={url.get("run")} onOpen={(id) => url.set({ run: id })} onCreate={mayRun ? () => setCreating("run") : null} /> },
      { value: "employees" as const, label: "Employees", render: () => <EmployeesTab openId={url.get("employee")} onOpen={(id) => url.set({ employee: id })} onCreate={mayHire ? () => setCreating("employee") : null} /> },
      { value: "rules" as const, label: "Statutory rules", render: () => <RulesTab /> },
    ] : []),
    ...(can("payroll.self") ? [{ value: "mine" as const, label: "My payslips", render: () => <MyPayslipsTab openId={url.get("payslip")} onOpen={(id) => url.set({ payslip: id })} /> }] : []),
  ];
  const fallback = tabs[0]?.value ?? "runs";
  const tab = tabs.find((t) => t.value === url.get("tab"))?.value ?? fallback;

  return (
    <Page>
      <PageHeader eyebrow="People" title="Payroll"
        description="Monthly runs with effective-dated statutory rules, maker-checker approval, one journal per run, and masked identifiers."
        actions={<>
          {mayHire && <Button icon={<UserPlus className="h-4 w-4" />} onClick={() => setCreating("employee")}>Add employee</Button>}
          {mayRun && <Button variant="primary" icon={<Plus className="h-4 w-4" />} onClick={() => setCreating("run")}>New run</Button>}
        </>} />
      {tabs.length === 0 ? (
        <p className="text-sm text-ink-3">Your role does not include payroll.</p>
      ) : (
        <Tabs value={tab} onValueChange={(v) => url.set({ tab: v === fallback ? null : v, run: null, employee: null, payslip: null })}>
          <TabsList className="mb-5" aria-label="Payroll sections">
            {tabs.map((t) => <TabsTrigger key={t.value} value={t.value}>{t.label}</TabsTrigger>)}
          </TabsList>
          {tabs.map((t) => <TabsContent key={t.value} value={t.value} className="animate-rise outline-none">{tab === t.value ? t.render() : null}</TabsContent>)}
        </Tabs>
      )}
      {creating === "run" && <NewRunDialog onClose={() => setCreating(null)} onCreated={(id) => { setCreating(null); url.set({ tab: null, run: id }); }} />}
      {creating === "employee" && <NewEmployeeDialog onClose={() => setCreating(null)} onCreated={(id) => { setCreating(null); url.set({ tab: "employees", employee: id }); }} />}
    </Page>
  );
}

export default function PayrollPage() {
  return <Suspense><Payroll /></Suspense>;
}
