/** The welcome after signing in: when it shows, and what is on it at each moment. */

const KEY = "koshai.welcome";
const OPEN = "koshai:welcome";
/** localStorage: "1" = this person asked not to see it again. */
export const WELCOME_OFF = "koshai.welcome-hidden";

/** localStorage: "1" = this device has been told what listening for her name means. */
export const WAKE_TOLD = "koshai.kosh.wake-told";

export type Welcome = "big" | "small" | null;

const wanted = (): boolean => { try { return window.localStorage.getItem(WELCOME_OFF) !== "1"; } catch { return true; } };

/** What to show as the app opens. A tab that has not had the welcome yet is a new visit, also when still signed in from before. */
export function firstWelcome(path: string): Welcome {
  let kept: string | null = null;
  try { kept = window.sessionStorage.getItem(KEY); } catch { /* then it is a new visit */ }
  if (kept === null) return path === "/home" && wanted() ? "big" : null;
  const state = readWelcome();
  return state === "big" && path !== "/home" ? "small" : state; // a link to a page was opened: do not stand in front of it
}
export function readWelcome(): Welcome {
  try {
    const value = window.sessionStorage.getItem(KEY);
    return value === "big" || value === "small" ? value : null;
  } catch { return null; }
}
export function keepWelcome(state: Welcome): void {
  try {
    window.sessionStorage.setItem(KEY, state ?? "closed");
  } catch { /* storage unavailable: it only shows again after a reload */ }
}
/** Someone has just signed in, signed up, or opened or gone back to the sample business. */
export function arrived(): void {
  keepWelcome(wanted() ? "big" : null);
}
/** From the account menu, at any time. */
export function showWelcome(): void {
  try { window.localStorage.removeItem(WELCOME_OFF); } catch { /* it still opens now */ } // asked for again, so it may greet again
  window.dispatchEvent(new Event(OPEN));
}
export function onShowWelcome(show: () => void): () => void {
  window.addEventListener(OPEN, show);
  return () => window.removeEventListener(OPEN, show);
}

export interface Example { said: string; writes: boolean }
/** Things to say to Mira, in the welcome and in her panel. Each was tried on the sample business (apps/api/tests/assistant/test_safety.py). */
export const EXAMPLES: Example[] = [
  { said: "Ramesh ko 5000 diye", writes: true },
  { said: "Cabs ke 10,000 pay kiye, credit card se", writes: true },
  { said: "Who is late to pay me?", writes: false },
];

export const TICK_MS = 9; // counted by the clock, not by redraws, so a slow computer is not slower
const HOLD = 7;         // ticks a finished line rests before the next
const REST = 55;        // and the last one, before the card moves up

export interface Frame { name: string; lines: string[]; typing: number; done: boolean }

/** What has been typed after so many ticks: "Hey Mira", rubbed out to "Hello Mira", then each example. typing -1 = the name. */
export function frameAt(tick: number, names: string[], said: string[]): Frame {
  let left = tick;
  for (const [i, name] of names.entries()) {
    const last = i === names.length - 1;
    if (left <= name.length + HOLD) return { name: name.slice(0, left), lines: [], typing: -1, done: false };
    left -= name.length + HOLD;
    if (last) break;
    const rub = Math.ceil(name.length / 2);
    if (left <= rub) return { name: name.slice(0, Math.max(0, name.length - left * 2)), lines: [], typing: -1, done: false };
    left -= rub;
  }
  const name = names.at(-1) ?? "";
  const lines: string[] = [];
  for (const [i, line] of said.entries()) {
    lines.push(line.slice(0, left));
    if (left <= line.length + HOLD) return { name, lines, typing: left < line.length ? i : said.length, done: false };
    left -= line.length + HOLD;
  }
  return { name, lines, typing: said.length, done: left >= REST };
}
