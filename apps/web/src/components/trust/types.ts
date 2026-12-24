import { ApiError } from "@/lib/api";
import type { LoginEvent } from "@/components/settings/sign-in-activity";

export interface OrgSession {
  id: string;
  user_id: string;
  email: string;
  full_name: string;
  created_at: string;
  last_seen_at: string;
  absolute_expires_at: string;
  ip: string | null;
  user_agent: string | null;
}

export interface OrgSessionsResponse {
  items: OrgSession[];
  login_history: LoginEvent[];
}

export interface ApiKey {
  id: string;
  name: string;
  prefix: string;
  scopes: string[];
  created_at: string;
  expires_at: string | null;
  revoked_at: string | null;
  last_used_at: string | null;
  last_used_ip: string | null;
  created_by_name: string;
}

/** The creation response — the only time the full key leaves the server. */
export interface CreatedApiKey {
  id: string;
  name: string;
  prefix: string;
  scopes: string[];
  expires_at: string | null;
  created_at: string;
  key: string;
}

export const trustKeys = {
  orgSessions: ["trust", "org-sessions"] as const,
  apiKeys: ["trust", "api-keys"] as const,
};

const DAY = 86_400_000;
export const EXPIRING_SOON_DAYS = 14;
export const RECENT_DAYS = 7;

export type KeyState = "active" | "expiring" | "expired" | "revoked";

export function keyState(key: ApiKey, now: number): KeyState {
  if (key.revoked_at) return "revoked";
  if (!key.expires_at) return "active";
  const expires = new Date(key.expires_at).getTime();
  if (expires <= now) return "expired";
  return expires - now <= EXPIRING_SOON_DAYS * DAY ? "expiring" : "active";
}

/** A key that can still authenticate. */
export const isLive = (key: ApiKey, now: number) => ["active", "expiring"].includes(keyState(key, now));

export const withinDays = (iso: string, days: number, now: number) => now - new Date(iso).getTime() <= days * DAY;

/** How the key appears everywhere after creation: its public prefix, never the secret. */
export const maskedKey = (prefix: string) => `ksk_${prefix}_…`;

/** The endpoint is not served by this API build (module not deployed): show "not available", not an error. */
export const isUnavailable = (error: unknown) => error instanceof ApiError && error.status === 404;
