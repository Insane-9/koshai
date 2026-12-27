"use client";

import { useEffect, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Checkbox, Field, Textarea } from "@/components/ui/input";
import { Dialog } from "@/components/ui/overlay";
import { errorMessage } from "@/lib/api";
import { onReport, sendReport, type Report } from "@/lib/report";

/** One dialog for the whole app. It shows exactly what will be sent before it is sent. */
export function ReportDialog() {
  const [report, setReport] = useState<Report | null>(null);
  const [open, setOpen] = useState(false);
  const [note, setNote] = useState("");
  const [withWords, setWithWords] = useState(true);
  const [withMessage, setWithMessage] = useState(true);
  const [whole, setWhole] = useState(false);
  const [sending, setSending] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  useEffect(() => {
    onReport((next) => { setReport(next); setNote(""); setWithWords(true); setWithMessage(true); setWhole(false); setProblem(null); setOpen(true); });
    return () => onReport(null);
  }, []);

  const general = report?.source === "other";
  const send = async () => {
    if (!report || (general && !note.trim())) return;
    setSending(true);
    setProblem(null);
    try {
      const { id } = await sendReport(whole && report.chat ? { ...report, shown: report.chat, said: undefined }
        : { ...report, shown: withMessage ? report.shown : "(The person kept the message private.)", said: withWords ? report.said : undefined }, note);
      setOpen(false);
      toast.success("Report sent. Thank you!", { description: `We will look into it soon. Your report number is ${id}.`, duration: 8000, cancel: undefined });
    } catch (err) {
      setProblem(errorMessage(err));
    } finally {
      setSending(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={setOpen} title="Report a problem" description="This goes to the people who run KoshAI, so they can fix it."
      footer={<><Button variant="ghost" onClick={() => setOpen(false)}>Cancel</Button><Button variant="primary" loading={sending} disabled={general && !note.trim()} onClick={() => void send()}>Send report</Button></>}>
      <div className="space-y-4">
        {report && !general && (
          <div>
            {report.chat && (
              <div role="radiogroup" aria-label="What to report" className="mb-3 flex flex-wrap gap-2">
                {([[false, "Only this reply"], [true, "The whole chat"]] as const).map(([value, label]) => (
                  <button key={label} type="button" role="radio" aria-checked={whole === value} onClick={() => setWhole(value)}
                    className={`rounded-full border px-3 py-1.5 text-[13px] ${whole === value ? "border-accent bg-accent-soft font-medium text-ink" : "border-line text-ink-2 hover:border-line-strong"}`}>{label}</button>
                ))}
              </div>
            )}
            <p className="text-[13px] font-medium text-ink">{whole ? "The chat" : "The message"}</p>
            <p className="mt-1 max-h-32 overflow-y-auto whitespace-pre-wrap break-words rounded-[10px] border border-line bg-surface-2/50 px-3 py-2 text-[13px] text-ink-2">{whole ? report.chat : report.shown}</p>
            {report.source === "mira" && !whole && (
              <label className="mt-2 flex items-start gap-2 text-[13px] text-ink-2">
                <Checkbox className="mt-0.5" checked={withMessage} onChange={(e) => setWithMessage(e.target.checked)} />
                <span>Send this message too. Untick it if it holds figures you want to keep private.</span>
              </label>
            )}
          </div>
        )}
        {report?.said && !whole && (
          <label className="flex items-start gap-2 text-[13px] text-ink-2">
            <Checkbox className="mt-0.5" checked={withWords} onChange={(e) => setWithWords(e.target.checked)} />
            <span className="min-w-0 break-words">Include what I said: “{report.said}”</span>
          </label>
        )}
        <Field label="What went wrong?" optional={!general}>
          {(field) => <Textarea {...field} rows={3} maxLength={1000} value={note} onChange={(e) => setNote(e.target.value)} placeholder="What did you expect to happen?" />}
        </Field>
        <p className="text-[12px] text-ink-3">We also get your name, workspace, this page, the time and your browser. Please leave out passwords and codes.</p>
        {problem && <p role="alert" className="text-[13px] text-neg">{problem}</p>}
      </div>
    </Dialog>
  );
}
