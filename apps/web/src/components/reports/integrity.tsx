import { ShieldAlert, ShieldCheck } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";
import { inr } from "@/lib/format";

/**
 * The statement's own proof, straight from the API's `checks`. Green when it ties out; a red
 * alert naming the difference when it does not. It prints with the statement.
 */
export function IntegrityStrip({
  ok, title, detail, failTitle, difference, facts,
}: {
  ok: boolean;
  /** e.g. "Balanced" */
  title: string;
  /** e.g. "Total debits equal total credits" */
  detail: string;
  /** e.g. "Trial balance does not balance" */
  failTitle: string;
  /** `checks.difference_minor` */
  difference: number;
  /** The figures being compared, shown on the right. */
  facts: { label: string; value: ReactNode }[];
}) {
  if (!ok) {
    return (
      <div role="alert" data-print-keep className="flex flex-wrap items-start gap-x-4 gap-y-2 rounded-[12px] border border-neg/40 bg-neg-soft px-4 py-3">
        <ShieldAlert className="mt-0.5 h-5 w-5 shrink-0 text-neg" aria-hidden="true" />
        <div className="min-w-0 flex-1 basis-64">
          <div className="text-[14px] font-semibold text-neg">{failTitle} — off by <span className="num whitespace-nowrap">{inr(Math.abs(difference))}</span></div>
          <p className="mt-0.5 text-[13px] leading-relaxed text-ink-2">
            A sealed double-entry ledger should never produce this. Do not rely on this statement:{" "}
            <Link href="/ledger" className="font-medium text-ink underline underline-offset-2 print:no-underline">open the Journal and run Verify chain</Link>, then contact support with the result.
          </p>
        </div>
        <Facts facts={facts} />
      </div>
    );
  }
  return (
    <div role="status" data-print-keep className="flex flex-wrap items-center gap-x-4 gap-y-2 rounded-[12px] border border-pos/25 bg-pos-soft px-4 py-2.5">
      <ShieldCheck className="h-5 w-5 shrink-0 text-pos" aria-hidden="true" />
      <div className="min-w-0 flex-1 basis-56 text-[13.5px] text-ink">
        <span className="font-semibold text-pos">{title}</span>
        <span className="text-ink-2"> · {detail}</span>
      </div>
      <Facts facts={facts} />
    </div>
  );
}

function Facts({ facts }: { facts: { label: string; value: ReactNode }[] }) {
  return (
    <dl className="flex flex-wrap gap-x-6 gap-y-1 text-[12.5px]">
      {facts.map((fact) => (
        <div key={fact.label} className="flex items-baseline gap-2">
          <dt className="text-ink-3">{fact.label}</dt>
          <dd className="num whitespace-nowrap font-medium text-ink">{fact.value}</dd>
        </div>
      ))}
    </dl>
  );
}
