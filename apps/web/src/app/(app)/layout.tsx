"use client";

import { usePathname, useRouter } from "next/navigation";
import { useEffect, type ReactNode } from "react";
import { Mark } from "@/components/brand";
import { AppShell } from "@/components/shell/app-shell";
import { KoshProvider } from "@/components/kosh/kosh-provider";
import { useSession } from "@/lib/session";

/** Everything under (app) requires a signed-in member of a workspace. The API enforces this
 *  on every call; this guard only decides where to send the browser. */
export default function AppLayout({ children }: { children: ReactNode }) {
  const { session, loading } = useSession();
  const router = useRouter();
  const pathname = usePathname();

  useEffect(() => {
    if (loading) return;
    if (!session) router.replace(`/login?next=${encodeURIComponent(pathname)}`);
    else if (!session.workspace) router.replace("/onboarding");
  }, [loading, session, router, pathname]);

  if (loading || !session || !session.workspace) {
    return (
      <div className="flex h-dvh items-center justify-center bg-bg" role="status" aria-label="Loading your workspace">
        <div className="animate-pulse"><Mark size={40} /></div>
      </div>
    );
  }
  return (
    <KoshProvider>
      <AppShell>{children}</AppShell>
    </KoshProvider>
  );
}
