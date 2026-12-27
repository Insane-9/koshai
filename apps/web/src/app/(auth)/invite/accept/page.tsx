"use client";

import { Problem } from "@/components/report/problem";
import { useMutation, useQuery } from "@tanstack/react-query";
import { ArrowRight, Building2, CalendarClock, LogOut, UserRound } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useSyncExternalStore } from "react";
import { toast } from "sonner";
import { AuthHeading } from "@/components/auth/auth-shell";
import type { InvitationAccepted, InvitationPreview } from "@/components/org/types";
import { Button } from "@/components/ui/button";
import { Callout, Skeleton } from "@/components/ui/card";
import { api, ApiError, errorMessage } from "@/lib/api";
import { fmtDate } from "@/lib/format";
import { captureInvite, forgetCapturedInvite } from "@/lib/pending-invite";
import { useSession } from "@/lib/session";

const noSubscribe = () => () => undefined;

const PROBLEMS: Record<string, string> = {
  invitation_expired: "This invitation has expired. Ask whoever invited you to send a new one.",
  invitation_revoked: "This invitation was withdrawn.",
  invitation_used: "This invitation has already been used.",
  invitation_invalid: "This invitation link is not valid. Open it again from your email, exactly as it was sent.",
};

export default function AcceptInvitationPage() {
  const router = useRouter();
  const { session, loading, refresh, signOut } = useSession();
  const token = useSyncExternalStore(noSubscribe, captureInvite, () => null);

  // The token now lives in this tab's storage; take it out of the address bar and history.
  useEffect(() => {
    if (token && window.location.search.includes("token=")) window.history.replaceState(null, "", window.location.pathname);
  }, [token]);

  const preview = useQuery({
    queryKey: ["invitation-preview", token],
    queryFn: () => api.post<InvitationPreview>("/invitations/preview", { token }, { quiet401: true }),
    enabled: Boolean(token),
    retry: false,
    refetchOnWindowFocus: false,
  });

  const accept = useMutation({
    mutationFn: () => api.post<InvitationAccepted>("/invitations/accept", { token }),
    onSuccess: async (result) => {
      forgetCapturedInvite();
      await refresh();
      toast.success(`Welcome to ${result.workspace.name}`, { description: `You joined as ${result.role}.` });
      router.replace("/home");
    },
  });

  if (!token) {
    return (
      <>
        <AuthHeading title="Invitation link missing" subtitle="Open the link from your invitation email. If it has expired, ask for a new one." />
        <Link href="/login" className="text-sm font-medium text-accent hover:underline">Go to sign in</Link>
      </>
    );
  }

  if (preview.isPending || loading) {
    return (
      <div aria-busy="true" aria-label="Checking your invitation" className="space-y-3">
        <Skeleton className="h-9 w-64" /><Skeleton className="h-4 w-80 max-w-full" /><Skeleton className="mt-6 h-24 w-full" />
      </div>
    );
  }

  if (preview.error) {
    const code = preview.error instanceof ApiError ? preview.error.code : "";
    return (
      <>
        <AuthHeading title="This invitation cannot be used" subtitle={PROBLEMS[code] ?? errorMessage(preview.error)} />
        <Button onClick={() => { forgetCapturedInvite(); router.replace(session ? "/home" : "/login"); }}>{session ? "Go to my workspace" : "Go to sign in"}</Button>
      </>
    );
  }

  const inv = preview.data;
  const signedInAs = session?.user.email.toLowerCase() ?? null;
  const wrongAccount = signedInAs !== null && signedInAs !== inv.email.toLowerCase();
  const acceptError = accept.error ? (PROBLEMS[accept.error instanceof ApiError ? accept.error.code : ""] ?? errorMessage(accept.error)) : null;

  return (
    <>
      <AuthHeading title={`Join ${inv.workspace}`} subtitle={inv.invited_by ? `${inv.invited_by} invited you to KoshAI.` : "You were invited to KoshAI."} />
      <dl className="mb-6 space-y-3 rounded-[12px] border border-line bg-surface-2/50 p-4 text-sm">
        <Row icon={<Building2 className="h-4 w-4" />} label="Workspace">{inv.workspace}</Row>
        <Row icon={<UserRound className="h-4 w-4" />} label="Your role">{inv.role}</Row>
        <Row icon={<CalendarClock className="h-4 w-4" />} label="Access">
          {inv.membership_expires_at ? `Until ${fmtDate(inv.membership_expires_at)}` : "Ongoing"} · link valid until {fmtDate(inv.expires_at)}
        </Row>
      </dl>

      {!session ? (
        <div className="space-y-3">
          <p className="text-[13px] text-ink-3">This invitation is for <span className="font-medium text-ink">{inv.email}</span>. Sign in with that address, or create an account for it.</p>
          <Button variant="primary" size="lg" className="w-full" onClick={() => router.push(`/login?next=${encodeURIComponent("/invite/accept")}`)}>
            Sign in to accept <ArrowRight className="h-4 w-4" />
          </Button>
          <Button size="lg" className="w-full" onClick={() => router.push("/signup")}>Create an account</Button>
        </div>
      ) : wrongAccount ? (
        <div className="space-y-4">
          <Callout tone="warn" title="You are signed in with a different email">
            You are signed in as <span className="font-medium">{session.user.email}</span>, but this invitation was sent to <span className="font-medium">{inv.email}</span>. Sign out and sign in with that address.
          </Callout>
          <Button className="w-full" icon={<LogOut className="h-4 w-4" />} onClick={() => void signOut()}>Sign out</Button>
        </div>
      ) : (
        <div className="space-y-3">
          {session.workspace && <p className="text-[13px] text-ink-3">You will switch from {session.workspace.name} to {inv.workspace}. You can switch back at any time.</p>}
          {acceptError && <Problem className="text-[13px] text-neg">{acceptError}</Problem>}
          <Button variant="primary" size="lg" className="w-full" loading={accept.isPending} onClick={() => accept.mutate()}>
            Accept and join <ArrowRight className="h-4 w-4" />
          </Button>
          <button type="button" className="w-full text-center text-[13px] text-ink-3 hover:text-ink" onClick={() => { forgetCapturedInvite(); router.replace(session.workspace ? "/home" : "/onboarding"); }}>
            Not now
          </button>
        </div>
      )}
    </>
  );
}

function Row({ icon, label, children }: { icon: React.ReactNode; label: string; children: React.ReactNode }) {
  return (
    <div className="flex items-start gap-3">
      <span className="mt-0.5 text-ink-3" aria-hidden="true">{icon}</span>
      <div className="min-w-0"><dt className="text-xs text-ink-3">{label}</dt><dd className="text-ink">{children}</dd></div>
    </div>
  );
}
