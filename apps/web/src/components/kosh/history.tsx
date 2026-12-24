"use client";

import { useInfiniteQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, MessagesSquare, Search, SquarePen, Trash2 } from "lucide-react";
import { useEffect, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Badge, EmptyState, Skeleton } from "@/components/ui/card";
import { errorMessage } from "@/lib/api";
import { cn } from "@/lib/cn";
import { fmtDate, fmtTime } from "@/lib/format";
import { koshApi, type KoshPast } from "@/lib/kosh";
import { useKosh } from "./kosh-context";

const DAY = 86_400_000;
const dayOf = (value: Date) => new Date(value.getTime() + 330 * 60_000).toISOString().slice(0, 10); // the date in India

function groupOf(updated: string): string {
  const day = dayOf(new Date(updated));
  const now = Date.now();
  if (day === dayOf(new Date(now))) return "Today";
  if (day === dayOf(new Date(now - DAY))) return "Yesterday";
  return day > dayOf(new Date(now - 7 * DAY)) ? "This week" : "Earlier";
}

function PastRow({ item, current, onOpen, onDelete, deleting }: { item: KoshPast; current: boolean; onOpen: () => void; onDelete: () => void; deleting: boolean }) {
  const [asking, setAsking] = useState(false);
  if (asking) {
    return (
      <li className="flex animate-fade flex-wrap items-center justify-between gap-2 rounded-[12px] border border-neg/30 bg-neg-soft px-3 py-2.5 text-[13px]">
        <span className="min-w-0 text-ink">Delete this conversation for good? Entries made in it stay.</span>
        <span className="flex gap-1.5"><Button size="sm" variant="ghost" onClick={() => setAsking(false)}>Keep</Button><Button size="sm" variant="danger" loading={deleting} onClick={onDelete}>Delete</Button></span>
      </li>
    );
  }
  const today = ["Today", "Yesterday"].includes(groupOf(item.updated_at));
  return (
    <li className={cn("group flex items-start gap-1 rounded-[12px] border border-transparent pr-1.5 transition-colors hover:bg-surface-2", current && "border-accent-line bg-accent-soft/50")}>
      <button type="button" onClick={onOpen} aria-current={current ? "true" : undefined} className="min-w-0 flex-1 rounded-[12px] px-3 py-2.5 text-left">
        <span className="flex items-baseline justify-between gap-3">
          <span className="truncate text-[14px] font-medium text-ink">{item.title}</span>
          <span className="num shrink-0 text-[11.5px] text-ink-3">{today ? fmtTime(item.updated_at) : fmtDate(item.updated_at)}</span>
        </span>
        <span className="mt-0.5 block truncate text-[12.5px] text-ink-3">{item.preview}</span>
        {(item.unfinished || current) && (
          <span className="mt-1.5 flex gap-1.5">{current && <Badge tone="accent">Open now</Badge>}{item.unfinished && <Badge tone="warn">Entry not finished</Badge>}</span>
        )}
      </button>
      <button type="button" onClick={() => setAsking(true)} aria-label={`Delete conversation: ${item.title}`} title="Delete"
        className="mt-2 shrink-0 rounded-[8px] p-1.5 text-ink-3 hover:bg-neg-soft hover:text-neg md:opacity-0 md:focus-visible:opacity-100 md:group-hover:opacity-100"><Trash2 className="h-3.5 w-3.5" /></button>
    </li>
  );
}

/** Every earlier conversation with Mira, to read again or carry on with. */
export function KoshHistory({ onDone }: { onDone: () => void }) {
  const kosh = useKosh();
  const queryClient = useQueryClient();
  const [typed, setTyped] = useState("");
  const [q, setQ] = useState("");
  useEffect(() => { const timer = setTimeout(() => setQ(typed.trim()), 250); return () => clearTimeout(timer); }, [typed]);

  const past = useInfiniteQuery({
    queryKey: ["mira-past", "list", q],
    queryFn: ({ pageParam }) => koshApi.past(q, pageParam || undefined),
    initialPageParam: "",
    getNextPageParam: (last) => (last.has_more ? last.items.at(-1)?.updated_at : undefined),
  });
  const remove = useMutation({
    mutationFn: (id: string) => koshApi.deletePast(id),
    onSuccess: (_, id) => {
      if (id === kosh.sessionId) kosh.reset();
      void queryClient.invalidateQueries({ queryKey: ["mira-past"] });
      toast.success("Conversation deleted");
    },
    onError: (err) => toast.error(errorMessage(err)),
  });

  const items = past.data?.pages.flatMap((page) => page.items) ?? [];
  const groups = [...new Set(items.map((i) => groupOf(i.updated_at)))].map((name) => ({ name, items: items.filter((i) => groupOf(i.updated_at) === name) }));

  return (
    <section aria-label="Past conversations" className="flex min-h-0 flex-1 animate-fade flex-col">
      <div className="flex items-center gap-2 px-4 pb-3 sm:px-5">
        <button type="button" onClick={onDone} aria-label="Back to the conversation" className="rounded-[8px] p-1.5 text-ink-3 hover:bg-surface-2 hover:text-ink"><ArrowLeft className="h-4 w-4" /></button>
        <label className="flex h-9 min-w-0 flex-1 items-center gap-2 rounded-[10px] border border-line-strong bg-surface px-3 focus-within:border-accent focus-within:ring-2 focus-within:ring-accent/20">
          <Search className="h-4 w-4 shrink-0 text-ink-3" aria-hidden="true" />
          <input value={typed} onChange={(e) => setTyped(e.target.value)} maxLength={100} placeholder="Search what was said" aria-label="Search past conversations" className="min-w-0 flex-1 bg-transparent text-[14px] text-ink outline-none placeholder:text-ink-3" />
        </label>
        <Button size="sm" icon={<SquarePen className="h-3.5 w-3.5" />} onClick={() => { kosh.reset(); onDone(); }}>New</Button>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto px-3 pb-4 sm:px-4">
        {past.isPending ? (
          <div className="space-y-2 px-1">{[0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-14 rounded-[12px]" />)}</div>
        ) : past.error ? (
          <EmptyState title="Could not load your conversations" description={errorMessage(past.error)} action={<Button onClick={() => void past.refetch()}>Try again</Button>} />
        ) : items.length === 0 ? (
          <EmptyState icon={<MessagesSquare className="h-5 w-5" />} title={q ? "Nothing matches that" : "No conversations yet"}
            description={q ? "Try fewer or different words." : "Everything you say to Mira is kept here, for you only."} />
        ) : (
          <>
            {groups.map((group) => (
              <div key={group.name} className="mb-3">
                <h3 className="eyebrow px-3 pb-1 pt-1.5">{group.name}</h3>
                <ul className="space-y-0.5">
                  {group.items.map((item) => (
                    <PastRow key={item.id} item={item} current={item.id === kosh.sessionId} deleting={remove.isPending && remove.variables === item.id}
                      onDelete={() => remove.mutate(item.id)}
                      onOpen={() => { if (item.id === kosh.sessionId) onDone(); else void kosh.openPast(item.id).then((ok) => { if (ok) onDone(); }); }} />
                  ))}
                </ul>
              </div>
            ))}
            {past.hasNextPage && <div className="flex justify-center pt-1"><Button size="sm" loading={past.isFetchingNextPage} onClick={() => void past.fetchNextPage()}>Show older</Button></div>}
            <p className="px-3 pt-2 text-[11.5px] text-ink-3">Only you can see these.</p>
          </>
        )}
      </div>
    </section>
  );
}
