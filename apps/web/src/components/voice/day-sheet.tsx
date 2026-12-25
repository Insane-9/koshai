"use client";

import { useQueryClient } from "@tanstack/react-query";
import { Check, Mic, Square, Trash2, TriangleAlert } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Callout, Skeleton } from "@/components/ui/card";
import { Textarea } from "@/components/ui/input";
import { Sheet } from "@/components/ui/overlay";
import { errorMessage } from "@/lib/api";
import { captureApi, clientId } from "@/lib/capture";
import { takeMicrophone } from "@/lib/microphone";
import { useRecorder } from "./use-recorder";

const FIVE_MINUTES = 300;
interface Row { id: string; text: string; sure: boolean; problem?: string }
const clock = (s: number) => `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;

/** Say everything that happened today in one go. Each payment comes back as a line to check; only kept lines become drafts. */
export function DaySheet({ onClose }: { onClose: () => void }) {
  const queryClient = useQueryClient();
  const [step, setStep] = useState<"ready" | "recording" | "reading" | "check">("ready");
  const [rows, setRows] = useState<Row[]>([]);
  const [heard, setHeard] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [recording, setRecording] = useState<Blob | null>(null); // kept until it has been read, so a bad connection does not lose five minutes of talking
  const release = useRef<(() => void) | null>(null);
  useEffect(() => () => release.current?.(), []);

  const read = async (blob: Blob | null) => {
    release.current?.();
    release.current = null;
    if (!blob) { setStep("ready"); return; }
    setRecording(blob);
    setError(null);
    setStep("reading");
    try {
      const got = await captureApi.day(blob);
      setRecording(null);
      setHeard(got.transcript);
      setRows(got.entries.map((e) => ({ id: clientId(), ...e })));
      setStep("check");
    } catch (e) {
      setError(errorMessage(e));
      setStep("ready");
    }
  };
  const recorder = useRecorder((blob) => void read(blob), undefined, FIVE_MINUTES);

  const start = async () => {
    setError(null);
    setRecording(null);
    release.current = takeMicrophone();
    if (await recorder.start()) setStep("recording");
    else { release.current(); release.current = null; setError("The microphone is not available. Allow it in your browser and try again."); }
  };

  const save = async () => {
    setSaving(true);
    const left: Row[] = [];
    let saved = 0;
    for (const row of rows) {
      if (!row.text.trim()) continue;
      try { await captureApi.text(row.text.trim(), { client_id: row.id }); saved += 1; } catch (e) { left.push({ ...row, problem: errorMessage(e) }); }
    }
    setSaving(false);
    void queryClient.invalidateQueries({ queryKey: ["capture"] });
    if (saved) toast.success(`${saved} ${saved === 1 ? "entry" : "entries"} added to review`);
    if (left.length) setRows(left); else onClose();
  };
  const change = (id: string, patch: Partial<Row>) => setRows((all) => all.map((r) => (r.id === id ? { ...r, ...patch } : r)));
  const kept = rows.filter((r) => r.text.trim()).length;

  return (
    <Sheet open onOpenChange={(o) => { if (!o && !saving) { recorder.cancel(); onClose(); } }} width="lg" title="Tell your whole day"
      description="Say every payment in one go, in any language you speak. You check the list before anything is added."
      footer={step === "check" && kept > 0 ? <><Button variant="ghost" disabled={saving} onClick={() => setStep("ready")}>Record again</Button>
        <Button variant="primary" loading={saving} icon={<Check className="h-4 w-4" />} onClick={() => void save()}>Add {kept} to review</Button></> : undefined}>
      {error && <Callout tone="neg" className="mb-5">{error}</Callout>}

      {step === "ready" && (
        <div className="space-y-5">
          <p className="max-w-prose text-[15px] leading-relaxed text-ink-2">For example: “Paid 500 to Ramesh for tea, then 12,000 for office rent by UPI. Asha returned 2,000 yesterday.” Up to 5 minutes.</p>
          <div className="flex flex-wrap gap-2">
            {recording && <Button variant="primary" onClick={() => void read(recording)}>Read the same recording again</Button>}
            <Button variant={recording ? "secondary" : "accent"} size="lg" icon={<Mic className="h-4 w-4" />} loading={recorder.state === "requesting"} onClick={() => void start()}>Start talking</Button>
          </div>
        </div>
      )}

      {step === "recording" && (
        <div className="space-y-5">
          <div className="flex items-center gap-4">
            <span className="h-3 w-3 rounded-full bg-accent" style={{ transform: `scale(${1 + recorder.level * 1.5})` }} aria-hidden="true" />
            <span role="status" className="text-[15px] font-medium text-ink">Listening</span>
            <span className="num text-[15px] text-ink-3">{clock(recorder.seconds)} of {clock(FIVE_MINUTES)}</span>
          </div>
          <Button variant="primary" size="lg" icon={<Square className="h-3.5 w-3.5 fill-current" />} onClick={() => void recorder.stop().then(read)}>I am done</Button>
        </div>
      )}

      {step === "reading" && (
        <div className="space-y-3">
          <p role="status" className="text-[15px] text-ink-2">Writing down your entries. A long recording can take a minute.</p>
          {[0, 1, 2].map((i) => <Skeleton key={i} className="h-14 w-full rounded-[10px]" />)}
        </div>
      )}

      {step === "check" && (
        <div className="space-y-5">
          {kept === 0 ? (
            <div className="space-y-4"><p className="text-[15px] text-ink-2">No payments were found in what you said.</p><Button onClick={() => setStep("ready")}>Record again</Button></div>
          ) : (
            <ul className="space-y-3">
              {rows.map((row, i) => (
                <li key={row.id}>
                  <div className="flex items-start gap-2">
                    <Textarea rows={2} aria-label={`Entry ${i + 1}`} maxLength={2000} value={row.text} disabled={saving} onChange={(e) => change(row.id, { text: e.target.value, sure: true, problem: undefined })} />
                    <Button size="icon" variant="ghost" aria-label={`Remove entry ${i + 1}`} disabled={saving} onClick={() => setRows((all) => all.filter((r) => r.id !== row.id))}><Trash2 className="h-4 w-4" /></Button>
                  </div>
                  {(row.problem || !row.sure) && <p className="mt-1 flex items-center gap-1.5 text-[13px] text-warn"><TriangleAlert className="h-3.5 w-3.5 shrink-0" />{row.problem ?? "Check the amount. Mira is not sure she heard it."}</p>}
                </li>
              ))}
            </ul>
          )}
          <details className="text-sm text-ink-2"><summary className="cursor-pointer font-medium text-ink">What Mira heard</summary><p className="mt-2 max-w-prose whitespace-pre-line leading-relaxed">{heard}</p></details>
        </div>
      )}
    </Sheet>
  );
}
