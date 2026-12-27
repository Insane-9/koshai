"use client";

import { Problem } from "@/components/report/problem";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Mic, Square, Trash2 } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { TALK_LANGUAGES, type TalkLanguage } from "@/app/talk/words";
import { useRecorder } from "@/components/voice/use-recorder";
import { Button } from "@/components/ui/button";
import { Badge, Callout } from "@/components/ui/card";
import { Field, Select } from "@/components/ui/input";
import { Sound } from "@/components/ui/sound";
import { api } from "@/lib/api";
import { takeMicrophone } from "@/lib/microphone";
import { toWav } from "@/lib/wav";
import { errorText } from "./shared";

interface Note {
  id: string; spoken: TalkLanguage; language: TalkLanguage; seconds: number; status: "working" | "ready" | "approved" | "failed";
  words: string | null; words_english: string | null; heard_at: string | null;
}
interface State { note: Note | null; can_dub: boolean; longest_seconds: number }

const nameOf = (code: TalkLanguage) => new Intl.DisplayNames(["en"], { type: "language" }).of(code.split("-")[0] ?? code) ?? code;

/** The owner's own voice on a payment link. In another language it is made by Sarvam, and the customer hears it only after the owner has. */
export function VoiceNote({ talkId, customer, language }: { talkId: string; customer: string; language: TalkLanguage }) {
  const queries = useQueryClient();
  const key = ["commerce", "voice-note", talkId];
  const path = `/commerce/talks/${talkId}/voice`;
  const [spoken, setSpoken] = useState<TalkLanguage>("en-IN");
  const [again, setAgain] = useState(false);
  const q = useQuery({ queryKey: key, queryFn: () => api.get<State>(path), refetchInterval: (r) => (r.state.data?.note?.status === "working" ? 5000 : false) });
  const done = (s: State) => { queries.setQueryData(key, s); setAgain(false); };
  const send = useMutation({
    mutationFn: async (recording: Blob) => {
      const form = new FormData();
      form.append("audio", await toWav(recording), "voice-note.wav");
      form.append("spoken", spoken);
      return api.upload<State>(path, form);
    },
    onSuccess: done,
    onError: () => void q.refetch(),
  });
  const approve = useMutation({ mutationFn: () => api.post<State>(`${path}/approve`), onSuccess: done });
  const remove = useMutation({ mutationFn: () => api.delete<State>(path), onSuccess: done });
  const letGo = useRef<(() => void) | null>(null);
  const release = () => { letGo.current?.(); letGo.current = null; };
  const mic = useRecorder((blob) => { release(); send.mutate(blob); }, undefined, 30);
  useEffect(() => release, []);
  const record = async () => {
    release();
    letGo.current = takeMicrophone(); // "Hey Mira" must not listen in, or hold the microphone
    if (!(await mic.start())) release();
  };

  if (!q.data) return q.error ? <p className="text-sm text-neg">{errorText(q.error)}</p> : null;
  const { note, can_dub: canDub } = q.data;
  const theirs = nameOf(language);
  const stop = async () => { const blob = await mic.stop(); release(); if (blob) send.mutate(blob); };
  const problem = send.error ?? approve.error ?? remove.error;
  const recording = mic.state === "recording";
  const showRecorder = !note || note.status === "failed" || again;
  const cannot = spoken !== language && !canDub;

  return (
    <section aria-label="Your voice note" className="space-y-3 rounded-[12px] border border-line p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-semibold text-ink">{note && !showRecorder ? "Your voice note" : "Add your own voice"}</h3>
        {note?.status === "approved" && <Badge tone="pos">{note.heard_at ? "Heard" : "On the link"}</Badge>}
        {note?.status === "ready" && <Badge tone="warn">Not on the link yet</Badge>}
      </div>

      {showRecorder ? (<>
        <p className="text-[13px] leading-relaxed text-ink-2">
          Speak for up to half a minute. {customer} hears it on the link, in {theirs}, in your voice. You listen first.
        </p>
        {note?.status === "failed" && !send.isPending && <Callout tone="warn">The language could not be changed. Try again somewhere quiet, or speak in {theirs}.</Callout>}
        <div className="flex flex-wrap items-end gap-3">
          <Field label="I will speak in" className="min-w-40 flex-1">{(p) => (
            <Select {...p} value={spoken} disabled={recording || send.isPending} onChange={(e) => setSpoken(e.target.value as TalkLanguage)}>
              {TALK_LANGUAGES.map(([code, name]) => <option key={code} value={code}>{name}</option>)}
            </Select>)}
          </Field>
          {recording
            ? <Button variant="danger" icon={<Square className="h-4 w-4" />} onClick={() => void stop()}>Stop · <span className="num">{mic.seconds}s</span></Button>
            : <Button icon={<Mic className="h-4 w-4" />} loading={send.isPending || mic.state === "requesting"} disabled={cannot} onClick={() => void record()}>Record</Button>}
        </div>
        {cannot && <p className="text-[13px] text-ink-3">Changing the language is not available right now. You can record in {theirs}.</p>}
        {mic.state === "denied" && <p className="text-[13px] text-neg">The microphone is blocked. Allow it for this site in your browser.</p>}
        {mic.state === "unsupported" && <p className="text-[13px] text-neg">This browser cannot record sound.</p>}
        <p className="text-xs leading-relaxed text-ink-3">Record only yourself. {spoken !== language && "Sarvam uses this recording to say the same thing in your voice, and keeps a copy in its own service."}</p>
        {again && <Button size="sm" variant="ghost" disabled={recording} onClick={() => setAgain(false)}>Keep the one I have</Button>}
      </>) : note?.status === "working" ? (
        <p role="status" className="text-sm text-ink-2">Saying it in {theirs}, in your voice. This takes a minute or two. You can close this: a notice tells you when it is ready.</p>
      ) : note ? (<>
        <Sound key={note.id} path={`${path}/sound`} label={`Your voice note in ${nameOf(note.language)}`} />
        {note.words && <p lang={note.language} className="text-sm leading-relaxed text-ink">{note.words}</p>}
        {note.words_english && <p className="text-[13px] leading-relaxed text-ink-2"><span className="text-ink-3">In English: </span>{note.words_english}</p>}
        {note.status === "ready" && <p className="text-[13px] text-ink-2">Check names, amounts and dates before {customer} hears it.</p>}
        <div className="flex flex-wrap gap-2">
          {note.status === "ready" && <Button variant="primary" size="sm" icon={<Check className="h-4 w-4" />} loading={approve.isPending} onClick={() => approve.mutate()}>Put it on the link</Button>}
          <Button size="sm" icon={<Mic className="h-4 w-4" />} onClick={() => setAgain(true)}>Record again</Button>
          <Button size="sm" variant="ghost" icon={<Trash2 className="h-4 w-4" />} loading={remove.isPending} onClick={() => remove.mutate()}>Remove</Button>
        </div>
      </>) : null}
      {problem && <Problem className="text-sm text-neg">{errorText(problem)}</Problem>}
    </section>
  );
}
