"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { BellRing, Ban, Check, Copy, Hourglass, LockKeyhole, ShieldCheck, Undo2, UserRoundCheck, X } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Badge, Callout, Skeleton, StatusBadge } from "@/components/ui/card";
import { ConfirmDialog } from "@/components/ui/confirm";
import { Field, Textarea } from "@/components/ui/input";
import { Dialog, Sheet } from "@/components/ui/overlay";
import { Money } from "@/components/ui/table";
import { api, ApiError, errorMessage } from "@/lib/api";
import { fmtDate, fmtDateTime, relativeTime, shortHash } from "@/lib/format";
import { useSession } from "@/lib/session";
import { describePolicy, SYSTEM_ONLY_LOOKUP } from "./policy-text";
import { StepTimeline } from "./step-timeline";
import { SubjectPreview } from "./subject-preview";
import {
  approvalKeys, approvalsNeeded, delegationFor, signerOf, subjectLabel,
  type ApprovalDetail, type Delegation, type PoliciesResponse,
} from "./types";

type DecisionKind = "approve" | "reject";
interface Notice { id: string; tone: "warn" | "neg" | "info"; title: string; body: string }

/** Where a failed decision is explained: inside the dialog (try again) or on the request (state changed). */
interface Outcome { where: "dialog" | "request"; tone: Notice["tone"]; title: string; body: string; field?: "comment" }

/** Every way the engine can refuse a decision, in words that say what happened and what to do. */
function explainDecisionError(error: unknown, kind: DecisionKind, request: ApprovalDetail): Outcome {
  const verb = kind === "approve" ? "approved" : "rejected";
  if (!(error instanceof ApiError)) {
    return { where: "dialog", tone: "neg", title: "Something went wrong", body: errorMessage(error) };
  }
  switch (error.code) {
    case "stale_version":
      return {
        where: "request", tone: "warn", title: "Someone else just acted on this request",
        body: "It changed while you were reviewing it, so your decision was not recorded. This is the latest state — check it and decide again if it still needs you.",
      };
    case "already_resolved":
      return { where: "request", tone: "info", title: "This request is already resolved", body: `${error.message} Your decision was not needed and nothing was recorded.` };
    case "already_decided":
      return {
        where: "request", tone: "info", title: "A decision is already recorded for you on this step",
        body: "Nobody signs the same step twice, in person or through a delegation. Nothing new was recorded.",
      };
    case "no_active_step":
      return { where: "request", tone: "warn", title: "This request has no step waiting for a decision", body: "It was reloaded so you can see where it stands." };
    case "sod_violation":
      return {
        where: "request", tone: "neg", title: "You cannot approve your own submission",
        body: "Segregation of duties: whoever submits a request can never be the one who approves it — directly or through a delegation. Someone else must decide this one.",
      };
    case "not_an_approver":
      return {
        where: "request", tone: "warn", title: "This request is not waiting on you",
        body: "You are not an approver on the current step. It may have been re-routed, or a delegation that covered it may have ended or may not cover this amount.",
      };
    case "payload_changed":
      return {
        where: "request", tone: "neg", title: "The item changed after it was submitted",
        body: `What ${request.submitted_by_name} submitted no longer matches the item, so it cannot be approved as it stands and nothing was posted. Ask them to submit it again.`,
      };
    case "proposal_not_pending":
      return { where: "request", tone: "warn", title: "The item behind this request is no longer pending", body: "It was already posted, withdrawn or rejected elsewhere. Nothing was changed." };
    case "no_eligible_approver":
      return { where: "request", tone: "neg", title: "Nobody is eligible to approve the next step", body: `${error.message} Your approval was not recorded.` };
    case "comment_required":
      return { where: "dialog", tone: "neg", title: "A reason is needed", body: "Say why you are rejecting this — the submitter sees it.", field: "comment" };
    case "step_up_required":
      return {
        where: "dialog", tone: "warn", title: "Authenticator code needed",
        body: `This approval is high-value or sensitive, so it needs a code from your authenticator app. Nothing was ${verb}.`,
      };
    case "network":
      return { where: "dialog", tone: "neg", title: "You appear to be offline", body: `Nothing was ${verb}. Check your connection and try again.` };
    default:
      return { where: "dialog", tone: "neg", title: `Could not be ${verb}`, body: `${error.message} Nothing was ${verb}.` };
  }
}

function effectOfApproval(subjectType: string): string {
  if (subjectType === "journal") return "The entry is posted to the ledger and sealed into the hash chain.";
  if (subjectType === "journal_reversal") return "The reversal is posted to the ledger.";
  return `The ${subjectLabel(subjectType).toLowerCase()} is fully approved and has taken effect.`;
}

function names(list: { name: string }[], max = 3): string {
  const shown = list.slice(0, max).map((p) => p.name);
  const rest = list.length - shown.length;
  if (rest > 0) return `${shown.join(", ")} and ${rest} more`;
  if (shown.length <= 1) return shown[0] ?? "an approver";
  return `${shown.slice(0, -1).join(", ")} and ${shown[shown.length - 1]}`;
}

/** Approve (comment optional) or reject (reason required). Sends the version that was reviewed. */
function DecisionDialog({
  kind, request, isFinal, onClose, onSubmit,
}: {
  kind: DecisionKind; request: ApprovalDetail; isFinal: boolean; onClose: () => void;
  onSubmit: (comment: string) => Promise<Outcome | null>;
}) {
  const [comment, setComment] = useState("");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Outcome | null>(null);
  const approve = kind === "approve";
  const valid = approve || comment.trim().length > 0;

  const submit = async () => {
    setBusy(true);
    setProblem(null);
    const outcome = await onSubmit(comment);
    setBusy(false);
    if (outcome) setProblem(outcome);
  };

  return (
    <Dialog
      open
      onOpenChange={(open) => { if (!open && !busy) onClose(); }}
      size="md"
      title={approve ? "Approve this request" : "Reject this request"}
      description={
        approve
          ? isFinal ? `This is the last approval needed. ${effectOfApproval(request.subject_type)}` : "Your approval is recorded on this step. More approvals are needed before anything takes effect."
          : `The request stops here and ${request.submitted_by_name} is told why. Nothing takes effect.`
      }
      footer={
        <>
          <Button variant="ghost" disabled={busy} onClick={onClose}>Cancel</Button>
          <Button variant={approve ? "primary" : "danger"} loading={busy} disabled={!valid} icon={approve ? <Check className="h-4 w-4" /> : <X className="h-4 w-4" />} onClick={() => void submit()}>
            {approve ? "Approve" : "Reject request"}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        <div className="flex items-start justify-between gap-4 rounded-[10px] border border-line bg-surface-2/50 px-3.5 py-3">
          <div className="min-w-0">
            <p className="break-words text-sm font-medium text-ink">{request.title}</p>
            <p className="mt-0.5 text-xs text-ink-3">{subjectLabel(request.subject_type)} · submitted by {request.submitted_by_name}</p>
          </div>
          <Money value={request.amount_minor} dashZero className="shrink-0 text-sm font-medium text-ink" />
        </div>
        <Field
          label={approve ? "Comment" : "Reason for rejecting"}
          optional={approve}
          hint={approve ? "Recorded with your approval in the audit trail." : "Required. The submitter sees this, and it stays in the audit trail."}
          error={problem?.field === "comment" ? problem.body : null}
        >
          {(props) => (
            <Textarea {...props} value={comment} onChange={(e) => setComment(e.target.value)} maxLength={2000} autoFocus
              placeholder={approve ? "e.g. Checked against the purchase order" : "e.g. Wrong expense account — this is a capital purchase"} />
          )}
        </Field>
        {approve && request.requires_step_up && (
          <p className="flex items-start gap-2 text-[13px] leading-relaxed text-ink-2">
            <LockKeyhole className="mt-0.5 h-4 w-4 shrink-0 text-accent" aria-hidden="true" />
            High-value or sensitive: you will be asked for a 6-digit code from your authenticator app unless you entered one in the last few minutes.
          </p>
        )}
        {problem && !problem.field && <Callout tone={problem.tone} title={problem.title}>{problem.body}</Callout>}
      </div>
    </Dialog>
  );
}

function ResolutionNote({ request, policies }: { request: ApprovalDetail; policies: PoliciesResponse | undefined }) {
  const policy = request.policy_id ? policies?.items.find((p) => p.id === request.policy_id) : undefined;
  if (request.resolution === "solo_self_approved") {
    return (
      <Callout tone="info" icon={<UserRoundCheck className="h-4 w-4 text-info" />} title="Self-approved in solo mode">
        {request.decisions.length > 0
          ? `This was waiting for a second person, but everyone else who could approve left the workspace. ${request.submitted_by_name}, as the only approver remaining, confirmed it themselves.`
          : `${request.submitted_by_name} was the only person in the workspace who could approve when this was submitted, so it was approved at once.`}{" "}
        It is marked as self-approved in the audit trail. Adding a second approver turns on dual control.
      </Callout>
    );
  }
  if (request.resolution === "policy") {
    return (
      <div className="rounded-[10px] border border-line bg-surface-2/50 px-3.5 py-3 text-[13px] leading-relaxed text-ink-2">
        <span className="font-semibold text-ink">Routed by {policy ? <>the policy “{policy.name}”</> : "an approval policy"}.</span>{" "}
        {policy ? describePolicy(policy, SYSTEM_ONLY_LOOKUP) : "The steps below are the ones that policy set out when this was submitted."}
        {policy && !policy.require_sod && " This policy lets a submitter approve their own request."}
      </div>
    );
  }
  if (request.resolution === "default_dual_control") {
    return (
      <div className="rounded-[10px] border border-line bg-surface-2/50 px-3.5 py-3 text-[13px] leading-relaxed text-ink-2">
        <span className="font-semibold text-ink">Default dual control.</span>{" "}
        No approval policy matched, so any one other person who is allowed to approve can decide — never the person who submitted it.
      </div>
    );
  }
  return null;
}

function OutcomeBanner({ request }: { request: ApprovalDetail }) {
  const when = request.resolved_at ? fmtDateTime(request.resolved_at) : null;
  if (request.status === "approved" && request.resolution !== "solo_self_approved") {
    return <Callout tone="pos" icon={<Check className="h-4 w-4 text-pos" />} title="Approved">{effectOfApproval(request.subject_type)}{when && ` Resolved ${when}.`}</Callout>;
  }
  if (request.status === "rejected") {
    const last = [...request.decisions].reverse().find((d) => d.decision === "reject");
    return (
      <Callout tone="neg" icon={<X className="h-4 w-4 text-neg" />} title={last ? `Rejected by ${last.decided_by_name}` : "Rejected"}>
        Nothing took effect.{when && ` Resolved ${when}.`}
      </Callout>
    );
  }
  if (request.status === "cancelled") {
    return <Callout tone="neutral" icon={<Undo2 className="h-4 w-4 text-ink-3" />} title="Withdrawn">This request was withdrawn before it was decided. Nothing took effect.{when && ` Withdrawn ${when}.`}</Callout>;
  }
  if (request.status === "failed") {
    return <Callout tone="neg" icon={<Ban className="h-4 w-4 text-neg" />} title="Approved, but it could not be carried out">{request.failure_reason ?? "The action behind this request failed. Nothing was posted."}</Callout>;
  }
  return null;
}

/** Detail drawer for one approval request: what it does, who has to sign, and the actions the viewer may take. */
export function RequestSheet({ requestId, onClose }: { requestId: string | null; onClose: () => void }) {
  const { session, can } = useSession();
  const queryClient = useQueryClient();
  const me = session?.user.id ?? "";
  const [dialog, setDialog] = useState<{ id: string; kind: DecisionKind | "withdraw" } | null>(null);
  const [notice, setNotice] = useState<Notice | null>(null);
  const [reminding, setReminding] = useState(false);
  const [withdrawBusy, setWithdrawBusy] = useState(false);
  const [withdrawError, setWithdrawError] = useState<string | null>(null);

  const detail = useQuery({
    queryKey: approvalKeys.detail(requestId),
    queryFn: () => api.get<ApprovalDetail>(`/approvals/${requestId}`),
    enabled: Boolean(requestId),
  });
  const request = detail.data && detail.data.id === requestId ? detail.data : undefined;
  const pending = request?.status === "pending";

  const policies = useQuery({
    queryKey: approvalKeys.policies,
    queryFn: () => api.get<PoliciesResponse>("/approval-policies"),
    enabled: Boolean(request?.policy_id) && can("org.read"),
    staleTime: 60_000,
  });
  const delegations = useQuery({
    queryKey: approvalKeys.delegations,
    queryFn: () => api.get<{ items: Delegation[] }>("/delegations"),
    enabled: Boolean(pending),
  });

  const active = request?.steps.find((step) => step.status === "active") ?? null;
  const direct = Boolean(active?.approver_ids.includes(me));
  const delegation = request && active && !direct ? delegationFor(delegations.data?.items, me, request, active.approver_ids) : null;
  const signer = direct ? me : delegation?.from_user_id ?? null;
  const stepDecisions = request && active ? request.decisions.filter((d) => d.step_id === active.id) : [];
  const alreadySigned = signer !== null && stepDecisions.some((d) => signerOf(d) === signer);
  const canDecide = Boolean(pending && active && signer && !alreadySigned && can("approvals.decide"));
  const isSubmitter = request?.submitted_by === me;
  const canWithdraw = Boolean(pending && (isSubmitter || can("org.policies.manage")));

  const approvalsSoFar = new Set(stepDecisions.filter((d) => d.decision === "approve").map(signerOf)).size;
  const needed = active ? approvalsNeeded(active) : 1;
  const lastStep = request && active ? active.step_no >= Math.max(...request.steps.map((s) => s.step_no)) : false;
  const isFinal = lastStep && approvalsSoFar + 1 >= needed;
  const waitingOn = active ? active.approvers.filter((a) => !stepDecisions.some((d) => signerOf(d) === a.id)) : [];

  const refreshLists = (alsoLedger: boolean) => {
    void queryClient.invalidateQueries({ queryKey: approvalKeys.inbox });
    void queryClient.invalidateQueries({ queryKey: ["approvals", "list"] });
    void queryClient.invalidateQueries({ queryKey: ["badge", "approvals"] });
    void queryClient.invalidateQueries({ queryKey: ["proposals"] });
    if (alsoLedger) {
      for (const key of ["journals", "journal", "accounts", "dashboard"]) void queryClient.invalidateQueries({ queryKey: [key] });
    }
  };

  const decide = async (kind: DecisionKind, comment: string): Promise<Outcome | null> => {
    if (!request) return null;
    try {
      const updated = await api.post<ApprovalDetail>(`/approvals/${request.id}/decide`, {
        decision: kind, version: request.version, comment: comment.trim() || undefined,
      });
      queryClient.setQueryData(approvalKeys.detail(request.id), { ...updated, requires_step_up: request.requires_step_up });
      refreshLists(updated.status === "approved");
      setNotice(null);
      setDialog(null);
      if (kind === "reject") {
        toast.success("Request rejected", { description: `${request.submitted_by_name} has been told why. Nothing took effect.` });
      } else if (updated.status === "approved") {
        toast.success("Approved", { description: effectOfApproval(updated.subject_type) });
      } else {
        const next = updated.steps.find((step) => step.status === "active");
        const moved = next && active && next.step_no !== active.step_no;
        toast.success("Your approval is recorded", {
          description: moved
            ? `Step ${next.step_no} is now with ${names(next.approvers)}.`
            : `${Math.max(1, needed - approvalsSoFar - 1)} more ${needed - approvalsSoFar - 1 === 1 ? "approval is" : "approvals are"} needed on this step.`,
        });
      }
      return null;
    } catch (error) {
      const outcome = explainDecisionError(error, kind, request);
      if (outcome.where === "dialog") return outcome;
      // The request moved on (or will never accept this decision): show its real state.
      setDialog(null);
      setNotice({ id: request.id, tone: outcome.tone, title: outcome.title, body: outcome.body });
      await detail.refetch();
      refreshLists(false);
      return null;
    }
  };

  const withdraw = async () => {
    if (!request) return;
    setWithdrawBusy(true);
    setWithdrawError(null);
    try {
      const updated = await api.post<ApprovalDetail>(`/approvals/${request.id}/cancel`);
      queryClient.setQueryData(approvalKeys.detail(request.id), { ...updated, requires_step_up: request.requires_step_up });
      refreshLists(false);
      setNotice(null);
      setDialog(null);
      toast.success("Request withdrawn", { description: "Approvers no longer see it. Nothing took effect." });
    } catch (error) {
      if (error instanceof ApiError && error.code === "already_resolved") {
        setDialog(null);
        setNotice({ id: request.id, tone: "info", title: "Too late to withdraw", body: `${error.message} It was decided before your withdrawal arrived.` });
        await detail.refetch();
        refreshLists(false);
      } else {
        setWithdrawError(errorMessage(error));
      }
    } finally {
      setWithdrawBusy(false);
    }
  };

  const remindThem = async () => {
    if (!request) return;
    setReminding(true);
    try {
      const { reminded } = await api.post<{ reminded: string[] }>(`/approvals/${request.id}/remind`, {});
      toast.success(`Reminded ${names(reminded.map((name) => ({ name })))}`);
    } catch (error) {
      if (error instanceof ApiError && error.code === "already_reminded") toast.info(error.message);
      else toast.error(errorMessage(error));
    } finally {
      setReminding(false);
    }
  };

  const missing = detail.error instanceof ApiError && detail.error.status === 404;
  const openDialog = dialog && request && dialog.id === request.id ? dialog.kind : null;
  const shownNotice = notice && notice.id === requestId ? notice : null;

  const footer = !request || !pending ? undefined : (
    <>
      {canWithdraw && (
        <Button variant="ghost" className="mr-auto" icon={<Undo2 className="h-4 w-4" />} onClick={() => { setWithdrawError(null); setDialog({ id: request.id, kind: "withdraw" }); }}>
          Withdraw
        </Button>
      )}
      {canDecide ? (
        <>
          <Button icon={<X className="h-4 w-4" />} onClick={() => setDialog({ id: request.id, kind: "reject" })}>Reject</Button>
          <Button variant="primary" icon={request.requires_step_up ? <LockKeyhole className="h-4 w-4" /> : <Check className="h-4 w-4" />} onClick={() => setDialog({ id: request.id, kind: "approve" })}>
            Approve
          </Button>
        </>
      ) : (
        <p className="flex min-w-0 items-center gap-2 text-[13px] text-ink-3">
          <Hourglass className="h-4 w-4 shrink-0" aria-hidden="true" />
          <span className="min-w-0">
            {alreadySigned ? "Your decision is recorded. " : ""}
            {waitingOn.length > 0 ? `Waiting on ${names(waitingOn)}.` : "Waiting for a decision."}
          </span>
          {waitingOn.some((x) => x.id !== me) && <Button size="sm" className="shrink-0" icon={<BellRing className="h-3.5 w-3.5" />} loading={reminding} onClick={() => void remindThem()}>Remind</Button>}
        </p>
      )}
    </>
  );

  return (
    <>
      <Sheet
        open={Boolean(requestId)}
        onOpenChange={(open) => { if (!open) onClose(); }}
        width="lg"
        title={request ? request.title : "Approval request"}
        description={request ? `${subjectLabel(request.subject_type)} · submitted by ${isSubmitter ? "you" : request.submitted_by_name} ${relativeTime(request.created_at)}` : undefined}
        footer={footer}
      >
        {requestId && !request && detail.isPending && (
          <div className="space-y-3" aria-busy="true" aria-label="Loading request">
            <Skeleton className="h-6 w-1/3" /><Skeleton className="h-9 w-1/2" /><Skeleton className="h-32 w-full" /><Skeleton className="h-24 w-full" />
          </div>
        )}
        {detail.error && !request && (
          <Callout tone="neg" title={missing ? "This request could not be found" : "Could not load this request"}>
            {missing ? "It may belong to another workspace, or the link may be wrong." : errorMessage(detail.error)}
            {!missing && <div className="mt-2"><Button size="sm" onClick={() => void detail.refetch()}>Try again</Button></div>}
          </Callout>
        )}

        {request && (
          <div className="space-y-6">
            {shownNotice && (
              <Callout tone={shownNotice.tone} title={shownNotice.title}>
                {shownNotice.body}
              </Callout>
            )}

            <div>
              <div className="flex flex-wrap items-center gap-2">
                <StatusBadge status={request.status === "cancelled" ? "withdrawn" : request.status} />
                <Badge>{subjectLabel(request.subject_type)}</Badge>
                {request.resolution === "solo_self_approved" && <Badge tone="info"><UserRoundCheck className="h-3 w-3" /> Self-approved</Badge>}
                {pending && request.requires_step_up && <Badge tone="accent"><LockKeyhole className="h-3 w-3" /> Needs authenticator</Badge>}
              </div>
              {Number(request.amount_minor) > 0 && (
                <p className="display mt-3 text-[34px] leading-none text-ink"><Money value={request.amount_minor} paise="auto" /></p>
              )}
              <p className="mt-2 text-[13px] text-ink-3">
                Submitted by <span className="text-ink-2">{request.submitted_by_name}</span> on <time dateTime={request.created_at}>{fmtDateTime(request.created_at)}</time>
              </p>
            </div>

            <OutcomeBanner request={request} />

            {pending && delegation && (
              <Callout tone="info" icon={<UserRoundCheck className="h-4 w-4 text-info" />} title={`You are acting for ${delegation.from_name}`}>
                They delegated their approvals to you until {fmtDate(delegation.ends_at)}. Your decision is recorded as made on their behalf.
              </Callout>
            )}
            {pending && isSubmitter && canDecide && direct && (
              <Callout tone="warn" icon={<UserRoundCheck className="h-4 w-4 text-warn" />} title="You are the only approver left">
                Nobody else in the workspace can approve this any more, so you may confirm your own request. It will be recorded as self-approved in the audit trail.
              </Callout>
            )}
            {pending && isSubmitter && !canDecide && (
              <Callout tone="neutral" title="You submitted this request">
                Someone else has to approve it — the person who submits a request never approves it. You can withdraw it while it is still pending.
              </Callout>
            )}

            <section aria-labelledby="approval-subject" className="space-y-3">
              <h3 id="approval-subject" className="eyebrow">What is being approved</h3>
              <SubjectPreview request={request} />
            </section>

            <section aria-labelledby="approval-trail" className="space-y-3">
              <h3 id="approval-trail" className="eyebrow">Approval trail</h3>
              <ResolutionNote request={request} policies={policies.data} />
              {request.steps.length > 0 && <StepTimeline steps={request.steps} decisions={request.decisions} />}
            </section>

            <section className="rounded-[12px] border border-line bg-surface-2/50 p-4">
              <h3 className="flex items-center gap-2 text-[13.5px] font-semibold text-ink"><ShieldCheck className="h-4 w-4 text-pos" /> Locked to what was submitted</h3>
              <p className="mt-1 text-[12.5px] leading-relaxed text-ink-3">
                A fingerprint of the item was taken at submission. If the item is edited afterwards, the fingerprint no longer matches and the approval is refused.
              </p>
              <div className="mt-2 flex items-center justify-between gap-3">
                <span className="text-[12.5px] text-ink-3">Fingerprint (SHA-256)</span>
                <button type="button" className="code inline-flex items-center gap-1.5 text-[12px] text-ink-2 hover:text-ink" title={request.payload_hash_hex}
                  aria-label="Copy submission fingerprint"
                  onClick={() => navigator.clipboard.writeText(request.payload_hash_hex).then(() => toast.success("Fingerprint copied"), () => toast.error("Could not copy"))}>
                  {shortHash(request.payload_hash_hex, 10)} <Copy className="h-3 w-3" aria-hidden="true" />
                </button>
              </div>
            </section>
          </div>
        )}
      </Sheet>

      {request && (openDialog === "approve" || openDialog === "reject") && (
        <DecisionDialog
          key={`${request.id}:${openDialog}:${request.version}`}
          kind={openDialog}
          request={request}
          isFinal={isFinal}
          onClose={() => setDialog(null)}
          onSubmit={(comment) => decide(openDialog, comment)}
        />
      )}

      {request && (
        <ConfirmDialog
          open={openDialog === "withdraw"}
          onOpenChange={(open) => { if (!open) setDialog(null); }}
          title="Withdraw this request?"
          description="Approvers stop seeing it and nothing takes effect. This cannot be undone — to go ahead later, submit it again."
          confirmLabel="Withdraw request"
          busy={withdrawBusy}
          error={withdrawError}
          onConfirm={() => void withdraw()}
        >
          <div className="flex items-start justify-between gap-4 rounded-[10px] border border-line bg-surface-2/50 px-3.5 py-3">
            <div className="min-w-0">
              <p className="break-words text-sm font-medium text-ink">{request.title}</p>
              <p className="mt-0.5 text-xs text-ink-3">{subjectLabel(request.subject_type)} · submitted by {request.submitted_by_name}</p>
            </div>
            <Money value={request.amount_minor} dashZero className="shrink-0 text-sm font-medium text-ink" />
          </div>
        </ConfirmDialog>
      )}
    </>
  );
}
