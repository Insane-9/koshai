"use client";

import { ArrowRight, Search } from "lucide-react";
import Link from "next/link";
import { useMemo, useState } from "react";
import { findTopics, GUIDE, type Topic } from "@/lib/guide";

function TopicBlock({ topic: t }: { topic: Topic }) {
  return (
    <article id={t.id} className="scroll-mt-6 border-t border-line py-8 first-of-type:border-t-0 first-of-type:pt-0">
      <h3 className="text-[22px] font-semibold leading-snug tracking-tight text-ink">{t.title}</h3>
      <p className="mt-1 text-[16px] text-ink-2">{t.gain}</p>
      {t.steps && (
        <ol className="mt-5 space-y-3">
          {t.steps.map((step, i) => (
            <li key={step} className="flex gap-3 text-[15.5px] leading-relaxed text-ink"><span className="num w-5 shrink-0 text-right font-semibold text-accent">{i + 1}</span><span className="max-w-[62ch]">{step}</span></li>
          ))}
        </ol>
      )}
      {t.say && (
        <div className="mt-5">
          <p className="text-[13.5px] text-ink-3">Try saying</p>
          <ul className="mt-2 flex flex-wrap gap-2">{t.say.map((s) => <li key={s} className="rounded-[14px] rounded-br-[4px] border border-accent-line bg-accent-soft px-3.5 py-2 text-[14.5px] text-ink">{s}</li>)}</ul>
        </div>
      )}
      {t.tip && <p className="mt-5 max-w-[66ch] text-[14.5px] leading-relaxed text-ink-2">{t.tip}</p>}
      {t.open && <Link href={t.open.href} className="mt-4 inline-flex h-10 items-center gap-1.5 text-[14.5px] font-medium text-accent hover:underline print:hidden">{t.open.label}<ArrowRight className="h-4 w-4" aria-hidden="true" /></Link>}
    </article>
  );
}

export function GuideBody() {
  const [query, setQuery] = useState("");
  const chapters = useMemo(() => findTopics(query), [query]);
  return (
    <>
      <div className="mt-8 flex max-w-[560px] items-center gap-3 rounded-[12px] border border-line-strong bg-surface px-4 focus-within:border-ink print:hidden">
        <Search className="h-4.5 w-4.5 shrink-0 text-ink-3" aria-hidden="true" />
        <input type="search" value={query} onChange={(e) => setQuery(e.target.value)} aria-label="Search the guide" placeholder="Search: GST, payslip, WhatsApp" className="h-12 min-w-0 flex-1 bg-transparent text-[16px] text-ink outline-none placeholder:text-ink-3" />
      </div>
      <div className="mt-12 grid gap-12 lg:grid-cols-[230px_minmax(0,1fr)] lg:gap-16">
        <nav aria-label="Contents" className="max-lg:hidden print:hidden">
          <div className="sticky top-6 max-h-[calc(100dvh-3rem)] space-y-5 overflow-y-auto pb-6">
            {GUIDE.map((c) => (
              <div key={c.title}>
                <p className="text-[14px] font-semibold text-ink">{c.title}</p>
                <ul className="mt-1.5">{c.topics.map((t) => <li key={t.id}><a href={`#${t.id}`} onClick={() => setQuery("")} className="block py-1 text-[14px] text-ink-2 hover:text-ink">{t.title}</a></li>)}</ul>
              </div>
            ))}
          </div>
        </nav>
        <div aria-live="polite" className="min-w-0 space-y-14">
          {chapters.map((c) => (
            <section key={c.title} aria-label={c.title}>
              <h2 className="display mb-6 border-b border-line-strong pb-3 text-[34px] leading-tight text-ink">{c.title}</h2>
              {c.topics.map((t) => <TopicBlock key={t.id} topic={t} />)}
            </section>
          ))}
          {!chapters.length && <p className="text-[16px] text-ink-2">Nothing here matches “{query}”. Try one word, or ask Mira in the app.</p>}
        </div>
      </div>
    </>
  );
}
