import { WifiOff } from "lucide-react";
import { Wordmark } from "@/components/brand";
import { ThemeMenu } from "@/components/theme-menu";

export const metadata = { title: "Offline" };

/** Shown by the service worker when the app is opened without a connection. */
export default function OfflinePage() {
  return (
    <main id="main" className="ledger-rule flex min-h-dvh flex-col items-center justify-center bg-bg px-6 text-center">
      <ThemeMenu className="fixed right-4 top-4" />
      <Wordmark className="mb-10" />
      <div className="mb-5 flex h-14 w-14 items-center justify-center rounded-full border border-line bg-surface text-ink-3 shadow-sm">
        <WifiOff className="h-6 w-6" aria-hidden="true" />
      </div>
      <h1 className="display text-[38px] leading-tight text-ink">You&apos;re offline</h1>
      <p className="mt-3 max-w-sm text-[15px] leading-relaxed text-ink-3">
        Your books are safe on the server. Anything you typed into Capture while offline is stored on this device and will sync when the connection returns.
      </p>
      <a href="/home" className="mt-7 inline-flex h-11 items-center rounded-[10px] bg-ink px-5 text-[15px] font-medium text-ink-inverse">Try again</a>
    </main>
  );
}
