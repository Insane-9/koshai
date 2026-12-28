/** Mira, the one assistant for logging and asking: types and API calls. */

import { api } from "@/lib/api";
import type { Draft } from "@/lib/capture";

export interface KoshOption { value: string; label: string; hint: string | null }
export interface KoshProgress { field: string; label: string; value: string | null; done: boolean }
export interface KoshAnswer {
  answer: string;
  citations: { act_or_rule: string; section_ref: string; verification_status?: string }[];
  grounding: string;
  grounding_verified: boolean;
  has_unverified_rules: boolean;
  needs_professional_judgement: boolean;
  ca_checklist: string[];
  disclaimer: string;
  refused: boolean;
  cached: boolean;
}
export type KoshKind = "ask" | "options" | "confirm" | "done" | "answer" | "greet" | "help" | "off_topic" | "flagged" | "refused" | "discarded" | "saved_draft" | "reminder" | "found" | "leave";

/** What a tool collected, found or did: plain rows, and the page it belongs to. */
export interface KoshCard { title: string; rows: { label: string; value: string; note: string | null }[]; href: string | null; link: string | null; go?: boolean; ready?: boolean }
/** One thing Mira can do for this person. */
export interface KoshTool { name: string; part: string; title: string; about: string; example: string; writes: boolean; page: string }

export interface KoshTurn {
  session_id: string;
  kind: KoshKind;
  reply: string;
  transcript: string | null;
  speech: { text: string; language: string };
  options: KoshOption[];
  quick_replies: { label: string; text: string }[];
  draft: Draft | null;
  progress: KoshProgress[];
  answer: KoshAnswer | null;
  expects_reply: boolean;
  flagged: boolean;
  /** Mira asked for an invoice: a file attached now belongs to that entry. */
  wants_file?: boolean;
  /** They asked to report something: open the form. */
  report?: boolean;
  /** They asked to exit: close the window. */
  leave?: boolean;
  card?: KoshCard | null;
}
export interface KoshLine { role: "user" | "kosh"; text: string; kind?: KoshKind | null; spoken?: boolean; answer?: KoshAnswer | null }
/** A past conversation in the list. Only its owner can see it. */
export interface KoshPast { id: string; title: string; preview: string | null; messages: number; created_at: string; updated_at: string; unfinished: boolean }
export interface KoshCurrent { session_id: string | null; turns: KoshLine[]; earlier?: boolean; draft: Draft | null; progress: KoshProgress[]; wants_file?: boolean }
export interface KoshSpeech { text: string; language: string; audio_base64: string | null; mime: string | null }

function audioForm(audio: Blob): FormData {
  const form = new FormData();
  const ext = audio.type.includes("ogg") ? "ogg" : audio.type.includes("mp4") ? "m4a" : audio.type.includes("wav") ? "wav" : "webm";
  form.append("audio", audio, `kosh.${ext}`);
  return form;
}

/** What Mira answers in. "auto" follows the person. The same list as LANGUAGES in the API (capture/languages.py). */
export const MIRA_LANGUAGES = [["auto", "Same as mine"], ["en-IN", "English"], ["hi-IN", "Hindi (Hinglish)"], ["bn-IN", "বাংলা · Bengali"], ["mr-IN", "मराठी · Marathi"], ["ta-IN", "தமிழ் · Tamil"], ["te-IN", "తెలుగు · Telugu"],
  ["gu-IN", "ગુજરાતી · Gujarati"], ["kn-IN", "ಕನ್ನಡ · Kannada"], ["ml-IN", "മലയാളം · Malayalam"], ["pa-IN", "ਪੰਜਾਬੀ · Punjabi"], ["od-IN", "ଓଡ଼ିଆ · Odia"]] as const;

/** Who speaks English and Hinglish. The same ids as _VOICES in the API (capture/speech.py); the first is the usual one. */
export const MIRA_VOICES = [["simran", "Simran"], ["aparna", "Aparna"]] as const;

export const koshApi = {
  turn: (body: { text?: string; session_id: string | null; choice?: string; draft_id?: string; reminder_id?: string; language?: string }) => api.post<KoshTurn>("/assistant/turn", body),
  voice: (audio: Blob, sessionId: string | null, language: string) => {
    const form = audioForm(audio);
    form.append("language", language);
    if (sessionId) form.append("session_id", sessionId);
    return api.upload<KoshTurn>("/assistant/turn/voice", form);
  },
  /** Speak to type: only the words come back. Nothing is logged. */
  transcribe: (audio: Blob, wake = false) => {
    const form = audioForm(audio);
    if (wake) form.append("wake", "true");
    return api.upload<{ text: string }>("/assistant/transcribe", form);
  },
  attach: (file: File, sessionId: string) => {
    const form = new FormData();
    form.append("file", file, file.name);
    form.append("session_id", sessionId);
    return api.upload<KoshTurn>("/assistant/attach", form);
  },
  tools: () => api.get<{ items: KoshTool[] }>("/assistant/tools"),
  speak: (sessionId: string, voice: string) => api.post<KoshSpeech>("/assistant/speak", { session_id: sessionId, voice }),
  past: (q: string, before?: string) => {
    const query = new URLSearchParams();
    if (q) query.set("q", q);
    if (before) query.set("before", before);
    return api.get<{ items: KoshPast[]; has_more: boolean }>(`/assistant/sessions${query.size ? `?${query}` : ""}`);
  },
  openPast: (id: string) => api.get<KoshCurrent>(`/assistant/sessions/${id}`),
  deletePast: (id: string) => api.delete(`/assistant/sessions/${id}`),
};
