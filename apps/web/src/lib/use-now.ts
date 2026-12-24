"use client";

import { useSyncExternalStore } from "react";

/**
 * The current time as render-safe state. Components that derive "expired", "overdue" or
 * "active" from timestamps read the clock through this hook instead of calling `Date.now()`
 * during render, and re-render when the shared ticker advances (every 30 s while mounted).
 */
const TICK_MS = 30_000;
let now = Date.now();
let timer: ReturnType<typeof setInterval> | null = null;
const listeners = new Set<() => void>();

function tick(): void {
  now = Date.now();
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  if (timer === null) {
    timer = setInterval(tick, TICK_MS);
    // The module clock may be stale if nothing was subscribed for a while.
    if (Date.now() - now > 1000) queueMicrotask(tick);
  }
  return () => {
    listeners.delete(listener);
    if (listeners.size === 0 && timer !== null) {
      clearInterval(timer);
      timer = null;
    }
  };
}

const snapshot = () => now;

/** Milliseconds since the epoch, refreshed every 30 seconds. */
export function useNow(): number {
  return useSyncExternalStore(subscribe, snapshot, snapshot);
}
