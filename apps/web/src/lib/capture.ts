/** Capture ("whisper-to-ledger") client: types, API calls and the offline queue. */

import { api, ApiError, type Page } from "@/lib/api";

export interface AccountRef { id: string; code: string; name: string }

export interface DraftFields {
  amount_minor: number | null;
  currency: string;
  entry_date: string | null;
  counterparty: string | null;
  memo: string | null;
  category_account: AccountRef | null;
  payment_account: AccountRef | null;
  cost_center_id: string | null;
  project_id: string | null;
  tax: { treatment: "none" | "inclusive" | "exclusive"; rate_bps: number | null; tax_minor: number | null } | null;
}

export interface JournalLinePreview {
  account_id: string; account_code: string; account_name: string; debit_minor: number; credit_minor: number; memo: string | null;
}

export type DraftStatus = "draft" | "needs_clarification" | "confirmed" | "posted" | "discarded" | "rejected" | "needs_attention";

export interface Draft {
  id: string;
  status: DraftStatus;
  source: "voice" | "text" | "document" | "email" | "sync";
  kind: "expense" | "income" | "transfer" | "bill" | "invoice" | "claim" | "note" | "unknown";
  transcript: string | null;
  language: string | null;
  created_at: string;
  captured_at: string | null;
  created_by_name: string | null;
  confidence: number;
  fields: DraftFields;
  field_confidence: Partial<Record<"amount_minor" | "category_account" | "payment_account" | "entry_date" | "counterparty", number>>;
  proposed_journal: { entry_date: string; narration: string; lines: JournalLinePreview[] } | null;
  clarification: { field: string; question: string; options: { value: string; label: string; hint: string | null }[] } | null;
  warnings: { code: string; message: string }[];
  refusal_reason: string | null;
  document: { object_id: string; filename: string; mime: string } | null;
  /** Brand, serial number, warranty or a late invoice, added after the entry was logged. */
  details?: { field: "brand" | "serial" | "warranty" | "invoice"; value: string; object_id: string | null }[];
  extracted: Record<string, unknown> | null;
  result: { type: string; id: string; status: string; posted_entry_id: string | null; approval_request_id: string | null } | null;
  metrics: { asr_ms: number | null; nlu_ms: number | null } | null;
}

export interface DraftPatch {
  amount_minor?: number | null;
  entry_date?: string;
  counterparty?: string | null;
  memo?: string | null;
  category_account_id?: string;
  payment_account_id?: string;
  cost_center_id?: string | null;
  project_id?: string | null;
  kind?: Draft["kind"];
}

export interface Readback { text: string; language: string; audio_base64: string | null; mime: string | null }

export function clientId(): string {
  return typeof crypto !== "undefined" && "randomUUID" in crypto ? crypto.randomUUID() : `${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

export const captureApi = {
  text: (text: string, extra?: { client_id?: string; captured_at?: string }) =>
    api.post<Draft>("/capture/text", { text, client_id: extra?.client_id ?? clientId(), captured_at: extra?.captured_at }),
  voice: (audio: Blob, language?: string) => {
    const form = new FormData();
    const ext = audio.type.includes("ogg") ? "ogg" : audio.type.includes("mp4") ? "m4a" : audio.type.includes("wav") ? "wav" : "webm";
    form.append("audio", audio, `capture.${ext}`);
    form.append("client_id", clientId());
    if (language) form.append("language", language);
    return api.upload<Draft>("/capture/voice", form);
  },
  /** Up to five minutes about many payments. Saves nothing: it answers with the entries it heard. */
  day: (audio: Blob) => {
    const form = new FormData();
    form.append("audio", audio, "day");
    return api.upload<{ transcript: string; entries: { text: string; sure: boolean }[] }>("/capture/day", form);
  },
  document: (file: File) => {
    const form = new FormData();
    form.append("file", file, file.name);
    return api.upload<Draft>("/capture/document", form);
  },
  list: (query: { status?: string; source?: string; mine?: boolean; limit?: number; offset?: number }) => api.get<Page<Draft>>("/capture/drafts", query),
  get: (id: string) => api.get<Draft>(`/capture/drafts/${id}`),
  patch: (id: string, patch: DraftPatch) => api.patch<Draft>(`/capture/drafts/${id}`, patch),
  clarify: (id: string, field: string, value: string) => api.post<Draft>(`/capture/drafts/${id}/clarify`, { field, value }),
  confirm: (id: string) => api.post<Draft>(`/capture/drafts/${id}/confirm`),
  discard: (id: string) => api.post<Draft>(`/capture/drafts/${id}/discard`),
  readback: (id: string) => api.get<Readback>(`/capture/drafts/${id}/readback`),
};

/* --------------------------------- offline queue ---------------------------------
   A typed capture made with no connection is kept in IndexedDB (this device only) and sent
   when the network returns. The server de-duplicates on client_id, so replays are harmless.
   The queue is wiped on sign-out together with the rest of site storage. */

interface QueuedCapture { client_id: string; text: string; captured_at: string }
const DB = "koshai-offline";
const STORE = "captures";

function openDb(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(DB, 1);
    request.onupgradeneeded = () => request.result.createObjectStore(STORE, { keyPath: "client_id" });
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}

async function withStore<T>(mode: IDBTransactionMode, run: (store: IDBObjectStore) => IDBRequest<T>): Promise<T> {
  const db = await openDb();
  try {
    return await new Promise<T>((resolve, reject) => {
      const request = run(db.transaction(STORE, mode).objectStore(STORE));
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error);
    });
  } finally {
    db.close();
  }
}

export const offlineQueue = {
  async add(text: string): Promise<QueuedCapture> {
    const item = { client_id: clientId(), text, captured_at: new Date().toISOString() };
    await withStore("readwrite", (s) => s.put(item));
    return item;
  },
  all: () => withStore<QueuedCapture[]>("readonly", (s) => s.getAll() as IDBRequest<QueuedCapture[]>),
  remove: (id: string) => withStore("readwrite", (s) => s.delete(id)),
  async count(): Promise<number> {
    try {
      return await withStore("readonly", (s) => s.count());
    } catch {
      return 0;
    }
  },
  /** Send everything queued. Returns how many were accepted and how many need attention. */
  async flush(): Promise<{ sent: number; attention: number }> {
    const items = await this.all().catch(() => [] as QueuedCapture[]);
    if (items.length === 0) return { sent: 0, attention: 0 };
    const response = await api.post<{ results: { client_id: string; status: string }[] }>("/capture/sync", { items });
    let sent = 0;
    let attention = 0;
    for (const result of response.results) {
      if (result.status === "failed") continue; // keep for the next attempt
      await this.remove(result.client_id);
      sent += 1;
      if (result.status === "needs_attention") attention += 1;
    }
    return { sent, attention };
  },
};

export function isOfflineError(error: unknown): boolean {
  return error instanceof ApiError && error.code === "network";
}
