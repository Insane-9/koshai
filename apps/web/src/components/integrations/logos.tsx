import { Building2, Clock3, CreditCard, Landmark, Mail, Plug, Send, StickyNote, Wallet, Webhook } from "lucide-react";
import type { ReactNode } from "react";
import type { How } from "./types";

export function GoogleLogo({ className = "h-5 w-5" }: { className?: string }) {
  return (
    <svg viewBox="0 0 48 48" className={className} aria-hidden="true">
      <path fill="#EA4335" d="M24 9.5c3.54 0 6.71 1.22 9.21 3.6l6.85-6.85C35.9 2.38 30.47 0 24 0 14.62 0 6.51 5.38 2.56 13.22l7.98 6.19C12.43 13.72 17.74 9.5 24 9.5z" />
      <path fill="#4285F4" d="M46.98 24.55c0-1.57-.15-3.09-.38-4.55H24v9.02h12.94c-.58 2.96-2.26 5.48-4.78 7.18l7.73 6c4.51-4.18 7.09-10.36 7.09-17.65z" />
      <path fill="#FBBC05" d="M10.53 28.59c-.48-1.45-.76-2.99-.76-4.59s.27-3.14.76-4.59l-7.98-6.19C.92 16.46 0 20.12 0 24c0 3.88.92 7.54 2.56 10.78l7.97-6.19z" />
      <path fill="#34A853" d="M24 48c6.48 0 11.93-2.13 15.89-5.81l-7.73-6c-2.15 1.45-4.92 2.3-8.16 2.3-6.26 0-11.57-4.22-13.47-9.91l-7.98 6.19C6.51 42.62 14.62 48 24 48z" />
    </svg>
  );
}

export function MicrosoftLogo({ className = "h-5 w-5" }: { className?: string }) {
  return (
    <svg viewBox="0 0 21 21" className={className} aria-hidden="true">
      <path fill="#F25022" d="M0 0h10v10H0z" /><path fill="#7FBA00" d="M11 0h10v10H11z" />
      <path fill="#00A4EF" d="M0 11h10v10H0z" /><path fill="#FFB900" d="M11 11h10v10H11z" />
    </svg>
  );
}

const ICON: Record<How, ReactNode> = {
  google: <GoogleLogo />, microsoft: <MicrosoftLogo />, imap: <Mail className="h-5 w-5" />, forward: <Send className="h-5 w-5" />,
  razorpay_login: <Building2 className="h-5 w-5" />, razorpay_key: <Building2 className="h-5 w-5" />, stripe: <Building2 className="h-5 w-5" />,
  channel: <Wallet className="h-5 w-5" />, card: <CreditCard className="h-5 w-5" />, notion: <StickyNote className="h-5 w-5" />,
  webhook: <Webhook className="h-5 w-5" />, later: <Clock3 className="h-5 w-5" />,
};
const BY_PROVIDER: Record<string, How> = {
  gmail: "google", microsoft365: "microsoft", imap: "imap", manual_relay: "forward", razorpay: "razorpay_login", stripe: "stripe",
  channel: "channel", custom_webhook: "webhook", notion: "notion",
};

export function AccountIcon({ how, provider, bank }: { how?: How; provider?: string; bank?: boolean }) {
  const key = how ?? BY_PROVIDER[provider ?? ""];
  const icon = bank ? <Landmark className="h-5 w-5" /> : key ? ICON[key] : <Plug className="h-5 w-5" />;
  return <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-[10px] border border-line bg-surface-2 text-ink-2" aria-hidden="true">{icon}</span>;
}
