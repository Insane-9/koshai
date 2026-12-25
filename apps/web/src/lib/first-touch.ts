/** Browsers, phones above all, allow sound only after the person has touched the page. Runs `then` once, at the next touch or key press. */
export function onFirstTouch(then: () => void): () => void {
  const events = ["pointerup", "touchend", "keydown"] as const;
  const stop = () => events.forEach((name) => window.removeEventListener(name, once, true));
  const once = () => { stop(); then(); };
  events.forEach((name) => window.addEventListener(name, once, true));
  return stop;
}
