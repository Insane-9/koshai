"use client";

import { useState, type ReactNode } from "react";
import { cn } from "@/lib/cn";
import { factRows, factTable, factText, type FactKind } from "@/lib/plain-facts";

const FIRST_ROWS = 6;

function Text({ name, value }: { name: string; value: unknown }) {
  const { text, kind } = factText(name, value);
  return <span className={cn(NUMERIC.has(kind) && "num", kind === "none" && "text-ink-3", "break-words")}>{text}</span>;
}
const NUMERIC = new Set<FactKind>(["money", "number", "date"]);

function RecordTable({ caption, rows }: { caption: string; rows: Record<string, unknown>[] }) {
  const [all, setAll] = useState(false);
  const { columns, body } = factTable(rows);
  if (columns.length === 0) return null;
  const shown = all ? body : body.slice(0, FIRST_ROWS);
  return (
    <div className="px-3 py-2.5">
      <p className="mb-1.5 text-ink-3">{caption} <span className="num">({rows.length})</span></p>
      <div className="overflow-x-auto rounded-[8px] border border-line">
        <table className="w-full text-[12.5px]">
          <caption className="sr-only">{caption}</caption>
          <thead><tr className="border-b border-line bg-surface-2/60 text-left text-[11px] text-ink-3">
            {columns.map((c) => <th key={c.key} scope="col" className={cn("whitespace-nowrap px-2.5 py-1.5 font-medium", c.right && "text-right")}>{c.label}</th>)}
          </tr></thead>
          <tbody>
            {shown.map((row, i) => (
              <tr key={i} className="border-b border-line/60 align-top last:border-0">
                {columns.map((c) => <td key={c.key} className={cn("px-2.5 py-1.5 text-ink", c.right && "whitespace-nowrap text-right")}><Text name={c.key} value={row[c.key]} /></td>)}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {body.length > FIRST_ROWS && (
        <button type="button" onClick={() => setAll(!all)} className="mt-1.5 text-[12.5px] font-medium text-accent hover:underline">{all ? "Show fewer" : `Show all ${body.length}`}</button>
      )}
    </div>
  );
}

/** Any record from the server as plain rows: words, rupees and dates. Nobody should have to read JSON. */
export function PlainFacts({ data, className, empty = null }: { data: Record<string, unknown> | null | undefined; className?: string; empty?: ReactNode }) {
  const rows = factRows(data ?? {});
  if (rows.length === 0) return <>{empty}</>;
  return (
    <div className={cn("divide-y divide-line/70 rounded-[10px] border border-line text-[13px]", className)}>
      {rows.map(({ key, label, value, shape }) => (
        shape === "table" ? <RecordTable key={key} caption={label} rows={value as Record<string, unknown>[]} />
          : shape === "group" ? (
            <div key={key} className="px-3 py-2.5"><p className="mb-1.5 text-ink-3">{label}</p><PlainFacts data={value as Record<string, unknown>} /></div>
          ) : (
            <div key={key} className="flex justify-between gap-4 px-3 py-1.5">
              <span className="shrink-0 text-ink-3">{label}</span><span className="min-w-0 text-right text-ink"><Text name={key} value={value} /></span>
            </div>
          )
      ))}
    </div>
  );
}
