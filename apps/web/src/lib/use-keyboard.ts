"use client";

import { useSyncExternalStore } from "react";

const SMALLEST_KEYBOARD = 90; // less than this is the browser's own address bar coming and going

function read(): string {
  const view = window.visualViewport;
  if (!view || view.scale > 1.05) return "0,0"; // pinched to zoom: not a keyboard
  const hidden = Math.round(window.innerHeight - view.height - view.offsetTop);
  return hidden >= SMALLEST_KEYBOARD ? `${hidden},${Math.round(view.height)}` : "0,0";
}

/** How much of the bottom of the page the phone's keyboard covers, and the height that is left. Both 0 when it is shut. */
export function useKeyboard(): { covers: number; left: number } {
  const value = useSyncExternalStore((changed) => {
    const view = window.visualViewport;
    view?.addEventListener("resize", changed);
    view?.addEventListener("scroll", changed);
    return () => { view?.removeEventListener("resize", changed); view?.removeEventListener("scroll", changed); };
  }, read, () => "0,0");
  const [covers = 0, left = 0] = value.split(",").map(Number);
  return { covers, left };
}
