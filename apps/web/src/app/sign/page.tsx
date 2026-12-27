"use client";

import { Problem } from "@/components/report/problem";
import { useMutation, useQuery } from "@tanstack/react-query";
import { CheckCircle2, Download, FileText, Lock, Mail, ShieldCheck, XCircle } from "lucide-react";
import { useEffect, useState, useSyncExternalStore } from "react";
import { Wordmark } from "@/components/brand";
import { ThemeMenu } from "@/components/theme-menu";
import { Button } from "@/components/ui/button";
import { Callout, Skeleton } from "@/components/ui/card";
import { Checkbox, Field, Input, Textarea } from "@/components/ui/input";
import { OtpInput } from "@/components/ui/otp";
import { api, ApiError, errorMessage } from "@/lib/api";
import { cn } from "@/lib/cn";
import { fmtDate, shortHash } from "@/lib/format";

/*
 * Public signing page. The signer has no KoshAI account. The emailed link carries a single-use
 * token in the URL fragment (#t=…), which browsers never send to any server. We read it once, keep
 * it in memory only, and remove it from the address bar. Every request sends it as a header.
 */

interface SignSession {
  reference: string;
  title: string;
  issued_by: string;
  signer_name: string;
  expires_at: string;
  document_sha256: string;
  clauses: { id: string; title: string; text: string }[];
  review_banner: string | null;
  consent_text: string;
  otp_verified: boolean;
}
interface Signed { status: "signed"; signed_at: string; certificate_id: string; document_sha256: string; reference: string }

let captured: string | null | undefined;
function readToken(): string | null {
  if (captured === undefined) {
    const match = /(?:^#|&)t=([A-Za-z0-9_-]{32,128})/.exec(window.location.hash);
    captured = match?.[1] ?? null;
  }
  return captured;
}
const noSubscribe = () => () => undefined;

const LINK_PROBLEMS: Record<string, { title: string; body: string }> = {
  link_used: { title: "This document has already been completed", body: "The link cannot be used again. Ask the sender if you need a copy." },
  link_expired: { title: "This signing link has expired", body: "Ask the sender to send you a new one." },
  link_withdrawn: { title: "The sender withdrew this document", body: "There is nothing to sign. Contact the sender if you think this is a mistake." },
  link_locked: { title: "This link is locked", body: "There were too many failed attempts. Ask the sender for a new link." },
  link_invalid: { title: "This signing link is not valid", body: "Open the link again from your email, exactly as it was sent." },
};

type Step = "review" | "email" | "code" | "sign" | "decline";

export default function SignPage() {
  const token = useSyncExternalStore(noSubscribe, readToken, () => null);
  const headers = token ? { "X-Signing-Token": token } : undefined;
  const [step, setStep] = useState<Step>("review");
  const [email, setEmail] = useState("");
  const [code, setCode] = useState("");
  const [grant, setGrant] = useState<string | null>(null);
  const [typedName, setTypedName] = useState("");
  const [consent, setConsent] = useState(false);
  const [reason, setReason] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [signed, setSigned] = useState<Signed | null>(null);
  const [declined, setDeclined] = useState(false);

  // Scrub the token from the address bar and history once it has been read.
  useEffect(() => {
    if (token && window.location.hash) window.history.replaceState(null, "", window.location.pathname);
  }, [token]);

  const session = useQuery({
    queryKey: ["sign-session", token],
    queryFn: () => api.get<SignSession>("/sign/session", undefined, { headers, quiet401: true }),
    enabled: Boolean(token) && !signed && !declined,
    retry: false,
    refetchOnWindowFocus: false,
  });
  const doc = session.data;

  const [linkProblem, setLinkProblem] = useState<string | null>(null);
  const fail = (e: unknown) => {
    // The link can stop working mid-flow (used, withdrawn, locked, expired): show the same page as on open.
    if (e instanceof ApiError && LINK_PROBLEMS[e.code]) { setLinkProblem(e.code); return; }
    // The email confirmation lapsed (or was never done in this tab): confirm it again.
    if (e instanceof ApiError && e.code === "otp_required") { setGrant(null); setStep("email"); }
    setError(errorMessage(e));
  };
  const sendCode = useMutation({
    mutationFn: () => api.post("/sign/otp", { email: email.trim() }, { headers, quiet401: true }),
    onSuccess: () => { setError(null); setCode(""); setStep("code"); },
    onError: fail,
  });
  const verify = useMutation({
    mutationFn: (value: string) => api.post<{ grant: string }>("/sign/verify", { code: value }, { headers, quiet401: true }),
    onSuccess: (r) => { setError(null); setGrant(r.grant); setStep("sign"); },
    onError: (e) => { setCode(""); fail(e); },
  });
  const complete = useMutation({
    mutationFn: () => api.post<Signed>("/sign/complete", { grant, typed_name: typedName, consent }, { headers, quiet401: true }),
    onSuccess: (r) => { setError(null); setSigned(r); },
    onError: fail,
  });
  const decline = useMutation({
    mutationFn: () => api.post("/sign/decline", { grant, reason: reason.trim() || null }, { headers, quiet401: true }),
    onSuccess: () => { setError(null); setDeclined(true); },
    onError: fail,
  });

  const downloadPdf = async () => {
    if (!token) return;
    const response = await fetch("/api/v1/sign/document", { headers: { "X-Signing-Token": token }, cache: "no-store" });
    if (!response.ok) { setError("The document could not be downloaded. Try again."); return; }
    const url = URL.createObjectURL(await response.blob());
    const a = document.createElement("a");
    a.href = url;
    a.download = `${doc?.reference ?? "document"}.pdf`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };

  const problem = !token ? LINK_PROBLEMS.link_invalid
    : linkProblem ? LINK_PROBLEMS[linkProblem]
    : session.error instanceof ApiError ? (LINK_PROBLEMS[session.error.code] ?? { title: "This document cannot be opened", body: session.error.message }) : null;

  return (
    <div className="min-h-dvh bg-bg">
      <header className="border-b border-line bg-surface/80 px-5 py-4 backdrop-blur">
        <div className="mx-auto flex max-w-3xl items-center justify-between gap-4">
          <Wordmark size={24} />
          <div className="flex items-center gap-2">
            <span className="flex items-center gap-1.5 text-xs text-ink-3"><Lock className="h-3.5 w-3.5" /> Secure signing</span>
            <ThemeMenu className="-my-1.5" />
          </div>
        </div>
      </header>

      <main id="main" className="mx-auto max-w-3xl px-5 py-8">
        {problem ? (
          <Card tone="neg" icon={<XCircle className="h-6 w-6" />} title={problem.title}>{problem.body}</Card>
        ) : signed ? (
          <Card tone="pos" icon={<CheckCircle2 className="h-6 w-6" />} title="Signed. Thank you.">
            <p>You signed <strong className="text-ink">{doc?.title}</strong> for {doc?.issued_by}. A confirmation has been sent to your email.</p>
            <dl className="mt-4 space-y-1 text-[13px]">
              <div className="flex justify-between gap-4"><dt className="text-ink-3">Certificate</dt><dd className="code">{signed.certificate_id}</dd></div>
              <div className="flex justify-between gap-4"><dt className="text-ink-3">Document fingerprint</dt><dd className="code" title={signed.document_sha256}>{shortHash(signed.document_sha256, 10)}</dd></div>
            </dl>
            <p className="mt-4 text-[13px] text-ink-3">You can close this page.</p>
          </Card>
        ) : declined ? (
          <Card tone="neutral" icon={<XCircle className="h-6 w-6" />} title="You declined this document">{doc?.issued_by} has been told. You can close this page.</Card>
        ) : session.isPending || !doc ? (
          <div className="space-y-4"><Skeleton className="h-8 w-2/3" /><Skeleton className="h-64 w-full" /></div>
        ) : (
          <div className="space-y-6 animate-rise">
            <div>
              <p className="eyebrow">{doc.issued_by} · {doc.reference}</p>
              <h1 className="display mt-1 text-[32px] leading-tight text-ink">{doc.title}</h1>
              <p className="mt-1 text-sm text-ink-3">For {doc.signer_name} · link valid until {fmtDate(doc.expires_at)}</p>
            </div>

            <Steps current={step} />

            {doc.review_banner && <Callout tone="warn">{doc.review_banner} Read it carefully and take advice if you are unsure.</Callout>}

            {step === "review" && (
              <section className="rounded-[16px] border border-line bg-surface shadow-sm">
                <div className="flex items-center justify-between gap-3 border-b border-line px-5 py-3">
                  <span className="flex items-center gap-2 text-sm font-medium text-ink"><FileText className="h-4 w-4 text-ink-3" /> The document</span>
                  <Button size="sm" icon={<Download className="h-3.5 w-3.5" />} onClick={() => void downloadPdf()}>Download PDF</Button>
                </div>
                <ol className="max-h-[52vh] space-y-4 overflow-y-auto px-5 py-4">
                  {doc.clauses.map((c, i) => (
                    <li key={c.id} className="text-[14px] leading-relaxed">
                      <div className="font-medium text-ink">{i + 1}. {c.title}</div>
                      <p className="mt-0.5 whitespace-pre-line text-ink-2">{c.text}</p>
                    </li>
                  ))}
                </ol>
                <div className="flex flex-wrap items-center justify-between gap-3 border-t border-line px-5 py-3">
                  <span className="code text-xs text-ink-3" title={doc.document_sha256}>Fingerprint {shortHash(doc.document_sha256, 8)}</span>
                  <Button variant="primary" onClick={() => setStep(grant ? "sign" : "email")}>Continue to sign</Button>
                </div>
              </section>
            )}

            {step === "email" && (
              <Panel title="Confirm your email" icon={<Mail className="h-5 w-5" />} description="Type the email address this document was sent to. We will email you a 6-digit code.">
                <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); sendCode.mutate(); }}>
                  <Field label="Your email" error={error}>{(p) => <Input {...p} type="email" value={email} onChange={(e) => setEmail(e.target.value)} autoComplete="email" autoFocus className="h-11" />}</Field>
                  <div className="flex justify-between gap-2">
                    <Button variant="ghost" onClick={() => setStep("review")}>Back to the document</Button>
                    <Button type="submit" variant="primary" loading={sendCode.isPending} disabled={!/\S+@\S+\.\S+/.test(email)}>Email me a code</Button>
                  </div>
                </form>
              </Panel>
            )}

            {step === "code" && (
              <Panel title="Enter the code" icon={<ShieldCheck className="h-5 w-5" />} description={`We sent a 6-digit code to ${email}. It expires in 10 minutes.`}>
                <div className="space-y-4">
                  <OtpInput value={code} onChange={(v) => { setCode(v); setError(null); }} onComplete={(v) => verify.mutate(v)} invalid={Boolean(error)} disabled={verify.isPending} />
                  {error && <Problem className="text-center text-[13px] text-neg">{error}</Problem>}
                  <div className="flex justify-between gap-2">
                    <Button variant="ghost" loading={sendCode.isPending} onClick={() => sendCode.mutate()}>Send a new code</Button>
                    <Button variant="primary" loading={verify.isPending} disabled={code.length !== 6} onClick={() => verify.mutate(code)}>Confirm</Button>
                  </div>
                </div>
              </Panel>
            )}

            {step === "sign" && (
              <Panel title="Sign" icon={<CheckCircle2 className="h-5 w-5" />} description="Your typed name and this confirmation form your electronic signature.">
                <div className="space-y-4">
                  <label className="flex items-start gap-3 rounded-[12px] border border-line bg-surface-2/60 p-4 text-[13.5px] leading-relaxed text-ink-2">
                    <Checkbox checked={consent} onChange={(e) => setConsent(e.target.checked)} className="mt-0.5" />
                    <span>{doc.consent_text}</span>
                  </label>
                  <Field label="Type your full name" hint={`Exactly as it appears on the document: ${doc.signer_name}`} error={error}>
                    {(p) => <Input {...p} value={typedName} onChange={(e) => setTypedName(e.target.value)} autoComplete="name" className="display h-12 text-xl" />}
                  </Field>
                  <div className="flex flex-wrap justify-between gap-2">
                    <Button variant="ghost" onClick={() => { setError(null); setStep("decline"); }}>Decline instead</Button>
                    <Button variant="primary" size="lg" loading={complete.isPending} disabled={!consent || typedName.trim().length < 2} onClick={() => complete.mutate()}>Sign document</Button>
                  </div>
                </div>
              </Panel>
            )}

            {step === "decline" && (
              <Panel title="Decline this document" icon={<XCircle className="h-5 w-5" />} description={`${doc.issued_by} will be told that you declined.`}>
                <div className="space-y-4">
                  <Field label="Reason" optional error={error}>{(p) => <Textarea {...p} value={reason} onChange={(e) => setReason(e.target.value)} maxLength={1000} rows={3} />}</Field>
                  <div className="flex justify-between gap-2">
                    <Button variant="ghost" onClick={() => setStep("sign")}>Back</Button>
                    <Button variant="danger" loading={decline.isPending} onClick={() => decline.mutate()}>Decline</Button>
                  </div>
                </div>
              </Panel>
            )}
          </div>
        )}
        <p className="mt-10 text-center text-xs text-ink-3">KoshAI never asks for your Aadhaar number, bank details or passwords on this page.</p>
      </main>
    </div>
  );
}

function Steps({ current }: { current: Step }) {
  const steps: { key: Step[]; label: string }[] = [
    { key: ["review"], label: "Read" }, { key: ["email", "code"], label: "Confirm email" }, { key: ["sign", "decline"], label: "Sign" },
  ];
  const index = steps.findIndex((s) => s.key.includes(current));
  return (
    <ol className="flex items-center gap-2 text-xs" aria-label="Signing progress">
      {steps.map((s, i) => (
        <li key={s.label} className="flex items-center gap-2" aria-current={i === index ? "step" : undefined}>
          <span className={cn("num flex h-5 w-5 items-center justify-center rounded-full text-[11px] font-medium",
            i < index ? "bg-pos text-white" : i === index ? "bg-ink text-ink-inverse" : "border border-line-strong text-ink-3")}>{i + 1}</span>
          <span className={i <= index ? "font-medium text-ink" : "text-ink-3"}>{s.label}</span>
          {i < steps.length - 1 && <span className="mx-1 h-px w-6 bg-line-strong" />}
        </li>
      ))}
    </ol>
  );
}

function Panel({ title, description, icon, children }: { title: string; description: string; icon: React.ReactNode; children: React.ReactNode }) {
  return (
    <section className="rounded-[16px] border border-line bg-surface p-6 shadow-sm">
      <div className="mb-5 flex items-start gap-3">
        <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-accent-soft text-accent">{icon}</span>
        <div><h2 className="text-[17px] font-semibold text-ink">{title}</h2><p className="text-[13.5px] text-ink-3">{description}</p></div>
      </div>
      {children}
    </section>
  );
}

function Card({ tone, icon, title, children }: { tone: "pos" | "neg" | "neutral"; icon: React.ReactNode; title: string; children: React.ReactNode }) {
  return (
    <section className="mx-auto max-w-md rounded-[18px] border border-line bg-surface p-8 text-center shadow-md animate-rise">
      <span className={cn("mx-auto flex h-12 w-12 items-center justify-center rounded-full", tone === "pos" ? "bg-pos-soft text-pos" : tone === "neg" ? "bg-neg-soft text-neg" : "bg-surface-2 text-ink-3")}>{icon}</span>
      <h1 className="display mt-4 text-[28px] leading-tight text-ink">{title}</h1>
      <div className="mt-2 text-left text-[14px] leading-relaxed text-ink-2 [&>p:first-child]:text-center">{children}</div>
    </section>
  );
}
