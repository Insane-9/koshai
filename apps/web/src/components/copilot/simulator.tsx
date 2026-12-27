"use client";

import { useMutation } from "@tanstack/react-query";
import { ArrowRight, FlaskConical } from "lucide-react";
import { useState, type ReactNode } from "react";
import { toast } from "sonner";
import { RuleBadge, uniqueRules } from "@/components/commerce/shared";
import { Button } from "@/components/ui/button";
import { Badge, Callout, Card, CardBody, CardHeader } from "@/components/ui/card";
import { Checkbox, Field, Input, MoneyInput, Select } from "@/components/ui/input";
import { Segmented } from "@/components/ui/overlay";
import { Money } from "@/components/ui/table";
import { VoiceForm } from "@/components/voice/voice-form";
import { api, errorMessage } from "@/lib/api";
import { fmtMonth } from "@/lib/format";
import { STATES } from "@/lib/india";
import type { Obligation, RunwaySide, SimulationResult } from "./types";

type Kind = "hire" | "turnover" | "fundraise";

const BREAKDOWN_LABEL: Record<string, string> = {
  epf_minor: "EPF (employer)",
  eps_minor: "EPS",
  edli_minor: "EDLI",
  epf_admin_minor: "EPF admin charges",
  esi_minor: "ESI (employer)",
  lwf_minor: "Labour welfare fund",
  gratuity_accrual_minor: "Gratuity accrual",
};

/** "What if" scenarios: hiring, a turnover jump, or a fundraise — each against today's books. */
export function Simulator() {
  const [kind, setKind] = useState<Kind>("hire");
  const [count, setCount] = useState("1");
  const [gross, setGross] = useState<number | null>(null);
  const [state, setState] = useState("");
  const [employment, setEmployment] = useState("permanent");
  const [turnover, setTurnover] = useState<number | null>(null);
  const [raise, setRaise] = useState<number | null>(null);
  const [foreign, setForeign] = useState(false);
  const [result, setResult] = useState<SimulationResult | null>(null);

  const countN = Number(count);
  const valid =
    kind === "hire" ? Number.isInteger(countN) && countN >= 1 && countN <= 1000 && (gross ?? 0) > 0
    : kind === "turnover" ? turnover !== null && turnover >= 0
    : (raise ?? 0) > 0;

  const run = useMutation({
    mutationFn: () =>
      api.post<SimulationResult>("/copilot/simulate", {
        kind,
        ...(kind === "hire" && { hire: { count: countN, monthly_gross_minor: gross, state: state || null, employment_type: employment } }),
        ...(kind === "turnover" && { annual_turnover_minor: turnover }),
        ...(kind === "fundraise" && { fundraise: { amount_minor: raise, foreign_investors: foreign } }),
      }),
    onSuccess: setResult,
    onError: (e) => toast.error(errorMessage(e)),
  });

  return (
    <div className="grid gap-6 lg:grid-cols-[340px_1fr]">
      <Card>
        <CardHeader title="Scenario" description="Nothing is saved or posted — this only reads your books." />
        <CardBody>
          <VoiceForm title="What if">
          <form
            className="space-y-4"
            onSubmit={(e) => {
              e.preventDefault();
              if (valid) run.mutate();
            }}
          >
            <Segmented<Kind>
              value={kind}
              onChange={(k) => { setKind(k); setResult(null); }}
              options={[{ value: "hire", label: "Hire" }, { value: "turnover", label: "Turnover" }, { value: "fundraise", label: "Fundraise" }]}
            />
            {kind === "hire" && (
              <>
                <Field label="People to hire">{(p) => <Input {...p} inputMode="numeric" value={count} onChange={(e) => setCount(e.target.value)} />}</Field>
                <Field label="Monthly gross per person">{(p) => <MoneyInput {...p} value={gross} onValueChange={setGross} />}</Field>
                <Field label="Work state" optional hint="Changes professional tax and labour welfare fund.">
                  {(p) => (
<Select {...p} value={state} onChange={(e) => setState(e.target.value)}>
                    <option value="">Same as the entity</option>
                    {STATES.map((s) => <option key={s.code} value={s.code}>{s.name}</option>)}
                  </Select>
)}
                </Field>
                <Field label="Employment type">
                  {(p) => (
<Select {...p} value={employment} onChange={(e) => setEmployment(e.target.value)}>
                    <option value="permanent">Permanent</option>
                    <option value="fixed_term">Fixed term</option>
                    <option value="contract">Contract</option>
                    <option value="intern">Intern</option>
                  </Select>
)}
                </Field>
              </>
            )}
            {kind === "turnover" && (
              <Field label="Annual turnover" hint="Thresholds for GST, tax audit and e-invoicing switch on this number.">
                {(p) => <MoneyInput {...p} value={turnover} onValueChange={setTurnover} />}
              </Field>
            )}
            {kind === "fundraise" && (
              <>
                <Field label="Amount raised">{(p) => <MoneyInput {...p} value={raise} onValueChange={setRaise} />}</Field>
                <label className="flex items-center gap-2 text-sm text-ink-2">
                  <Checkbox checked={foreign} onChange={(e) => setForeign(e.target.checked)} />
                  Includes foreign investors (FEMA reporting)
                </label>
              </>
            )}
            <Button type="submit" variant="primary" className="w-full" icon={<FlaskConical className="h-4 w-4" />} loading={run.isPending} disabled={!valid}>
              Run scenario
            </Button>
          </form>
          </VoiceForm>
        </CardBody>
      </Card>

      <div className="space-y-4">
        {!result ? (
          <Card className="grid min-h-[260px] place-items-center p-8 text-center text-sm text-ink-3">
            Pick a scenario and run it to see the cost, runway and the filings it starts or stops.
          </Card>
        ) : (
          <SimulationView result={result} />
        )}
      </div>
    </div>
  );
}

function Stat({ label, children, sub }: { label: string; children: ReactNode; sub?: ReactNode }) {
  return (
    <div className="rounded-[12px] border border-line bg-surface p-4">
      <div className="eyebrow">{label}</div>
      <div className="num mt-1 text-xl text-ink">{children}</div>
      {sub && <div className="mt-0.5 text-xs text-ink-3">{sub}</div>}
    </div>
  );
}

function runwayText(side: RunwaySide) {
  if (side.runway_status === "nothing_recorded") return "Nothing recorded yet";
  if (side.runway_status === "not_burning_cash") return "Not burning cash";
  if (side.runway_status === "out_of_cash") return "Out of cash";
  return side.runway_months ? `${Number(side.runway_months).toFixed(1)} months` : "—";
}

function SimulationView({ result }: { result: SimulationResult }) {
  const rules = uniqueRules([...(result.cost?.rule_citations ?? []), ...result.obligations.starts.flatMap((o) => (o.citation ? [o.citation] : []))]);
  return (
    <>
      {result.cost && (
        <Card>
          <CardHeader title={`Hiring ${result.cost.total.count}`} description={result.headcount ? `Headcount ${result.headcount.before} → ${result.headcount.after}` : undefined} />
          <CardBody className="space-y-4">
            <div className="grid gap-3 sm:grid-cols-3">
              <Stat label="Monthly cost to company" sub={<>Gross <Money value={result.cost.total.monthly_gross_minor} /></>}><Money value={result.cost.total.monthly_cost_to_company_minor} /></Stat>
              <Stat label="Annual cost to company"><Money value={result.cost.total.annual_cost_to_company_minor} /></Stat>
              <Stat label="Take-home per person" sub="Monthly, after employee deductions"><Money value={result.cost.per_employee.monthly_net_pay_minor} /></Stat>
            </div>
            <div>
              <p className="mb-2 text-[13px] font-medium text-ink">Employer statutory cost per person, monthly</p>
              <dl className="grid gap-x-6 gap-y-1 text-[13px] sm:grid-cols-2">
                {Object.entries(result.cost.employer_statutory_breakdown).filter(([k]) => k !== "total_minor").map(([k, v]) => (
                  <div key={k} className="flex justify-between border-b border-line/60 py-1">
                    <dt className="text-ink-2">{BREAKDOWN_LABEL[k] ?? k.replace(/_minor$/, "").replace(/_/g, " ")}</dt>
                    <dd className="num text-ink"><Money value={v} /></dd>
                  </div>
                ))}
                <div className="flex justify-between py-1 font-medium"><dt>Total</dt><dd className="num"><Money value={result.cost.employer_statutory_breakdown.total_minor ?? 0} /></dd></div>
              </dl>
              {!result.cost.esi.covered && result.cost.esi.reason === "above_threshold" && <p className="mt-2 text-xs text-ink-3">ESI does not apply: the wage is above the coverage ceiling.</p>}
            </div>
            {result.cost.warnings.length > 0 && <Callout tone="warn" title="Check before you hire"><ul className="list-disc pl-4">{result.cost.warnings.map((w) => <li key={w}>{w}</li>)}</ul></Callout>}
          </CardBody>
        </Card>
      )}

      {result.turnover && (
        <Card className="p-4">
          <div className="flex flex-wrap items-center gap-3 text-sm">
            <span className="eyebrow">Turnover</span>
            <Money value={result.turnover.before_minor} /> <ArrowRight className="h-4 w-4 text-ink-3" aria-label="becomes" /> <span className="font-medium"><Money value={result.turnover.after_minor} /></span>
            <span className="text-xs text-ink-3">Today’s figure: {result.turnover.source}</span>
          </div>
        </Card>
      )}

      {result.runway && (
        <Card>
          <CardHeader title="Runway" description="Cash and bank balance ÷ average monthly net burn." />
          <CardBody className="grid gap-3 sm:grid-cols-2">
            <Stat label="Today" sub={<>Cash <Money value={result.runway.baseline.cash_minor} /> · burn <Money value={result.runway.baseline.net_burn_minor} />/mo</>}>{runwayText(result.runway.baseline)}</Stat>
            <Stat
              label="With this scenario"
              sub={<>Cash <Money value={result.runway.scenario.cash_minor} /> · burn <Money value={result.runway.scenario.net_burn_minor} />/mo{result.runway.scenario.projection.cash_out_month ? <> · runs out {fmtMonth(result.runway.scenario.projection.cash_out_month)}</> : null}</>}
            >
              {runwayText(result.runway.scenario)}
            </Stat>
          </CardBody>
        </Card>
      )}

      <Card>
        <CardHeader title="Filings that change" description="Compared with the obligations that apply today." />
        <CardBody className="grid gap-4 sm:grid-cols-2">
          <ObligationList title="Starts" tone="warn" items={result.obligations.starts} empty="No new filings." />
          <ObligationList title="Stops" tone="pos" items={result.obligations.stops} empty="Nothing stops." />
        </CardBody>
      </Card>

      {result.ca_checklist.length > 0 && (
        <Card className="p-4">
          <p className="text-[13px] font-medium text-ink">Confirm with your CA</p>
          <ul className="mt-1 list-disc space-y-0.5 pl-4 text-[13px] text-ink-2">{result.ca_checklist.map((c) => <li key={c}>{c}</li>)}</ul>
          {rules.length > 0 && <div className="mt-3 flex flex-wrap gap-1.5">{rules.map((r) => <RuleBadge key={r.rule_id} rule={r} />)}</div>}
        </Card>
      )}
      <p className="text-xs text-ink-3">{result.disclaimer}</p>
    </>
  );
}

function ObligationList({ title, tone, items, empty }: { title: string; tone: "warn" | "pos"; items: Obligation[]; empty: string }) {
  return (
    <div>
      <p className="mb-2 flex items-center gap-2 text-[13px] font-medium text-ink">{title} <Badge tone={tone}>{items.length}</Badge></p>
      {items.length === 0 ? (
        <p className="text-[13px] text-ink-3">{empty}</p>
      ) : (
        <ul className="space-y-2">
          {items.map((o) => (
            <li key={o.rule_key} className="rounded-[10px] border border-line bg-surface-2/50 p-3 text-[13px]">
              <div className="flex items-start justify-between gap-2">
                <span className="font-medium text-ink">{o.title}</span>
                {o.applicability === "to_confirm" && <Badge tone="warn">To confirm</Badge>}
              </div>
              {o.basis && <p className="mt-1 text-xs text-ink-3">{o.basis}</p>}
              {o.reasons.length > 0 && <p className="mt-1 text-xs text-warn">{o.reasons.join(" ")}</p>}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
