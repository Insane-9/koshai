"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, type ReactNode } from "react";
import { arrived } from "./welcome";
import { api, ApiError, onUnauthenticated, setCsrfToken } from "@/lib/api";
import { keepLayouts } from "@/lib/dashboard/versions";

export interface SessionData {
  user: { id: string; email: string; full_name: string };
  workspace: { id: string; name: string; mode: string; status: string } | null;
  role: string | null;
  permissions: string[];
  csrf_token: string | null;
  step_up_fresh: boolean;
  step_up_window_minutes: number;
  email_verified: boolean;
  /** The authenticator app is set up. */
  second_lock_on: boolean;
  /** It is not, and two days have passed since we last asked. */
  remind_second_lock: boolean;
  ai_provider: "sarvam" | "offline" | string;
  /** Sarvam is switched off for everyone on this server. */
  ai_off: boolean;
  /** Runs this server, so may switch Sarvam off, give credits and read problem reports. */
  is_operator: boolean;
  /** A visitor in a sample business, without an account. */
  is_demo: boolean;
}

interface SessionContextValue {
  session: SessionData | null;
  loading: boolean;
  can: (permission: string) => boolean;
  refresh: () => Promise<SessionData | null>;
  signOut: (everywhere?: boolean) => Promise<void>;
}

const SessionContext = createContext<SessionContextValue | null>(null);
export const SESSION_KEY = ["session"] as const;

export async function fetchSession(): Promise<SessionData | null> {
  try {
    const data = await api.get<SessionData>("/auth/session", undefined, { quiet401: true });
    setCsrfToken(data.csrf_token);
    return data;
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) {
      setCsrfToken(null);
      return null;
    }
    throw error;
  }
}

export function hasPermission(permissions: string[] | undefined, needed: string): boolean {
  if (!permissions) return false;
  if (permissions.includes("*") || permissions.includes(needed)) return true;
  return permissions.includes(`${needed.split(".")[0]}.*`);
}

export function SessionProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const query = useQuery({ queryKey: SESSION_KEY, queryFn: fetchSession, staleTime: 60_000, retry: 1 });

  const leaving = useRef(false); // signing out: what is still loading gets a 401 now, and must not send them somewhere else

  useEffect(() => {
    onUnauthenticated(() => {
      if (leaving.current) return;
      const demo = queryClient.getQueryData<SessionData | null>(SESSION_KEY)?.is_demo;
      setCsrfToken(null);
      if (!demo) queryClient.setQueryData(SESSION_KEY, null); // a demo goes to its own page below, not to sign-in
      const here = window.location.pathname + window.location.search;
      const isPublic = /^\/(login|signup|try|forgot-password|reset-password|sign(?:[/?]|$)|invite\/|offline)/.test(here);
      // A full page load on purpose: it discards every in-memory trace of the ended session.
      if (!isPublic) window.location.assign(demo ? "/try?over=1" : `/login?next=${encodeURIComponent(here)}`);
    });
    return () => onUnauthenticated(null);
  }, [queryClient]);

  const refresh = useCallback(async () => {
    const before = queryClient.getQueryData<SessionData | null>(SESSION_KEY);
    const data = await fetchSession();
    if (data && !before) arrived();
    queryClient.setQueryData(SESSION_KEY, data);
    return data;
  }, [queryClient]);

  const signOut = useCallback(
    async (everywhere = false) => {
      const demo = queryClient.getQueryData<SessionData | null>(SESSION_KEY)?.is_demo;
      leaving.current = true;
      try {
        await keepLayouts(() => api.post(everywhere ? "/auth/logout-all" : "/auth/logout", undefined, { quiet401: true }));
      } catch (err) {
        // Still signed in, so the front page would only bring them back into the demo: say so instead.
        if (demo && !(err instanceof ApiError && err.status === 401)) { leaving.current = false; throw err; }
      }
      setCsrfToken(null);
      if (!demo) queryClient.setQueryData(SESSION_KEY, null);
      queryClient.removeQueries({ predicate: (q) => q.queryKey[0] !== "session" });
      // A hard replace drops every in-memory trace of the previous user and prevents Back returning to an authenticated page.
      window.location.replace(demo ? "/" : "/login");
    },
    [queryClient],
  );

  const value = useMemo<SessionContextValue>(
    () => ({
      session: query.data ?? null,
      loading: query.isPending,
      can: (permission: string) => hasPermission(query.data?.permissions, permission),
      refresh,
      signOut,
    }),
    [query.data, query.isPending, refresh, signOut],
  );
  return <SessionContext.Provider value={value}>{children}</SessionContext.Provider>;
}

/** For shared pieces that also appear on pages without a session, such as the public signing page. */
export function useOptionalSession(): SessionData | null {
  return useContext(SessionContext)?.session ?? null;
}

export function useSession(): SessionContextValue {
  const ctx = useContext(SessionContext);
  if (!ctx) throw new Error("useSession must be used inside <SessionProvider>");
  return ctx;
}
