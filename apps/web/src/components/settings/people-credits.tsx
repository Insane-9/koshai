"use client";

import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useDeferredValue, useState } from "react";
import { toast } from "sonner";
import { GiveButtons, personName, useGiveCredits, type People, type Person } from "@/components/shell/credit-requests";
import { Button } from "@/components/ui/button";
import { Badge, Card, CardBody, CardHeader, EmptyState } from "@/components/ui/card";
import { Field, Input } from "@/components/ui/input";
import { Segmented } from "@/components/ui/overlay";
import { DataState } from "@/components/ui/table";
import { api, errorMessage } from "@/lib/api";
import { CREDIT, credits } from "@/lib/credits";
import { fmtDate, relativeTime } from "@/lib/format";

type Show = "waiting" | "accounts" | "demos";

function Row({ person }: { person: Person }) {
  const [editing, setEditing] = useState(false);
  const [typed, setTyped] = useState("");
  const set = useGiveCredits(() => { setEditing(false); setTyped(""); });
  const amount = Number(typed);
  const valid = typed !== "" && amount >= 0 && amount <= 10_000;
  return (
    <li className="flex flex-wrap items-start gap-x-5 gap-y-3 px-5 py-4">
      <div className="min-w-0 flex-1 basis-60 text-[13.5px]">
        <p className="flex flex-wrap items-center gap-2 font-medium text-ink"><span className="break-words">{personName(person)}</span>{person.unlimited && <Badge tone="neutral">Admin</Badge>}{person.asked_at && <Badge tone="warn">Asked for more</Badge>}</p>
        {!person.is_demo && <p className="break-all text-ink-2">{person.email}</p>}
        <p className="mt-0.5 text-[12.5px] text-ink-3">{[person.is_demo ? null : person.workspace_name, `Joined ${fmtDate(person.joined_at)}`, person.last_seen_at ? `seen ${relativeTime(person.last_seen_at)}` : "never signed in"].filter(Boolean).join(" · ")}</p>
      </div>
      <div className="w-32 text-[13px]">
        <p className="num font-medium text-ink">{person.unlimited ? "No limit" : `${credits(person.left_micro)} left`}</p>
        <p className="num text-[12.5px] text-ink-3">{credits(person.used_micro)} used</p>
        {!person.unlimited && !editing && <button type="button" className="mt-0.5 text-[12.5px] font-medium text-accent hover:underline" onClick={() => setEditing(true)}>Set amount</button>}
      </div>
      {!person.unlimited && (editing ? (
        <form className="flex items-center gap-2" onSubmit={(e) => { e.preventDefault(); if (valid) set.mutate({ person, left_micro: Math.round(amount * CREDIT) }); }}>
          <Input autoFocus type="number" inputMode="decimal" min={0} max={10000} step="any" aria-label={`Credits left for ${personName(person)}`} placeholder="Credits left" className="num h-8 w-28" value={typed} onChange={(e) => setTyped(e.target.value)} />
          <Button type="submit" size="sm" variant="primary" disabled={!valid} loading={set.isPending}>Save</Button>
          <Button type="button" size="sm" variant="ghost" onClick={() => setEditing(false)}>Cancel</Button>
        </form>
      ) : <GiveButtons person={person} />)}
    </li>
  );
}

/** Everyone on this server and the AI credits they have. */
export function PeopleCredits({ asking }: { asking: number }) {
  const [show, setShow] = useState<Show>("accounts");
  const [find, setFind] = useState("");
  const wanted = useDeferredValue(find.trim());
  const list = useInfiniteQuery({
    queryKey: ["admin", "people", show, wanted], initialPageParam: 0,
    queryFn: ({ pageParam }) => api.get<People>("/support/admin/people", { show, find: wanted, offset: pageParam }), refetchInterval: 15_000, // beside the balance, which moves too
    getNextPageParam: (last, pages) => (last.has_more ? pages.reduce((n, p) => n + p.items.length, 0) : undefined),
  });
  const items = list.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <Card>
      <CardHeader title="People and their AI credits" description="One credit is one rupee of Sarvam cost, as KoshAI estimates it."
        action={<Segmented value={show} onChange={setShow} options={[{ value: "accounts", label: "Accounts" }, { value: "demos", label: "Demo visitors" }, { value: "waiting", label: `Asking (${asking})` }]} />} />
      <div className="px-5 pb-4"><Input value={find} onChange={(e) => setFind(e.target.value)} placeholder="Find by name or email" aria-label="Find a person" maxLength={100} /></div>
      <DataState loading={list.isPending} error={list.error} empty={items.length === 0} onRetry={() => void list.refetch()}
        emptyState={<EmptyState title={show === "waiting" ? "Nobody is asking" : "Nobody found"} description={show === "waiting" ? "When someone runs out and asks, they show here and in a window when you open KoshAI." : "Try another name."} />}>
        <ul className="divide-y divide-line/70 border-t border-line">{items.map((p) => <Row key={p.id} person={p} />)}</ul>
        {list.hasNextPage && <div className="border-t border-line px-5 py-3"><Button size="sm" loading={list.isFetchingNextPage} onClick={() => void list.fetchNextPage()}>Show more</Button></div>}
      </DataState>
    </Card>
  );
}

interface Welcome { account_micro: number; demo_micro: number; demo_day_micro: number }
const AMOUNTS: { key: keyof Welcome; label: string }[] = [{ key: "account_micro", label: "New account" }, { key: "demo_micro", label: "Demo visitor" }, { key: "demo_day_micro", label: "All demo visitors, per day" }];

/** What people start with. */
export function WelcomeCredits() {
  const queries = useQueryClient();
  const now = useQuery({ queryKey: ["admin", "welcome"], queryFn: () => api.get<Welcome>("/support/admin/welcome-credits") });
  const [typed, setTyped] = useState<Partial<Record<keyof Welcome, string>>>({});
  const save = useMutation({
    mutationFn: (next: Welcome) => api.put<Welcome>("/support/admin/welcome-credits", next),
    onSuccess: (saved) => { queries.setQueryData(["admin", "welcome"], saved); setTyped({}); toast.success("Saved"); },
    onError: (err) => toast.error(errorMessage(err)),
  });
  if (!now.data) return null;
  const value = (k: keyof Welcome) => typed[k] ?? String(now.data[k] / CREDIT);
  const valid = AMOUNTS.every(({ key }) => value(key) !== "" && Number(value(key)) >= 0 && Number(value(key)) <= 100_000);
  return (
    <Card>
      <CardHeader title="Credits people start with" description="For people who come from now on. The daily amount keeps demo visitors from using up your Sarvam balance." />
      <CardBody>
        <form className="grid items-end gap-4 sm:grid-cols-[1fr_1fr_1.3fr_auto]" onSubmit={(e) => { e.preventDefault(); if (valid) save.mutate(Object.fromEntries(AMOUNTS.map(({ key }) => [key, Math.round(Number(value(key)) * CREDIT)])) as unknown as Welcome); }}>
          {AMOUNTS.map(({ key, label }) => (
            <Field key={key} label={label}>{(props) => <Input {...props} type="number" inputMode="decimal" min={0} step="any" className="num" value={value(key)} onChange={(e) => setTyped((t) => ({ ...t, [key]: e.target.value }))} />}</Field>
          ))}
          <Button type="submit" variant="primary" disabled={!valid || Object.keys(typed).length === 0} loading={save.isPending}>Save</Button>
        </form>
      </CardBody>
    </Card>
  );
}
