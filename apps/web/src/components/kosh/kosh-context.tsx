"use client";

import { createContext, useContext } from "react";
import type { Draft } from "@/lib/capture";
import type { KoshAnswer, KoshCard, KoshKind, KoshOption, KoshProgress } from "@/lib/kosh";
import type { WakeState } from "./use-wake-word";

export interface Message {
  id: string;
  role: "user" | "kosh";
  text: string;
  kind?: KoshKind | "notice" | "error";
  answer?: KoshAnswer | null;
  spoken?: boolean;
  card?: KoshCard | null;
}

export interface KoshState {
  messages: Message[];
  /** What the latest reply offered; empty as soon as the next message is sent. */
  options: KoshOption[];
  quick: { label: string; text: string }[];
  draft: Draft | null;
  progress: KoshProgress[];
  /** Mira is waiting for an invoice, so the next file goes to that entry. */
  wantsFile: boolean;
  phase: "idle" | "recording" | "working";
  workingLabel: string;
  seconds: number;
  maxSeconds: number;
  holding: boolean;
  speaking: boolean;
  micProblem: string | null;
  queued: number;
  canSpeakBack: boolean;
}

export interface KoshController extends KoshState {
  isOpen: boolean;
  open: (opts?: { listen?: boolean; text?: string }) => void;
  close: () => void;
  /** ``shown`` is what appears on screen when it differs from what is sent (a button in another language). */
  send: (text: string, choice?: string, shown?: string) => void;
  upload: (file: File) => void;
  /** Open the conversation at a reminder: Mira asks its question again. */
  answerReminder: (id: string) => void;
  listen: () => void;
  /** A conversation is on: the microphone stays open, also while she thinks and speaks, until it is ended. */
  talking: boolean;
  /** The person is speaking at this moment. */
  hearing: boolean;
  startTalk: () => void;
  endTalk: () => void;
  finishListening: () => void;
  cancelListening: () => void;
  speakLast: () => void;
  hush: () => void;
  reset: () => void;
  /** The conversation on screen, or null for a new one. */
  sessionId: string | null;
  /** Bring an earlier conversation back and carry on with it. */
  openPast: (id: string) => Promise<boolean>;
  setDraft: (draft: Draft) => void;
  draftFinished: (draft: Draft, action: "confirmed" | "discarded") => void;
  /** Text handed to the composer by whoever opened the window. */
  seed: { text: string; at: number; append?: boolean };
  setInline: (inline: boolean) => void;
  voiceReplies: boolean;
  setVoiceReplies: (on: boolean) => void;
  /** The microphone fills the message box instead of sending at once. */
  checkFirst: boolean;
  setCheckFirst: (on: boolean) => void;
  /** What Mira answers in; "auto" follows the person. */
  language: string;
  setLanguage: (code: string) => void;
  /** Who speaks English and Hinglish; other languages have one voice each. */
  speaker: string;
  setSpeaker: (id: string) => void;
  wakeEnabled: boolean;
  setWakeEnabled: (on: boolean) => void;
  wake: WakeState;
}

export const KoshContext = createContext<KoshController | null>(null);

/** How loud the microphone is right now. Apart from the rest: it changes many times a second, and only the gem needs it. */
export const KoshLevelContext = createContext(0);
export const useKoshLevel = () => useContext(KoshLevelContext);

export function useKosh(): KoshController {
  const value = useContext(KoshContext);
  if (!value) throw new Error("useKosh needs a KoshProvider");
  return value;
}
