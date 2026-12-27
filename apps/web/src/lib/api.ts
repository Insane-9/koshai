/**
 * API client. Same-origin `/api/v1/*` (proxied to the backend), cookie session, CSRF header.
 *
 * - The CSRF token lives in memory only (never localStorage); it is re-fetched with the session.
 * - 401 → the session is gone: remember where the user was and go to /login.
 * - 403 `step_up_required` → ask for an authenticator code, then transparently retry the call.
 */

export interface ApiErrorBody {
  code: string;
  message: string;
  details?: unknown;
  request_id?: string | null;
}

export class ApiError extends Error {
  status: number;
  code: string;
  details: unknown;
  requestId: string | null;

  constructor(status: number, body: ApiErrorBody) {
    super(body.message);
    this.name = "ApiError";
    this.status = status;
    this.code = body.code;
    this.details = body.details;
    this.requestId = body.request_id ?? null;
  }

  /** Field-level messages from a 422, keyed by field path. */
  get fields(): Record<string, string> {
    const list = (this.details as { fields?: { field: string; message: string }[] } | null)?.fields;
    return Object.fromEntries((list ?? []).map((f) => [f.field, f.message]));
  }
}

/** The last few failures by the words people saw, so a report can carry the code and request number behind them. */
const failures = new Map<string, { code: string; requestId: string | null }>();
export function lastFailure(message: string) { return failures.get(message); }

const BASE = "/api/v1";
let csrfToken: string | null = null;
let stepUpHandler: ((message: string) => Promise<boolean>) | null = null;
let unauthenticatedHandler: (() => void) | null = null;

export function setCsrfToken(token: string | null): void {
  csrfToken = token;
}
export function getCsrfToken(): string | null {
  return csrfToken;
}
export function onStepUpRequired(handler: ((message: string) => Promise<boolean>) | null): void {
  stepUpHandler = handler;
}
export function onUnauthenticated(handler: (() => void) | null): void {
  unauthenticatedHandler = handler;
}

type Query = Record<string, string | number | boolean | null | undefined>;

export interface RequestOptions {
  query?: Query;
  body?: unknown;
  form?: FormData;
  signal?: AbortSignal;
  headers?: Record<string, string>;
  /** Do not redirect to /login on 401 (used by the session probe and the auth screens). */
  quiet401?: boolean;
  /** Return the raw Response (downloads). */
  raw?: boolean;
  /** Send no sign-in with it. */
  anonymous?: boolean;
}

function buildUrl(path: string, query?: Query): string {
  const url = `${BASE}${path}`;
  if (!query) return url;
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (value !== undefined && value !== null && value !== "") params.set(key, String(value));
  }
  const qs = params.toString();
  return qs ? `${url}?${qs}` : url;
}

async function request<T>(method: string, path: string, opts: RequestOptions = {}, retried = false): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json", ...opts.headers };
  let body: BodyInit | undefined;
  if (opts.form) {
    body = opts.form;
  } else if (opts.body !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(opts.body);
  }
  if (method !== "GET" && csrfToken) headers["X-CSRF-Token"] = csrfToken;

  let response: Response;
  try {
    response = await fetch(buildUrl(path, opts.query), {
      method, headers, body, credentials: opts.anonymous ? "omit" : "same-origin", signal: opts.signal, cache: "no-store",
    });
  } catch (cause) {
    if ((cause as Error)?.name === "AbortError") throw cause;
    throw new ApiError(0, { code: "network", message: "You appear to be offline. Check your connection and try again." });
  }

  if (response.ok) {
    if (opts.raw) return response as unknown as T;
    if (response.status === 204) return undefined as T;
    const type = response.headers.get("content-type") ?? "";
    return (type.includes("application/json") ? await response.json() : await response.text()) as T;
  }

  let parsed: ApiErrorBody = { code: "error", message: `Request failed (${response.status}).` };
  try {
    const json = (await response.json()) as { error?: ApiErrorBody };
    if (json?.error) parsed = json.error;
  } catch {
    /* non-JSON error body */
  }
  const error = new ApiError(response.status, parsed);
  failures.delete(error.message);
  failures.set(error.message, { code: error.code, requestId: error.requestId });
  if (failures.size > 20) failures.delete(failures.keys().next().value!);

  if (response.status === 401 && !opts.quiet401) {
    unauthenticatedHandler?.();
  }
  if (response.status === 403 && error.code === "step_up_required" && stepUpHandler && !retried) {
    const confirmed = await stepUpHandler(error.message);
    if (confirmed) return request<T>(method, path, opts, true);
  }
  throw error;
}

export const api = {
  get: <T>(path: string, query?: Query, opts?: RequestOptions) => request<T>("GET", path, { ...opts, query }),
  post: <T>(path: string, body?: unknown, opts?: RequestOptions) => request<T>("POST", path, { ...opts, body }),
  put: <T>(path: string, body?: unknown, opts?: RequestOptions) => request<T>("PUT", path, { ...opts, body }),
  patch: <T>(path: string, body?: unknown, opts?: RequestOptions) => request<T>("PATCH", path, { ...opts, body }),
  delete: <T>(path: string, opts?: RequestOptions) => request<T>("DELETE", path, opts),
  upload: <T>(path: string, form: FormData, opts?: RequestOptions) => request<T>("POST", path, { ...opts, form }),
  /** Fetch a file and hand it to the browser as a download. */
  async download(path: string, query?: Query, fallbackName = "download"): Promise<void> {
    const response = await request<Response>("GET", path, { query, raw: true, headers: { Accept: "*/*" } });
    const blob = await response.blob();
    const disposition = response.headers.get("content-disposition") ?? "";
    const match = /filename\*?=(?:UTF-8'')?"?([^";]+)"?/i.exec(disposition);
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = match?.[1] ? decodeURIComponent(match[1]) : fallbackName;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  },
};

export interface Page<T> {
  items: T[];
  total?: number;
}

export function errorMessage(error: unknown, fallback = "Something went wrong. Please try again."): string {
  if (error instanceof ApiError) return error.message;
  if (error instanceof Error && error.message) return error.message;
  return fallback;
}
