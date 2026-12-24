"use client";

import { useLayoutEffect, useRef } from "react";

const LEAVE_MS = 240;

/**
 * Put this inside an animated panel that may be removed at once (`{open && <Dialog open />}`).
 * React takes such a panel off the page before its closing animation can run, so an inert copy is
 * left behind for a moment with `data-state="closed"`, which plays the panel's own closing animation.
 */
export function Leaving() {
  const ref = useRef<HTMLSpanElement>(null);
  useLayoutEffect(() => {
    const panel = ref.current?.parentElement;
    return () => {
      // Already closing by itself, or the person prefers less motion.
      if (!panel || panel.dataset.state === "closed" || window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
      queueMicrotask(() => {
        if (panel.isConnected) return; // still on the page: only the effect was re-run
        const copy = panel.cloneNode(true) as HTMLElement;
        // A copy forgets what was chosen in dropdowns and typed in boxes, so it would flash "Choose…" while closing.
        const boxes = "select, textarea, input";
        const originals = panel.querySelectorAll<HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement>(boxes);
        copy.querySelectorAll<HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement>(boxes).forEach((el, i) => {
          const from = originals[i];
          if (!from || (el instanceof HTMLInputElement && el.type === "file")) return;
          el.value = from.value;
          if (el instanceof HTMLInputElement) el.checked = (from as HTMLInputElement).checked;
        });
        for (const el of [copy, ...copy.querySelectorAll<HTMLElement>("*")]) {
          for (const name of ["id", "for", "name", "role", "aria-label", "aria-labelledby", "aria-describedby", "tabindex"]) el.removeAttribute(name);
        }
        copy.querySelectorAll("iframe, audio, video").forEach((el) => el.remove());
        copy.dataset.state = "closed";
        copy.dataset.leaving = "";
        copy.inert = true;
        copy.setAttribute("aria-hidden", "true");
        document.body.append(copy);
        setTimeout(() => copy.remove(), LEAVE_MS);
      });
    };
  }, []);
  return <span ref={ref} hidden />;
}
