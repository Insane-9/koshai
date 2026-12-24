"use client";

import { AlarmClock, Check, CircleDashed, Clock, MessageSquareText, SkipForward, TriangleAlert, X } from "lucide-react";
import { Avatar, Badge } from "@/components/ui/card";
import { Tooltip } from "@/components/ui/tooltip";
import { cn } from "@/lib/cn";
import { fmtDateTime, relativeTime } from "@/lib/format";
import { useNow } from "@/lib/use-now";
import { approvalsNeeded, signerOf, type ApprovalDecision, type ApprovalStep } from "./types";

const STEP_TONE: Record<ApprovalStep["status"], { dot: string; label: string; badge: "pos" | "neg" | "warn" | "neutral" }> = {
  approved: { dot: "border-pos bg-pos text-ink-inverse", label: "Approved", badge: "pos" },
  rejected: { dot: "border-neg bg-neg text-ink-inverse", label: "Rejected", badge: "neg" },
  active: { dot: "border-accent bg-accent-soft text-accent", label: "Waiting for approval", badge: "warn" },
  waiting: { dot: "border-line-strong bg-surface text-ink-3", label: "Not started", badge: "neutral" },
  skipped: { dot: "border-line-strong bg-surface-2 text-ink-3", label: "Skipped", badge: "neutral" },
};

function StepIcon({ status }: { status: ApprovalStep["status"] }) {
  const cls = "h-3.5 w-3.5";
  if (status === "approved") return <Check className={cls} strokeWidth={2.6} />;
  if (status === "rejected") return <X className={cls} strokeWidth={2.6} />;
  if (status === "active") return <Clock className={cls} />;
  if (status === "skipped") return <SkipForward className={cls} />;
  return <CircleDashed className={cls} />;
}

/** "Any one of 3", "All 3 must approve", "2 of 3 must approve". */
function modeLabel(step: ApprovalStep): string {
  const pool = step.approver_ids.length;
  if (step.mode === "all") return pool > 1 ? `All ${pool} must approve` : "Must approve";
  if (step.mode === "quorum") return pool > 0 ? `${approvalsNeeded(step)} of ${pool} must approve` : `${step.quorum} must approve`;
  return pool > 1 ? `Any one of ${pool}` : "One approver";
}

function DecisionRow({ decision }: { decision: ApprovalDecision }) {
  const approved = decision.decision === "approve";
  return (
    <li className="flex gap-2.5">
      <Avatar name={decision.decided_by_name} size={24} className="mt-0.5" />
      <div className="min-w-0 flex-1">
        <p className="text-[13px] leading-snug text-ink">
          <span className="font-medium">{decision.decided_by_name}</span>{" "}
          <span className={approved ? "text-pos" : "text-neg"}>{approved ? "approved" : "rejected"}</span>
          {decision.on_behalf_of_name && <span className="text-ink-2"> on behalf of <span className="font-medium text-ink">{decision.on_behalf_of_name}</span></span>}
        </p>
        <p className="text-xs text-ink-3"><time dateTime={decision.decided_at}>{fmtDateTime(decision.decided_at)}</time></p>
        {decision.comment && (
          <p className="mt-1.5 flex gap-2 whitespace-pre-wrap break-words rounded-[8px] border border-line bg-surface-2/60 px-2.5 py-2 text-[13px] leading-relaxed text-ink-2">
            <MessageSquareText className="mt-0.5 h-3.5 w-3.5 shrink-0 text-ink-3" aria-hidden="true" />
            <span className="min-w-0">{decision.comment}</span>
          </p>
        )}
      </div>
    </li>
  );
}

function StepCard({ step, decisions, last, now }: { step: ApprovalStep; decisions: ApprovalDecision[]; last: boolean; now: number }) {
  const tone = STEP_TONE[step.status];
  const approvals = new Set(decisions.filter((d) => d.decision === "approve").map(signerOf)).size;
  const needed = approvalsNeeded(step);
  const stateOf = (userId: string) => decisions.find((d) => signerOf(d) === userId)?.decision ?? null;
  const overdue = step.status === "active" && !step.escalated && step.escalate_at !== null && new Date(step.escalate_at).getTime() <= now;

  return (
    <li className="relative flex gap-3 pb-5 last:pb-0">
      {!last && <span className="absolute left-[13px] top-7 h-[calc(100%-28px)] w-px bg-line" aria-hidden="true" />}
      <span className={cn("relative z-[1] flex h-[27px] w-[27px] shrink-0 items-center justify-center rounded-full border", tone.dot)} aria-hidden="true">
        <StepIcon status={step.status} />
      </span>
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
          <h4 className="text-[13.5px] font-semibold text-ink">Step {step.step_no}</h4>
          <span className="text-[13px] text-ink-2">{modeLabel(step)}</span>
          <Badge tone={tone.badge} className="ml-auto">{tone.label}</Badge>
        </div>

        {step.approvers.length > 0 ? (
          <>
            {(step.status === "active" || step.mode !== "any") && step.status !== "waiting" && step.status !== "skipped" && (
              <p className="num mt-1 text-xs text-ink-3">{approvals} of {needed} {needed === 1 ? "approval" : "approvals"} received</p>
            )}
            <ul className="mt-2 flex flex-wrap gap-1.5" aria-label={`Approvers for step ${step.step_no}`}>
              {step.approvers.map((approver) => {
                const state = stateOf(approver.id);
                return (
                  <li key={approver.id} className={cn(
                    "inline-flex items-center gap-1.5 rounded-full border py-0.5 pl-0.5 pr-2 text-[12.5px]",
                    state === "approve" ? "border-pos/25 bg-pos-soft text-ink" : state === "reject" ? "border-neg/25 bg-neg-soft text-ink" : "border-line bg-surface text-ink-2",
                  )}>
                    <Avatar name={approver.name} size={20} />
                    <span className="max-w-[11rem] truncate">{approver.name}</span>
                    {state === "approve" && <><Check className="h-3 w-3 text-pos" strokeWidth={2.6} aria-hidden="true" /><span className="sr-only">approved</span></>}
                    {state === "reject" && <><X className="h-3 w-3 text-neg" strokeWidth={2.6} aria-hidden="true" /><span className="sr-only">rejected</span></>}
                    {state === null && step.status === "active" && <span className="sr-only">has not decided yet</span>}
                  </li>
                );
              })}
            </ul>
          </>
        ) : (
          <p className="mt-1 text-[13px] text-ink-3">
            {step.status === "skipped" ? "This step never started." : "Approvers are worked out when this step starts, from who holds each role at that moment."}
          </p>
        )}

        {decisions.length > 0 && (
          <ul className="mt-3 space-y-3">
            {decisions.map((decision) => <DecisionRow key={decision.id} decision={decision} />)}
          </ul>
        )}

        {step.status === "active" && step.escalated && (
          <p className="mt-2.5 flex items-start gap-1.5 text-xs text-warn">
            <TriangleAlert className="mt-px h-3.5 w-3.5 shrink-0" aria-hidden="true" />
            <span>Escalated — nobody acted in time, so the escalation contact and owners were added as approvers.</span>
          </p>
        )}
        {step.status === "active" && !step.escalated && step.escalate_at && (
          <Tooltip content={fmtDateTime(step.escalate_at)}>
            <p className={cn("mt-2.5 inline-flex items-center gap-1.5 text-xs", overdue ? "text-warn" : "text-ink-3")} tabIndex={0}>
              <AlarmClock className="h-3.5 w-3.5" aria-hidden="true" />
              {overdue ? "Overdue — escalating to the owners shortly" : <>Due {relativeTime(step.escalate_at)}, then it escalates to the owners</>}
            </p>
          </Tooltip>
        )}
        {step.status !== "active" && step.escalated && (
          <p className="mt-2 flex items-center gap-1.5 text-xs text-ink-3"><TriangleAlert className="h-3.5 w-3.5" aria-hidden="true" /> This step was escalated before it completed.</p>
        )}
        {step.completed_at && (step.status === "approved" || step.status === "rejected") && (
          <p className="mt-2 text-xs text-ink-3">Completed <time dateTime={step.completed_at}>{fmtDateTime(step.completed_at)}</time></p>
        )}
      </div>
    </li>
  );
}

/** Every step of a request in order: who can sign, who has, what they said and when it escalates. */
export function StepTimeline({ steps, decisions }: { steps: ApprovalStep[]; decisions: ApprovalDecision[] }) {
  const now = useNow();
  const ordered = [...steps].sort((a, b) => a.step_no - b.step_no);
  return (
    <ol className="list-none" aria-label="Approval steps">
      {ordered.map((step, index) => (
        <StepCard key={step.id} step={step} decisions={decisions.filter((d) => d.step_id === step.id)} last={index === ordered.length - 1} now={now} />
      ))}
    </ol>
  );
}
