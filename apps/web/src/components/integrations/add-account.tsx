"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import { ArrowLeft, Check, ChevronRight, Copy, ExternalLink } from "lucide-react";
import { useState, type FormEvent, type ReactNode } from "react";
import { toast } from "sonner";
import { CardForm } from "@/components/commerce/cards";
import { AccountSelect, FormError, formErrors } from "@/components/commerce/shared";
import { Button } from "@/components/ui/button";
import { Badge, Callout } from "@/components/ui/card";
import { Field, Input, Select } from "@/components/ui/input";
import { Dialog } from "@/components/ui/overlay";
import { DataState } from "@/components/ui/table";
import { api, errorMessage } from "@/lib/api";
import { useSession } from "@/lib/session";
import { AccountIcon, GoogleLogo, MicrosoftLogo } from "./logos";
import { keys, useIntegrationsSync, type Catalogue, type CatalogueEntry, type ChannelType, type Connector, type Group, type Mailbox } from "./types";

const GROUPS: { key: Group; label: string; permission: string }[] = [
  { key: "mail", label: "Email", permission: "mail.manage" },
  { key: "payments", label: "Payment channels", permission: "connectors.manage" },
  { key: "bank", label: "Bank accounts", permission: "connectors.manage" },
  { key: "cards", label: "Cards", permission: "commerce.cards.manage" },
  { key: "other", label: "Other systems", permission: "connectors.manage" },
];
const FORM = "add-account-form";

/** Leave for the provider's own sign-in page. It sends the browser back to /connect/callback. */
export function useSignIn() {
  return useMutation({
    mutationFn: (body: { provider: "google" | "microsoft" | "razorpay"; label?: string; mailbox_id?: string; connector_id?: string }) =>
      api.post<{ url: string }>("/connectors/sign-in/start", body),
    onSuccess: ({ url }) => window.location.assign(url),
    onError: (e) => toast.error(errorMessage(e)),
  });
}

export function CopyLine({ label, value, secret }: { label: string; value: string; secret?: boolean }) {
  const [done, setDone] = useState(false);
  return (
    <div>
      <div className="mb-1 text-[13px] font-medium text-ink-2">{label}</div>
      <div className="flex items-center gap-2 rounded-[8px] border border-line bg-surface-2 py-1 pl-3 pr-1">
        <code className="min-w-0 flex-1 truncate text-[12.5px] text-ink" title={value}>{value}</code>
        <Button size="sm" variant="ghost" aria-label={`Copy ${label}`} icon={done ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
          onClick={() => void navigator.clipboard.writeText(value).then(() => { setDone(true); setTimeout(() => setDone(false), 1500); })}>{done ? "Copied" : "Copy"}</Button>
      </div>
      {secret && <p className="mt-1 text-xs text-ink-3">Shown only now. Keep it somewhere safe.</p>}
    </div>
  );
}

interface Made { title: string; body: ReactNode }

export function AddAccount({ onClose }: { onClose: () => void }) {
  const { can } = useSession();
  const catalogue = useQuery({ queryKey: keys.catalogue, queryFn: () => api.get<Catalogue>("/connectors/catalogue"), staleTime: 60_000 });
  const [picked, setPicked] = useState<CatalogueEntry | null>(null);
  const [made, setMade] = useState<Made | null>(null);

  if (picked?.how === "card") return <CardForm onClose={onClose} />;
  if (made) {
    return (
      <Dialog open onOpenChange={(o) => { if (!o) onClose(); }} dismissible={false} title={made.title} footer={<Button variant="primary" onClick={onClose}>Done</Button>}>
        <div className="space-y-4">{made.body}</div>
      </Dialog>
    );
  }
  if (picked && catalogue.data) {
    return (
      <Dialog open onOpenChange={(o) => { if (!o) onClose(); }} title={picked.name} description={picked.blurb}>
        <button type="button" onClick={() => setPicked(null)} className="mb-4 inline-flex items-center gap-1 text-[13px] text-ink-3 hover:text-ink"><ArrowLeft className="h-3.5 w-3.5" />All accounts</button>
        <Form entry={picked} catalogue={catalogue.data} onClose={onClose} onMade={setMade} />
      </Dialog>
    );
  }
  return (
    <Dialog open onOpenChange={(o) => { if (!o) onClose(); }} size="lg" title="Add an account" description="Add as many as you like, from any company. Everything is read-only.">
      <DataState loading={catalogue.isPending} error={catalogue.error} onRetry={() => void catalogue.refetch()} empty={false} emptyState={null}>
        <div className="space-y-6">
          {GROUPS.filter((g) => can(g.permission)).map((g) => (
            <section key={g.key} aria-label={g.label}>
              <h3 className="eyebrow mb-2">{g.label}</h3>
              <ul className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                {(catalogue.data?.items ?? []).filter((i) => i.group === g.key).map((i) => (
                  <li key={i.key}>
                    {i.state === "coming_soon" ? (
                      <div className="flex h-full items-start gap-3 rounded-[12px] border border-dashed border-line p-3">
                        <AccountIcon how={i.how} />
                        <div className="min-w-0"><div className="flex flex-wrap items-center gap-2 text-sm font-medium text-ink-2">{i.name}<Badge>Coming soon</Badge></div><p className="mt-0.5 text-[12.5px] leading-snug text-ink-3">{i.blurb}</p></div>
                      </div>
                    ) : (
                      <button type="button" onClick={() => setPicked(i)} className="group flex h-full w-full items-start gap-3 rounded-[12px] border border-line p-3 text-left transition-colors hover:border-line-strong hover:bg-surface-2">
                        <AccountIcon how={i.how} bank={i.group === "bank"} />
                        <span className="min-w-0 flex-1"><span className="block text-sm font-medium text-ink">{i.name}</span><span className="mt-0.5 block text-[12.5px] leading-snug text-ink-3">{i.blurb}</span></span>
                        <ChevronRight className="mt-0.5 h-4 w-4 shrink-0 text-ink-3 transition-transform group-hover:translate-x-0.5" aria-hidden="true" />
                      </button>
                    )}
                  </li>
                ))}
              </ul>
            </section>
          ))}
        </div>
      </DataState>
    </Dialog>
  );
}

interface FormProps { entry: CatalogueEntry; catalogue: Catalogue; onClose: () => void; onMade: (made: Made) => void }

function Form(props: FormProps) {
  if (props.entry.state === "needs_setup") return <Setup {...props} />;
  switch (props.entry.how) {
    case "google": case "microsoft": return <MailSignIn {...props} />;
    case "imap": return <ImapForm {...props} />;
    case "forward": return <ForwardForm {...props} />;
    case "razorpay_login": return <RazorpaySignIn {...props} />;
    case "razorpay_key": return <RazorpayKey {...props} />;
    case "channel": return <ChannelForm {...props} />;
    default: return <ConnectorForm {...props} />;
  }
}

/* ------------------------------ sign-in accounts ----------------------------- */

const SETUP = {
  google: {
    who: "Google", console: "https://console.cloud.google.com/auth/clients", env: "KOSHAI_GOOGLE_CLIENT_ID and KOSHAI_GOOGLE_CLIENT_SECRET",
    steps: ["Create a project, turn on the Gmail API, and make an OAuth client of type “Web application”.", "While it is in testing, add each mailbox as a test user."],
    meanwhile: "To connect Gmail today without this, choose “Any other mailbox” and use a Google app password.",
  },
  microsoft: {
    who: "Microsoft", console: "https://entra.microsoft.com", env: "KOSHAI_MICROSOFT_CLIENT_ID and KOSHAI_MICROSOFT_CLIENT_SECRET",
    steps: ["Register an app for “accounts in any organisation and personal accounts”, and create a client secret.", "Add the delegated Microsoft Graph permissions Mail.Read, User.Read and offline_access."],
    meanwhile: "Until then, set a forwarding rule in Outlook to a mailbox that is already connected.",
  },
  razorpay_login: {
    who: "Razorpay", console: "https://razorpay.com/partners/", env: "KOSHAI_RAZORPAY_CLIENT_ID and KOSHAI_RAZORPAY_CLIENT_SECRET",
    steps: ["Apply to be a Razorpay Technology Partner. The review takes about 2 to 3 weeks.", "Then create an application in the partner dashboard."],
    meanwhile: "To connect Razorpay today, choose “Razorpay with an API key”.",
  },
} as const;

function Setup({ entry, catalogue }: FormProps) {
  const s = SETUP[entry.how as keyof typeof SETUP];
  return (
    <div className="space-y-4 text-sm text-ink-2">
      <Callout tone="warn" title="One-time setup needed">Whoever runs this server registers KoshAI with {s.who} once. After that, everyone just signs in.</Callout>
      <ol className="list-decimal space-y-2 pl-5">
        <li>Open <a href={s.console} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 font-medium text-accent hover:underline">{new URL(s.console).host}<ExternalLink className="h-3 w-3" /></a>.</li>
        {s.steps.map((step) => <li key={step}>{step}</li>)}
        <li>Put its ID and secret in the server&apos;s <code className="text-[12.5px]">.env</code> file as {s.env}, then restart.</li>
      </ol>
      <CopyLine label="Redirect address to register" value={catalogue.redirect_uri} />
      <p className="text-[13px] text-ink-3">{s.meanwhile}</p>
    </div>
  );
}

function MailSignIn({ entry, catalogue }: FormProps) {
  const [label, setLabel] = useState("");
  const go = useSignIn();
  const google = entry.how === "google";
  const provider = google ? "google" : "microsoft";
  return (
    <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); go.mutate({ provider, ...(label.trim() ? { label: label.trim() } : {}) }); }}>
      <Field label="Whose mailbox is this?" optional hint="A name for you, such as “Our company” or “Client: Northwind”.">
        {(p) => <Input {...p} value={label} maxLength={80} onChange={(e) => setLabel(e.target.value)} placeholder="Our company" autoFocus />}
      </Field>
      <Button type="submit" size="lg" className="w-full" loading={go.isPending || go.isSuccess} icon={google ? <GoogleLogo /> : <MicrosoftLogo />}>Sign in with {google ? "Google" : "Microsoft"}</Button>
      <ul className="space-y-1.5 text-[13px] text-ink-3">
        <li>You sign in on {google ? "Google" : "Microsoft"}&apos;s own page. KoshAI never sees your password.</li>
        <li>Bills and receipts from the last 30 days are read first. Personal mail is dropped without being stored.</li>
        <li>For a client&apos;s mailbox, check that your agreement with them allows it.</li>
      </ul>
      {!google && catalogue.microsoft_admin_url && (
        <details className="rounded-[10px] border border-line p-3 text-[13px] text-ink-2">
          <summary className="cursor-pointer font-medium text-ink">Does Microsoft say “Need admin approval”?</summary>
          <p className="my-2 text-ink-3">Many companies require it. Send this link to the person who runs that company&apos;s Microsoft 365. They approve once, then you sign in again.</p>
          <CopyLine label="Approval link" value={catalogue.microsoft_admin_url} />
        </details>
      )}
    </form>
  );
}

function RazorpaySignIn({ }: FormProps) {
  const [name, setName] = useState("Razorpay");
  const go = useSignIn();
  return (
    <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); go.mutate({ provider: "razorpay", label: name.trim() || "Razorpay" }); }}>
      <Field label="Name" hint="Useful if you have more than one Razorpay account.">{(p) => <Input {...p} value={name} maxLength={80} onChange={(e) => setName(e.target.value)} autoFocus />}</Field>
      <Button type="submit" variant="primary" size="lg" className="w-full" loading={go.isPending || go.isSuccess}>Sign in with Razorpay</Button>
      <p className="text-[13px] text-ink-3">Read-only access. The last 90 days are imported first.</p>
    </form>
  );
}

/* --------------------------------- typed forms ------------------------------- */

function Submit({ busy, disabled, children, onClose }: { busy: boolean; disabled?: boolean; children: ReactNode; onClose: () => void }) {
  return <div className="flex justify-end gap-2 pt-1"><Button variant="ghost" onClick={onClose} disabled={busy}>Cancel</Button><Button variant="primary" type="submit" form={FORM} loading={busy} disabled={disabled}>{children}</Button></div>;
}

function RazorpayKey({ onClose, onMade }: FormProps) {
  const sync = useIntegrationsSync();
  const [v, setV] = useState({ name: "Razorpay", id: "", secret: "" });
  const go = useMutation({
    mutationFn: () => api.post<Connector>("/connectors/razorpay/key", { display_name: v.name.trim() || "Razorpay", key_id: v.id.trim(), key_secret: v.secret.trim() }),
    onSuccess: (c) => {
      sync(true);
      toast.success(`${c.display_name} connected`, { description: "Importing the last 90 days." });
      if (!c.webhook_secret) return onClose();
      onMade({ title: `${c.display_name} is connected`, body: (<>
        <p className="text-sm text-ink-2">New payments are fetched every 30 minutes. For instant updates, add a webhook in Razorpay with these two values. This is optional.</p>
        <CopyLine label="Webhook address" value={`${window.location.origin}${c.webhook_path}`} /><CopyLine label="Webhook secret" value={c.webhook_secret} secret />
      </>) });
    },
  });
  const errors = formErrors(go.error, ["key_id", "key_secret", "display_name"]);
  return (
    <form id={FORM} className="space-y-4" onSubmit={(e) => { e.preventDefault(); go.mutate(); }}>
      <p className="text-[13px] text-ink-3">In Razorpay, open Account &amp; Settings, then API Keys, then Generate Key. KoshAI only reads with it, and stores it encrypted.</p>
      <Field label="Name" error={errors.fields.display_name}>{(p) => <Input {...p} value={v.name} maxLength={80} onChange={(e) => setV({ ...v, name: e.target.value })} />}</Field>
      <Field label="Key ID" error={errors.fields.key_id}>{(p) => <Input {...p} value={v.id} autoComplete="off" className="font-mono" placeholder="rzp_live_…" onChange={(e) => setV({ ...v, id: e.target.value })} autoFocus />}</Field>
      <Field label="Key secret" error={errors.fields.key_secret}>{(p) => <Input {...p} type="password" autoComplete="off" value={v.secret} onChange={(e) => setV({ ...v, secret: e.target.value })} />}</Field>
      <FormError message={errors.general} />
      <Submit busy={go.isPending} disabled={!v.id.trim() || v.secret.trim().length < 8} onClose={onClose}>Connect</Submit>
    </form>
  );
}

const TYPES: [ChannelType, string][] = [["gateway", "Payment gateway"], ["upi", "UPI app"], ["wallet", "Wallet"], ["bank", "Bank account"]];

function ChannelForm({ entry, onClose, onMade }: FormProps) {
  const sync = useIntegrationsSync();
  const open = entry.key === "any_channel" || entry.key === "any_bank";
  const [name, setName] = useState(open ? "" : entry.name);
  const [type, setType] = useState<ChannelType>(entry.type ?? "gateway");
  const [account, setAccount] = useState("");
  const go = useMutation({
    mutationFn: () => api.post<Connector>("/connectors/channels", { name: name.trim(), type, account: account || null }),
    onSuccess: (c) => {
      sync();
      onMade({ title: `${c.display_name} is added`, body: (<>
        <p className="text-sm text-ink-2">Next, choose <span className="font-medium text-ink">Upload statement</span> on its card. You can upload a new file whenever you like; nothing is counted twice.</p>
        <details className="rounded-[10px] border border-line p-3 text-[13px] text-ink-2"><summary className="cursor-pointer font-medium text-ink">Or have your software send each transaction</summary>
          <div className="mt-3 space-y-3"><CopyLine label="Webhook address" value={`${window.location.origin}${c.webhook_path}`} />{c.webhook_secret && <CopyLine label="Signing secret" value={c.webhook_secret} secret />}<p className="text-ink-3">The format is in docs/CONNECT.md.</p></div>
        </details>
      </>) });
    },
  });
  const errors = formErrors(go.error, ["name", "account"]);
  return (
    <form id={FORM} className="space-y-4" onSubmit={(e) => { e.preventDefault(); go.mutate(); }}>
      <Field label="Name" error={errors.fields.name}>{(p) => <Input {...p} value={name} maxLength={120} onChange={(e) => setName(e.target.value)} placeholder={type === "bank" ? "ICICI Current ••4321" : "Instamojo"} autoFocus />}</Field>
      {entry.key === "any_channel" && <Field label="What is it?">{(p) => <Select {...p} value={type} onChange={(e) => setType(e.target.value as ChannelType)}>{TYPES.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</Select>}</Field>}
      <Field label="Account in your books" optional error={errors.fields.account} hint={type === "bank" ? "Empty means your primary bank account. For a second bank, add its account in the ledger first." : "Empty means Payment Gateway Clearing, until the money reaches your bank."}>
        {(p) => <AccountSelect {...p} value={account} onChange={setAccount} filter={(a) => a.type === "asset"} placeholder={type === "bank" ? "Primary bank account" : "Payment Gateway Clearing"} />}
      </Field>
      <FormError message={errors.general} />
      <Submit busy={go.isPending} disabled={!name.trim()} onClose={onClose}>Add</Submit>
    </form>
  );
}

function ImapForm({ onClose }: FormProps) {
  const sync = useIntegrationsSync();
  const [v, setV] = useState({ email: "", label: "", host: "", password: "" });
  const [host, setHost] = useState(false); // typed by hand
  const setEmail = (email: string) => {
    const guess = /@gmail\.com$/i.test(email) ? "imap.gmail.com" : /@zoho(mail)?\.(com|in)$/i.test(email) ? "imap.zoho.in" : "";
    setV((p) => ({ ...p, email, host: host ? p.host : guess }));
  };
  const go = useMutation({
    mutationFn: () => api.post<Mailbox>("/mail/mailboxes", { provider: "imap", email: v.email.trim(), label: v.label.trim() || null, imap: { host: v.host.trim(), username: v.email.trim(), password: v.password } }),
    onSuccess: (m) => { sync(true); toast.success(`${m.email} connected`, { description: "New mail is read every five minutes." }); onClose(); },
  });
  const errors = formErrors(go.error, ["email", "imap.host", "imap.password", "label"]);
  return (
    <form id={FORM} className="space-y-4" onSubmit={(e: FormEvent) => { e.preventDefault(); go.mutate(); }}>
      <Field label="Email address" error={errors.fields.email}>{(p) => <Input {...p} type="email" value={v.email} onChange={(e) => setEmail(e.target.value)} placeholder="accounts@company.in" autoFocus />}</Field>
      <Field label="Whose mailbox is this?" optional error={errors.fields.label}>{(p) => <Input {...p} value={v.label} maxLength={80} onChange={(e) => setV({ ...v, label: e.target.value })} placeholder="Our company" />}</Field>
      <Field label="Mail server (IMAP)" error={errors.fields["imap.host"]} hint="Your mail provider's help page lists it.">{(p) => <Input {...p} value={v.host} onChange={(e) => { setHost(true); setV({ ...v, host: e.target.value }); }} placeholder="imap.company.in" />}</Field>
      <Field label="App password" error={errors.fields["imap.password"]} hint="Make a separate app password for KoshAI. For Gmail: myaccount.google.com/apppasswords (needs 2-step verification).">{(p) => <Input {...p} type="password" autoComplete="off" value={v.password} onChange={(e) => setV({ ...v, password: e.target.value })} />}</Field>
      <FormError message={errors.general} />
      <Submit busy={go.isPending} disabled={!v.email.includes("@") || !v.host.trim() || !v.password} onClose={onClose}>Connect</Submit>
    </form>
  );
}

function ForwardForm({ onClose, onMade }: FormProps) {
  const sync = useIntegrationsSync();
  const [email, setEmail] = useState("");
  const go = useMutation({
    mutationFn: () => api.post<Mailbox & { inbound_secret: string; inbound_path: string }>("/mail/mailboxes", { provider: "manual_relay", email: email.trim() }),
    onSuccess: (m) => {
      sync();
      onMade({ title: `${m.email} is ready to receive`, body: <><CopyLine label="Address to post to" value={`${window.location.origin}${m.inbound_path}`} /><CopyLine label="Mailbox ID" value={m.id} /><CopyLine label="Signing secret" value={m.inbound_secret} secret /></> });
    },
  });
  const errors = formErrors(go.error, ["email"]);
  return (
    <form id={FORM} className="space-y-4" onSubmit={(e) => { e.preventDefault(); go.mutate(); }}>
      <Field label="Mailbox email" error={errors.fields.email}>{(p) => <Input {...p} type="email" value={email} onChange={(e) => setEmail(e.target.value)} placeholder="bills@company.in" autoFocus />}</Field>
      <FormError message={errors.general} />
      <Submit busy={go.isPending} disabled={!email.includes("@")} onClose={onClose}>Add</Submit>
    </form>
  );
}

const PROVIDER = { stripe: "stripe", notion: "notion", webhook: "custom_webhook" } as const;

/** Stripe, Notion and plain webhooks: a name, and the one secret each needs. */
function ConnectorForm({ entry, onClose, onMade }: FormProps) {
  const sync = useIntegrationsSync();
  const how = entry.how as keyof typeof PROVIDER;
  const [name, setName] = useState(how === "webhook" ? "" : entry.name);
  const [secret, setSecret] = useState("");
  const needsSecret = how !== "webhook";
  const go = useMutation({
    mutationFn: () => api.post<Connector>("/connectors", { provider: PROVIDER[how], display_name: name.trim(), ...(how === "stripe" ? { webhook_secret: secret.trim() } : how === "notion" ? { token: secret.trim() } : {}) }),
    onSuccess: (c) => {
      sync(true);
      toast.success(`${c.display_name} added`);
      if (!c.webhook_path) return onClose();
      onMade({ title: `${c.display_name} is ready`, body: <><CopyLine label="Webhook address" value={`${window.location.origin}${c.webhook_path}`} />{c.webhook_secret && <CopyLine label="Signing secret" value={c.webhook_secret} secret />}</> });
    },
  });
  const errors = formErrors(go.error, ["display_name", "webhook_secret", "token"]);
  return (
    <form id={FORM} className="space-y-4" onSubmit={(e) => { e.preventDefault(); go.mutate(); }}>
      <Field label="Name" error={errors.fields.display_name}>{(p) => <Input {...p} value={name} maxLength={120} onChange={(e) => setName(e.target.value)} placeholder="Our order system" autoFocus />}</Field>
      {needsSecret && (
        <Field label={how === "stripe" ? "Stripe signing secret" : "Notion integration token"} error={errors.fields.webhook_secret ?? errors.fields.token}
          hint={how === "stripe" ? "In Stripe: Developers, Webhooks, your endpoint, Signing secret." : "From notion.so/my-integrations. Share the pages with it."}>
          {(p) => <Input {...p} type="password" autoComplete="off" value={secret} onChange={(e) => setSecret(e.target.value)} placeholder={how === "stripe" ? "whsec_…" : "ntn_…"} />}
        </Field>
      )}
      <FormError message={errors.general} />
      <Submit busy={go.isPending} disabled={!name.trim() || (needsSecret && secret.trim().length < 16)} onClose={onClose}>Add</Submit>
    </form>
  );
}
