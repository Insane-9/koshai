"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Dialog } from "@/components/ui/overlay";
import { api, errorMessage } from "@/lib/api";
import { CREDIT, credits } from "@/lib/credits";
import { relativeTime } from "@/lib/format";
import { useSession } from "@/lib/session";

export interface Person {
  id: string; full_name: string; email: string; is_demo: boolean; joined_at: string; last_seen_at: string | null; workspace_name: string | null;
  granted_micro: number; used_micro: number; left_micro: number; asked_at: string | null; unlimited: boolean;
}
export interface People { items: Person[]; has_more: boolean }
export const personName = (p: Person) => (p.is_demo ? "Demo visitor" : p.full_name);

export function useGiveCredits(onDone?: () => void) {
  const queries = useQueryClient();
  return useMutation({
    mutationFn: ({ person, ...change }: { person: Person; add_micro?: number; left_micro?: number }) => api.put<{ left_micro: number }>(`/support/admin/people/${person.id}/credits`, change),
    onSuccess: (now, { person, add_micro }) => {
      void queries.invalidateQueries({ queryKey: ["admin"] });
      toast.success(add_micro === 0 ? `${personName(person)}: request closed` : `${personName(person)} now has ${credits(now.left_micro)} credits`);
      onDone?.();
    },
    onError: (err) => toast.error(errorMessage(err)),
  });
}

/** Ten, fifty, or any other amount. */
export function GiveButtons({ person }: { person: Person }) {
  const give = useGiveCredits();
  const [typed, setTyped] = useState("");
  const amount = Number(typed);
  const valid = typed !== "" && Number.isInteger(amount) && amount >= 1 && amount <= 10_000;
  const add = (count: number) => give.mutate({ person, add_micro: count * CREDIT }, { onSuccess: () => setTyped("") });
  return (
    <form className="flex flex-wrap items-center gap-2" onSubmit={(e) => { e.preventDefault(); if (valid) add(amount); }}>
      {[10, 50].map((n) => <Button key={n} type="button" size="sm" disabled={give.isPending} onClick={() => add(n)}>Give {n}</Button>)}
      <Input type="number" inputMode="numeric" min={1} max={10000} step={1} placeholder="Other" aria-label={`Other amount for ${personName(person)}`} className="num h-8 w-20" value={typed} onChange={(e) => setTyped(e.target.value)} />
      {typed !== "" && <Button type="submit" size="sm" variant="primary" disabled={!valid} loading={give.isPending}>Give</Button>}
      {person.asked_at && <Button type="button" size="sm" variant="ghost" disabled={give.isPending} onClick={() => give.mutate({ person, add_micro: 0 })}>Decline</Button>}
    </form>
  );
}

/** For whoever runs the server: opens by itself, at sign-in and while they work, when someone has asked for more credits. */
export function CreditRequests() {
  const { session } = useSession();
  const waiting = useQuery({
    queryKey: ["admin", "people", "waiting"], queryFn: () => api.get<People>("/support/admin/people", { show: "waiting" }),
    enabled: session?.is_operator ?? false, refetchInterval: 30_000, retry: false,
  });
  const [later, setLater] = useState<string[]>([]);    // closed without an answer: not again until the app is opened next time
  const items = waiting.data?.items ?? [];
  const mark = (p: Person) => `${p.id}@${p.asked_at}`;
  const open = items.some((p) => !later.includes(mark(p)));
  return (
    <Dialog open={open} onOpenChange={(next) => { if (!next) setLater(items.map(mark)); }} title="More AI credits asked for"
      description="Give credits here, or later in Settings, under Admin. People with an account get an email when you do."
      footer={<Button variant="ghost" onClick={() => setLater(items.map(mark))}>Later</Button>}>
      <ul className="divide-y divide-line/70">
        {items.map((p) => (
          <li key={p.id} className="space-y-2.5 py-3.5 first:pt-0 last:pb-0">
            <div>
              <p className="break-words text-[14px] font-medium text-ink">{personName(p)}{!p.is_demo && <span className="font-normal text-ink-3"> · {p.email}</span>}</p>
              <p className="text-[12.5px] text-ink-3">Used {credits(p.used_micro)} of {credits(p.granted_micro)}{p.asked_at && ` · asked ${relativeTime(p.asked_at)}`}</p>
            </div>
            <GiveButtons person={p} />
          </li>
        ))}
      </ul>
    </Dialog>
  );
}
