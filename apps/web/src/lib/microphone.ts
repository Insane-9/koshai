"use client";

import { useSyncExternalStore } from "react";

/** Only one thing listens at a time: while a text box is being dictated to, "Hey Mira" waits. */
let holders = 0;
const listeners = new Set<() => void>();
const notify = () => listeners.forEach((l) => l());

export function takeMicrophone(): () => void {
  holders += 1;
  notify();
  let released = false;
  return () => {
    if (released) return;
    released = true;
    holders -= 1;
    notify();
  };
}

export function useMicTaken(): boolean {
  return useSyncExternalStore((l) => { listeners.add(l); return () => listeners.delete(l); }, () => holders > 0, () => false);
}

/** Spoken words go after what is already in the box. */
export function joinText(before: string, spoken: string, maxLength: number): string {
  const said = spoken.trim();
  if (!said) return before;
  return (before.trim() ? `${before.trimEnd()} ${said}` : said).slice(0, maxLength);
}
