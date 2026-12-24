"use client";

import { keepPreviousData, useMutation, useQuery } from "@tanstack/react-query";
import { FlaskConical, ShieldCheck } from "lucide-react";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Badge, Callout } from "@/components/ui/card";
import { Textarea } from "@/components/ui/input";
import { PlainFacts } from "@/components/ui/plain-facts";
import { api, ApiError, errorMessage } from "@/lib/api";
import { useDebounced } from "@/lib/use-debounced";
import { eventLabel, type DryRun, type Problem, type Rendering, type Validation } from "./types";

export function parseDefinition(text: string): { value: Record<string, unknown> | null; error: string | null } {
  try {
    const value: unknown = JSON.parse(text);
    if (!value || typeof value !== "object" || Array.isArray(value)) return { value: null, error: "The definition must be a JSON object." };
    return { value: value as Record<string, unknown>, error: null };
  } catch (e) {
    return { value: null, error: `Not valid JSON: ${e instanceof Error ? e.message : "parse error"}` };
  }
}

/** An event this rule would react to: an amount just past its limit, or the kind of entry it asks for. */
export function exampleFor(definition: Record<string, unknown> | null): Record<string, string | number> {
  const where = (definition?.trigger as { where?: unknown } | undefined)?.where;
  const out: Record<string, string | number> = {};
  if (typeof where !== "string") return out;
  for (const [, field, sign, raw] of where.matchAll(/event\.payload\.(\w+)\s*(>=|<=|==|>|<)\s*("[^"]*"|'[^']*'|\d+)/g)) {
    if (!field || !raw) continue;
    const n = Number(raw);
    out[field] = Number.isNaN(n) ? raw.slice(1, -1) : sign?.startsWith(">") ? Math.round(n * 1.2) : sign?.startsWith("<") ? Math.round(n * 0.8) : n;
  }
  return out;
}

export function problemsOf(error: unknown): Problem[] {
  if (!(error instanceof ApiError)) return [];
  return ((error.details as { problems?: Problem[] } | null)?.problems ?? []);
}

/** Plain-language reading of a definition: what triggers it and what each step does. */
export function RenderingView({ rendering }: { rendering: Rendering }) {
  return (
    <div className="space-y-2 rounded-[10px] border border-line bg-surface-2/50 p-3 text-[13px]">
      <p className="font-medium text-ink">{rendering.trigger}</p>
      <ol className="list-decimal space-y-0.5 pl-5 text-ink-2">{rendering.steps.map((s) => <li key={s.id}>{s.text}</li>)}</ol>
      {rendering.required_permissions.length > 0 && (
        <p className="flex items-center gap-1.5 text-xs text-ink-3"><ShieldCheck className="h-3.5 w-3.5" />It can only do what its owner is allowed to do.</p>
      )}
      {rendering.warnings.map((w) => <p key={w} className="text-xs text-warn">{w}</p>)}
    </div>
  );
}

export function ProblemList({ problems }: { problems: Problem[] }) {
  if (problems.length === 0) return null;
  return (
    <Callout tone="neg" title="Fix these before saving">
      <ul className="list-disc pl-4">{problems.map((p, i) => <li key={i}>{p.step ? <span className="code mr-1">{p.step}</span> : null}{p.message}</li>)}</ul>
    </Callout>
  );
}

/**
 * What a rule does, in plain words, with "Try it" against a sample event (nothing is changed).
 * The code behind it stays folded away for the few who want to edit it by hand.
 */
export function DefinitionEditor({ text, onChange, dryRunPath = "/platform/workflows/dry-run", startOpen = false }: {
  text: string; onChange: (text: string) => void; dryRunPath?: string; startOpen?: boolean;
}) {
  const [own, setOwn] = useState<string | null>(null); // an example typed by hand
  const parsed = parseDefinition(text);
  const sample = own ?? JSON.stringify(exampleFor(parsed.value));
  const sampleParsed = parseDefinition(sample);
  const settled = useDebounced(text, 400);
  const check = useQuery({
    queryKey: ["workflow-reading", settled],
    queryFn: () => api.post<Validation>("/platform/workflows/validate", { definition: parseDefinition(settled).value }),
    enabled: parseDefinition(settled).value !== null,
    retry: false,
    placeholderData: keepPreviousData,
  });
  const dry = useMutation({ mutationFn: () => api.post<DryRun>(dryRunPath, { definition: parsed.value, sample: { payload: sampleParsed.value ?? {} } }) });
  const failure = check.error ?? dry.error;
  const problems = problemsOf(failure);
  return (
    <div className="space-y-3">
      {check.data && !check.error && <RenderingView rendering={check.data.rendering} />}
      <ProblemList problems={problems} />
      {failure && problems.length === 0 && <p role="alert" className="text-xs text-neg">{errorMessage(failure)}</p>}
      <div className="flex flex-wrap items-center gap-3">
        <Button size="sm" icon={<FlaskConical className="h-3.5 w-3.5" />} disabled={!parsed.value || !sampleParsed.value || Boolean(check.error)} loading={dry.isPending} onClick={() => dry.mutate()}>Try it</Button>
        <span className="text-xs text-ink-3">Shows what would happen. Nothing is sent or changed.</span>
      </div>
      {dry.data && (
        <div className="space-y-2">
          <Callout tone={dry.data.matches ? "pos" : "neutral"} title={dry.data.matches ? "It would run" : "It would not run for this example"}>
            {dry.data.reason ?? "This is what each step would do."}
          </Callout>
          <div><p className="mb-1 text-xs text-ink-3">The example</p><PlainFacts data={dry.data.event.payload} /></div>
          <ul className="space-y-1.5">
            {dry.data.steps.map((s) => (
              <li key={s.id} className="rounded-[10px] border border-line px-3 py-2 text-[13px]">
                <div className="flex flex-wrap items-center gap-2"><span className="font-medium text-ink">{eventLabel(s.action)}</span>
                  <Badge tone={s.would_run ? "pos" : "neutral"}>{s.would_run ? "Would run" : "Would skip"}</Badge>
                  {!s.permission_ok && <Badge tone="neg">The owner’s role does not allow this</Badge>}</div>
                {s.reason && <p className="mt-0.5 text-xs text-ink-3">{s.reason}</p>}
                <PlainFacts data={s.params as Record<string, unknown> | null} className="mt-1.5" />
              </li>
            ))}
          </ul>
        </div>
      )}
      <details className="rounded-[10px] border border-line" open={startOpen}>
        <summary className="cursor-pointer px-3 py-2 text-[13px] text-ink-3 hover:text-ink">For developers: edit the rule as code</summary>
        <div className="space-y-2 border-t border-line p-3" data-no-voice>
          <Textarea aria-label="Workflow definition (JSON)" className="code min-h-56 text-xs" spellCheck={false} value={text}
            onChange={(e) => { onChange(e.target.value); dry.reset(); }} aria-invalid={Boolean(parsed.error)} />
          {parsed.error && <p role="alert" className="text-xs text-neg">{parsed.error}</p>}
          <label className="flex items-center gap-2 text-xs text-ink-3">Example to try it with
            <input aria-label="Sample event payload (JSON)" className="code h-8 flex-1 rounded-[7px] border border-line-strong bg-surface px-2 text-xs text-ink" value={sample} onChange={(e) => setOwn(e.target.value)} />
          </label>
        </div>
      </details>
    </div>
  );
}
