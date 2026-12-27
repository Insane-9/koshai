"use client";

import { Problem } from "@/components/report/problem";
import { ArrowRight, Boxes, Check, Cloud, Factory, Palette, ShoppingBag } from "lucide-react";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState, type FormEvent } from "react";
import { toast } from "sonner";
import { Wordmark } from "@/components/brand";
import { ThemeMenu } from "@/components/theme-menu";
import { Button } from "@/components/ui/button";
import { Field, Input, Select } from "@/components/ui/input";
import { api, errorMessage } from "@/lib/api";
import { cn } from "@/lib/cn";
import { ENTITY_TYPES, STATES } from "@/lib/india";
import { useSession } from "@/lib/session";

const TEMPLATES = [
  { value: "saas", label: "SaaS / software", icon: Cloud, blurb: "Subscriptions, hosting as cost of revenue, deferred revenue." },
  { value: "agency", label: "Agency / services", icon: Palette, blurb: "Retainers and projects, freelancer costs, TDS on receipts." },
  { value: "d2c", label: "D2C / e-commerce", icon: ShoppingBag, blurb: "Online sales, returns, shipping, marketplace fees." },
  { value: "manufacturing", label: "Manufacturing", icon: Factory, blurb: "Raw materials, WIP, finished goods, overheads." },
  { value: "other", label: "Something else", icon: Boxes, blurb: "A clean general-purpose Indian chart of accounts." },
] as const;

function Onboarding() {
  const router = useRouter();
  const params = useSearchParams();
  const { session, loading, refresh, signOut } = useSession();
  const [name, setName] = useState("");
  const [entityType, setEntityType] = useState("pvt_ltd");
  const [state, setState] = useState("KA");
  const [industry, setIndustry] = useState<(typeof TEMPLATES)[number]["value"]>("saas");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const creatingAnother = params.get("new") === "1";

  useEffect(() => {
    if (loading) return;
    if (!session) router.replace("/login?next=/onboarding");
    else if (session.workspace && !creatingAnother) router.replace("/home");
  }, [loading, session, creatingAnother, router]);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api.post("/onboarding/workspace", { name, entity_type: entityType, state_code: state, industry });
      await refresh();
      toast.success("Your books are open", { description: "Chart of accounts and the current financial year are ready." });
      router.replace("/home?welcome=1");
    } catch (err) {
      setError(errorMessage(err));
      setBusy(false);
    }
  };

  if (loading || !session) return null;
  const firstName = session.user.full_name.split(" ")[0];

  return (
    <div className="ledger-rule min-h-dvh bg-bg">
      <header className="flex items-center justify-between px-6 py-5">
        <Wordmark />
        <div className="flex items-center gap-3">
          <ThemeMenu />
          <button type="button" onClick={() => void signOut()} className="text-[13px] text-ink-3 hover:text-ink">Sign out</button>
        </div>
      </header>
      <main id="main" className="mx-auto max-w-2xl px-6 pb-20 pt-6">
        <div className="animate-rise">
          <p className="eyebrow mb-2">{creatingAnother ? "New workspace" : "Step 2 of 2"}</p>
          <h1 className="display text-[40px] leading-[1.05] text-ink">{creatingAnother ? "Open another set of books" : `Welcome, ${firstName}. Let’s open your books.`}</h1>
          <p className="mt-3 max-w-lg text-[15px] leading-relaxed text-ink-3">
            Four answers. We create your legal entity, a chart of accounts and the current financial year — you can change any of it later.
          </p>
        </div>

        <form onSubmit={submit} className="mt-9 space-y-7 rounded-[18px] border border-line bg-surface p-6 shadow-md animate-rise sm:p-8" noValidate>
          <Field label="What is the business called?" hint="Use the registered name if you have one.">
            {(props) => <Input {...props} value={name} onChange={(e) => setName(e.target.value)} placeholder="Acme Labs Private Limited" autoFocus className="h-11 text-[15px]" maxLength={200} />}
          </Field>

          <div className="grid gap-5 sm:grid-cols-2">
            <Field label="How is it registered?">
              {(props) => (
                <Select {...props} value={entityType} onChange={(e) => setEntityType(e.target.value)} className="h-11">
                  {ENTITY_TYPES.map((t) => <option key={t.value} value={t.value}>{t.label}</option>)}
                </Select>
              )}
            </Field>
            <Field label="Home state" hint="Decides CGST/SGST vs IGST and state-level payroll rules.">
              {(props) => (
                <Select {...props} value={state} onChange={(e) => setState(e.target.value)} className="h-11">
                  {STATES.map((s) => <option key={s.code} value={s.code}>{s.name}</option>)}
                </Select>
              )}
            </Field>
          </div>

          <fieldset>
            <legend className="mb-2 text-[13px] font-medium text-ink-2">What kind of business is it?</legend>
            <div className="grid gap-2.5 sm:grid-cols-2" role="radiogroup">
              {TEMPLATES.map((t) => {
                const selected = industry === t.value;
                return (
                  <button key={t.value} type="button" role="radio" aria-checked={selected} onClick={() => setIndustry(t.value)}
                    className={cn("relative flex items-start gap-3 rounded-[12px] border p-3.5 text-left transition-colors",
                      selected ? "border-accent bg-accent-soft/50 ring-1 ring-accent" : "border-line-strong hover:border-ink-3")}>
                    <t.icon className={cn("mt-0.5 h-5 w-5 shrink-0", selected ? "text-accent" : "text-ink-3")} strokeWidth={1.8} />
                    <span>
                      <span className="block text-sm font-medium text-ink">{t.label}</span>
                      <span className="mt-0.5 block text-[12.5px] leading-snug text-ink-3">{t.blurb}</span>
                    </span>
                    {selected && <Check className="absolute right-3 top-3 h-4 w-4 text-accent" />}
                  </button>
                );
              })}
            </div>
          </fieldset>

          {error && <Problem className="text-[13px] text-neg">{error}</Problem>}
          <div className="flex items-center justify-between gap-4 border-t border-line pt-5">
            <p className="text-xs text-ink-3">Financial year: 1 April – 31 March · Currency: INR</p>
            <Button type="submit" variant="primary" size="lg" loading={busy} disabled={name.trim().length === 0}>
              Open my books <ArrowRight className="h-4 w-4" />
            </Button>
          </div>
        </form>
      </main>
    </div>
  );
}

export default function OnboardingPage() {
  return <Suspense><Onboarding /></Suspense>;
}
