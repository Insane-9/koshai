"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import { CalendarClock, Copy } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { TALK_LANGUAGES, type TalkLanguage } from "@/app/talk/words";
import { Button } from "@/components/ui/button";
import { Badge, Callout, Card, EmptyState } from "@/components/ui/card";
import { Field, Select, Textarea } from "@/components/ui/input";
import { Dialog } from "@/components/ui/overlay";
import { DataState, Money, Table, Td, Th, THead, Tr } from "@/components/ui/table";
import { api } from "@/lib/api";
import { fmtDate } from "@/lib/format";
import { useSession } from "@/lib/session";
import { errorText, useCommerceSync } from "./shared";
import type { Invoice } from "./types";
import { VoiceNote } from "./voice-note";

interface Talk {
  id: string; invoice_id: string; invoice_number: string; customer_name: string; open_minor: number; language: TalkLanguage;
  status: "open" | "answered" | "withdrawn"; answer: "promise" | "paid" | "question" | "stop" | null; promised_on: string | null;
  promised_minor: number | null; note: string | null; answered_at: string | null; opened_at: string | null; expires_at: string; expired: boolean; broken?: boolean;
}

/** One line that says where a talk stands. */
function Standing({ talk }: { talk: Talk }) {
  if (talk.answer === "promise") return <Badge tone={talk.broken ? "neg" : "pos"}>{talk.broken ? "Day has passed" : "Promised"}</Badge>;
  if (talk.answer === "paid") return <Badge tone="warn">Says it is paid</Badge>;
  if (talk.answer === "question") return <Badge tone="warn">Has a question</Badge>;
  if (talk.answer === "stop") return <Badge>Asked not to be contacted</Badge>;
  return <Badge>{talk.status === "withdrawn" ? "Link replaced" : talk.expired ? "Link expired" : talk.opened_at ? "Opened, no answer yet" : "Not opened yet"}</Badge>;
}

/** What the customer wrote. In another script, the owner can ask for it in English. */
function CustomerNote({ talk, className }: { talk: Talk; className: string }) {
  const { can } = useSession();
  const read = useMutation({ mutationFn: () => api.post<{ english: string }>(`/commerce/talks/${talk.id}/note-in-english`) });
  if (!talk.note) return null;
  return (
    <div className={className}>
      <p className="whitespace-pre-line break-words">{talk.note}</p>
      {read.data ? <p className="mt-1 text-ink"><span className="text-ink-3">In English: </span>{read.data.english}</p>
        : /[\u0900-\u0D7F]/.test(talk.note) && can("commerce.invoices.manage") && (
          <button type="button" className="mt-1 font-medium text-accent hover:underline disabled:opacity-60" disabled={read.isPending} onClick={() => read.mutate()}>{read.isPending ? "Reading…" : "Read in English"}</button>
        )}
      {read.error && <p className="mt-1 text-neg">{errorText(read.error)}</p>}
    </div>
  );
}

export function PromisesTab() {
  const q = useQuery({ queryKey: ["commerce", "promises"], queryFn: () => api.get<{ items: Talk[]; promised_minor: number; broken_minor: number }>("/commerce/promises") });
  const d = q.data;
  return (
    <div className="space-y-4">
      {d && d.items.length > 0 && (
        <div className="grid grid-cols-2 gap-3 sm:max-w-lg">
          <Card className="p-4"><div className="eyebrow">Promised</div><div className="mt-1 text-xl text-ink"><Money value={d.promised_minor} /></div></Card>
          <Card className="p-4"><div className="eyebrow">Promised, day passed</div><div className="mt-1 text-xl text-ink"><Money value={d.broken_minor} /></div></Card>
        </div>
      )}
      <DataState loading={q.isPending} error={q.error} onRetry={() => void q.refetch()} empty={d?.items.length === 0}
        emptyState={<EmptyState icon={<CalendarClock className="h-5 w-5" />} title="No promises yet" description="Open an unpaid invoice and choose “Ask when they will pay”. Send the link, and the customer's answer appears here." />}>
        <Table>
          <THead><tr><Th>Customer</Th><Th>Invoice</Th><Th>Answer</Th><Th>Will pay on</Th><Th num>Promised</Th><Th num>Still due</Th></tr></THead>
          <tbody>{d?.items.map((x) => (
            <Tr key={x.id}>
              <Td><div className="text-ink">{x.customer_name}</div><CustomerNote talk={x} className="max-w-sm text-[13px] text-ink-2" /></Td>
              <Td>{x.invoice_number}</Td><Td><Standing talk={x} /></Td><Td>{x.promised_on ? fmtDate(x.promised_on) : "—"}</Td>
              <Td num>{x.promised_minor ? <Money value={x.promised_minor} /> : "—"}</Td><Td num><Money value={x.open_minor} /></Td>
            </Tr>))}
          </tbody>
        </Table>
      </DataState>
    </div>
  );
}

/** What the customer last said, on the invoice itself. */
export function InvoiceTalk({ invoiceId }: { invoiceId: string }) {
  const { can } = useSession();
  const q = useQuery({ queryKey: ["commerce", "talks", invoiceId], queryFn: () => api.get<{ items: Talk[] }>(`/commerce/invoices/${invoiceId}/talks`) });
  const talk = q.data?.items.find((x) => x.answer) ?? q.data?.items[0];
  if (!talk) return null;
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-[12px] border border-line p-4 text-sm text-ink-2">
      <Standing talk={talk} />
      {talk.promised_on && talk.promised_minor && <span><Money value={talk.promised_minor} /> on {fmtDate(talk.promised_on)}</span>}
      <CustomerNote talk={talk} className="w-full" />
      {talk.status === "open" && !talk.expired && can("commerce.invoices.manage") && <div className="mt-2 w-full"><VoiceNote talkId={talk.id} customer={talk.customer_name} language={talk.language} /></div>}
    </div>
  );
}

export function AskPaymentDialog({ invoice, onClose }: { invoice: Pick<Invoice, "id" | "customer_name" | "number">; onClose: () => void }) {
  const sync = useCommerceSync();
  const [note, setNote] = useState("");
  const [language, setLanguage] = useState<TalkLanguage>("en-IN");
  const make = useMutation({
    mutationFn: () => api.post<Talk & { link: string; message: string; note_translated: boolean }>(`/commerce/invoices/${invoice.id}/talks`, { language, note: note.trim() || null }),
    onSuccess: sync,
  });
  const copy = (text: string, done: string) => navigator.clipboard.writeText(text).then(() => toast.success(done), () => toast.error("Could not copy. Select the text instead."));
  const m = make.data;
  return (
    <Dialog open onOpenChange={(o) => { if (!o) onClose(); }} title="Ask when they will pay" description={`${invoice.customer_name} · ${invoice.number}`}
      footer={m ? <>
        <Button onClick={() => window.open(`https://wa.me/?text=${encodeURIComponent(m.message)}`, "_blank", "noopener,noreferrer")}>Open WhatsApp</Button>
        <Button variant="primary" icon={<Copy className="h-4 w-4" />} onClick={() => void copy(m.message, "Message copied")}>Copy message</Button>
      </> : <><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" loading={make.isPending} onClick={() => make.mutate()}>Make the link</Button></>}>
      {m ? (<>
        {note.trim() && language !== "en-IN" && !m.note_translated && <Callout tone="warn" className="mb-4">Your note could not be translated safely, so it is in the message as you wrote it.</Callout>}
        <Field label="Message to send" hint="This link is shown only now and works for 14 days. Making another one replaces it.">{(p) => <Textarea {...p} rows={9} readOnly value={m.message} onFocus={(e) => e.target.select()} />}</Field>
        <div className="mt-4"><VoiceNote talkId={m.id} customer={m.customer_name} language={m.language} /></div></>
      ) : (
        <div className="space-y-4">
          <p className="text-sm leading-relaxed text-ink-2">Your customer opens a link, without an account, and tells Mira or picks the day they will pay. KoshAI sends nothing by itself: you send the message.</p>
          <Field label="Customer's language" hint="They can change it on the page." error={errorText(make.error)}>{(p) => <Select {...p} value={language} onChange={(e) => setLanguage(e.target.value as TalkLanguage)}>{TALK_LANGUAGES.map(([code, name]) => <option key={code} value={code}>{name}</option>)}</Select>}</Field>
          <Field label="Your own note" optional hint={language === "en-IN" ? "Added to the message." : "Write it in English. It is put into your customer's language."}>{(p) => <Textarea {...p} rows={2} maxLength={300} value={note} onChange={(e) => setNote(e.target.value)} placeholder="Please pay half now and the rest after delivery." />}</Field>
        </div>
      )}
    </Dialog>
  );
}
