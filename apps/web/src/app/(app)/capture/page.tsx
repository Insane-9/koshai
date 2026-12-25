"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FileText, Inbox, Keyboard, Mic, Plus, Sparkles, X } from "lucide-react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useMemo, useState, type FormEvent } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Badge, Callout, Card, EmptyState, Skeleton, StatusBadge } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Sheet, Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/overlay";
import { Page, PageHeader } from "@/components/ui/page";
import { useCapture } from "@/components/voice/capture-context";
import { DaySheet } from "@/components/voice/day-sheet";
import { DraftCard } from "@/components/voice/draft-card";
import { api, errorMessage } from "@/lib/api";
import { captureApi, type Draft } from "@/lib/capture";
import { cn } from "@/lib/cn";
import { fmtDate, inr, relativeTime, titleCase } from "@/lib/format";
import { useSession } from "@/lib/session";

const SOURCE_ICON = { voice: Mic, text: Keyboard, document: FileText, email: FileText, sync: Keyboard } as const;
const BUCKETS = [
  { key: "review", label: "To review", statuses: ["draft", "needs_clarification", "needs_attention"] },
  { key: "waiting", label: "Waiting for approval", statuses: ["confirmed"] },
  { key: "posted", label: "Posted", statuses: ["posted"] },
  { key: "closed", label: "Discarded", statuses: ["discarded", "rejected"] },
] as const;

function DraftTile({ draft, onOpen }: { draft: Draft; onOpen: () => void }) {
  const Icon = SOURCE_ICON[draft.source] ?? Keyboard;
  const needsYou = draft.status === "needs_clarification" || draft.status === "needs_attention";
  return (
    <button type="button" onClick={onOpen}
      className={cn("group flex w-full flex-col rounded-[14px] border bg-surface p-4 text-left shadow-sm transition-shadow hover:shadow-md",
        needsYou ? "border-warn/40" : "border-line")}>
      <div className="flex items-start justify-between gap-3">
        <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-surface-2 text-ink-2"><Icon className="h-4 w-4" /></span>
        <span className="num text-[19px] font-medium leading-8 tracking-tight text-ink">{inr(draft.fields.amount_minor)}</span>
      </div>
      <p className="mt-3 line-clamp-2 min-h-10 text-[13.5px] leading-snug text-ink">
        {draft.fields.counterparty ?? draft.transcript ?? draft.document?.filename ?? titleCase(draft.kind)}
      </p>
      <p className="mt-1 truncate text-[12.5px] text-ink-3">
        {draft.fields.category_account?.name ?? "Uncategorised"} · {fmtDate(draft.fields.entry_date ?? draft.created_at)}
      </p>
      <div className="mt-3 flex items-center gap-2">
        <Badge tone="neutral">{titleCase(draft.kind)}</Badge>
        {draft.status !== "draft" && <StatusBadge status={draft.status} />}
        <span className="ml-auto text-[11.5px] text-ink-3">{relativeTime(draft.created_at)}</span>
      </div>
    </button>
  );
}

function Vocabulary() {
  const queryClient = useQueryClient();
  const { can } = useSession();
  const [term, setTerm] = useState("");
  const terms = useQuery({ queryKey: ["capture", "keyterms"], queryFn: () => api.get<{ items: { id: string; term: string }[]; limit?: number }>("/capture/keyterms") });
  const add = useMutation({
    mutationFn: (value: string) => api.post("/capture/keyterms", { term: value }),
    onSuccess: () => { setTerm(""); void queryClient.invalidateQueries({ queryKey: ["capture", "keyterms"] }); },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const remove = useMutation({
    mutationFn: (id: string) => api.delete(`/capture/keyterms/${id}`),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["capture", "keyterms"] }),
    onError: (e) => toast.error(errorMessage(e)),
  });
  const items = terms.data?.items ?? [];
  const limit = terms.data?.limit ?? 50;
  const editable = can("capture.review");
  const submit = (e: FormEvent) => { e.preventDefault(); if (term.trim()) add.mutate(term.trim()); };

  return (
    <Card className="p-5">
      <div className="flex items-start gap-3">
        <span className="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-accent-soft text-accent"><Sparkles className="h-4 w-4" /></span>
        <div>
          <h3 className="text-[15px] font-semibold text-ink">Words KoshAI should recognise</h3>
          <p className="mt-0.5 max-w-xl text-[13px] leading-relaxed text-ink-3">
            Vendor, client, project and product names that speech recognition tends to mishear. Up to {limit} terms are passed to the recogniser as hints with every recording.
          </p>
        </div>
      </div>
      {editable && (
        <form onSubmit={submit} className="mt-4 flex max-w-md gap-2">
          <Input value={term} onChange={(e) => setTerm(e.target.value)} placeholder="e.g. Sangeetha Mobiles" aria-label="New term" maxLength={64} />
          <Button type="submit" variant="primary" loading={add.isPending} disabled={!term.trim() || items.length >= limit}>Add</Button>
        </form>
      )}
      <div className="mt-4 flex flex-wrap gap-2">
        {terms.isPending && <Skeleton className="h-7 w-48" />}
        {terms.error && <p className="text-[13px] text-ink-3">{errorMessage(terms.error)}</p>}
        {!terms.isPending && !terms.error && items.length === 0 && <p className="text-[13px] text-ink-3">No terms yet.</p>}
        {items.map((item) => (
          <span key={item.id} className="inline-flex items-center gap-1.5 rounded-full border border-line bg-surface-2 py-1 pl-3 pr-1.5 text-[13px] text-ink">
            {item.term}
            {editable && (
              <button type="button" aria-label={`Remove ${item.term}`} onClick={() => remove.mutate(item.id)} className="rounded-full p-0.5 text-ink-3 hover:bg-surface-3 hover:text-ink"><X className="h-3.5 w-3.5" /></button>
            )}
          </span>
        ))}
      </div>
      <p className="mt-3 text-xs text-ink-3">{items.length} of {limit} used</p>
    </Card>
  );
}

function CaptureInbox() {
  const { can, session } = useSession();
  const capture = useCapture();
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const tab = params.get("tab") ?? "review";
  const openId = params.get("draft");
  const [day, setDay] = useState(false);
  const [composeHandled, setComposeHandled] = useState(false);

  const drafts = useQuery({
    queryKey: ["capture", "drafts"],
    queryFn: () => captureApi.list({ limit: 200 }),
    refetchInterval: 60_000,
  });
  const opened = useQuery({ queryKey: ["capture", "draft", openId], queryFn: () => captureApi.get(openId!), enabled: Boolean(openId) });

  // The installed app's "Capture" shortcut lands here with ?compose=1.
  useEffect(() => {
    if (params.get("compose") === "1" && !composeHandled) {
      const t = setTimeout(() => { setComposeHandled(true); capture.open(); }, 0);
      return () => clearTimeout(t);
    }
  }, [params, composeHandled, capture]);

  const setParam = (key: string, value: string | null) => {
    const next = new URLSearchParams(params.toString());
    next.delete("compose");
    if (value) next.set(key, value); else next.delete(key);
    router.replace(next.size ? `${pathname}?${next}` : pathname, { scroll: false });
  };

  const grouped = useMemo(() => {
    const items = drafts.data?.items ?? [];
    return Object.fromEntries(BUCKETS.map((b) => [b.key, items.filter((d) => (b.statuses as readonly string[]).includes(d.status))])) as Record<string, Draft[]>;
  }, [drafts.data]);

  return (
    <Page>
      <PageHeader
        eyebrow="Inbox"
        title="Capture"
        description="Everything you have said, typed, photographed or forwarded — waiting as drafts until you confirm. Nothing reaches the ledger on its own."
        actions={can("capture.create") ? <>
          {session?.ai_provider === "sarvam" && <Button icon={<Mic className="h-4 w-4" />} onClick={() => setDay(true)}>Tell your whole day</Button>}
          <Button variant="accent" icon={<Plus className="h-4 w-4" />} onClick={() => capture.open()}>New capture</Button>
        </> : undefined}
      />

      {session?.ai_provider === "offline" && (
        <Callout tone="info" className="mb-5" title="Running without Sarvam AI">
          Typed captures are parsed with built-in rules (Indian amounts, dates, common vendors). Add a Sarvam API key to switch on speech recognition, bill reading and spoken read-back.
        </Callout>
      )}

      <Tabs value={tab} onValueChange={(value) => setParam("tab", value === "review" ? null : value)}>
        <TabsList>
          {BUCKETS.map((b) => (
            <TabsTrigger key={b.key} value={b.key}>
              {b.label}
              {(grouped[b.key]?.length ?? 0) > 0 && <span className={cn("num ml-2 rounded-full px-1.5 py-0.5 text-[11px]", b.key === "review" ? "bg-accent text-accent-ink" : "bg-surface-2 text-ink-3")}>{grouped[b.key]!.length}</span>}
            </TabsTrigger>
          ))}
          <TabsTrigger value="vocabulary">Vocabulary</TabsTrigger>
        </TabsList>

        {BUCKETS.map((b) => (
          <TabsContent key={b.key} value={b.key} className="pt-5 outline-none">
            {drafts.isPending ? (
              <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">{Array.from({ length: 6 }).map((_, i) => <Skeleton key={i} className="h-40 rounded-[14px]" />)}</div>
            ) : drafts.error ? (
              <EmptyState title="Could not load drafts" description={errorMessage(drafts.error)} action={<Button onClick={() => void drafts.refetch()}>Try again</Button>} />
            ) : (grouped[b.key]?.length ?? 0) === 0 ? (
              <Card>
                <EmptyState icon={<Inbox className="h-5 w-5" />}
                  title={b.key === "review" ? "Nothing waiting for you" : b.key === "waiting" ? "Nothing waiting for approval" : `No ${b.label.toLowerCase()} captures`}
                  description={b.key === "review" ? "Hold Space anywhere and say what happened — “Paid AWS dedh lakh from HDFC card”. It will appear here as a draft to confirm." : undefined}
                  action={b.key === "review" && can("capture.create") ? <Button variant="accent" icon={<Mic className="h-4 w-4" />} onClick={() => capture.open()}>Capture something</Button> : undefined} />
              </Card>
            ) : (
              <div className="stagger grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
                {grouped[b.key]!.map((draft) => <DraftTile key={draft.id} draft={draft} onOpen={() => setParam("draft", draft.id)} />)}
              </div>
            )}
          </TabsContent>
        ))}
        <TabsContent value="vocabulary" className="pt-5 outline-none"><Vocabulary /></TabsContent>
      </Tabs>

      {day && <DaySheet onClose={() => setDay(false)} />}

      <Sheet open={Boolean(openId)} onOpenChange={(open) => !open && setParam("draft", null)} width="lg" title="Review capture"
        description={opened.data ? `${titleCase(opened.data.source)} · ${relativeTime(opened.data.created_at)}${opened.data.created_by_name ? ` · ${opened.data.created_by_name}` : ""}` : undefined}>
        {opened.isPending && <Skeleton className="h-72 w-full rounded-[14px]" />}
        {opened.error && <Callout tone="neg" title="Could not load this draft">{errorMessage(opened.error)}</Callout>}
        {opened.data && <DraftCard draft={opened.data} onDone={() => setParam("draft", null)} />}
      </Sheet>
    </Page>
  );
}

export default function CapturePage() {
  return <Suspense><CaptureInbox /></Suspense>;
}
