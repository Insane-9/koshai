"use client";

import { useCallback, useEffect, useRef, type KeyboardEvent as ReactKeyboardEvent, type MouseEvent as ReactMouseEvent, type PointerEvent as ReactPointerEvent, type RefObject } from "react";
import { useStored } from "./use-stored";

const A_PRESS = 7; // pixels: less is a press, more is a move
const EDGE = 6;

/** Lets a person put something where they like. It stays on the screen, and is there again next time. Arrow keys move it too. */
export function useDrag(key: string, box: RefObject<HTMLDivElement | null>) {
  const [kept, keep] = useStored(key, "0,0");
  const [x = 0, y = 0] = kept.split(",").map((n) => Number(n) || 0);
  const from = useRef<{ x: number; y: number; dx: number; dy: number; moved: boolean } | null>(null);
  const justMoved = useRef(false);

  const put = useCallback((dx: number, dy: number, last: { x: number; y: number }) => {
    const now = box.current?.getBoundingClientRect();
    if (!now) return;
    const home = { left: now.left - last.x, top: now.top - last.y };
    const nx = Math.min(window.innerWidth - EDGE - now.width - home.left, Math.max(EDGE - home.left, dx));
    const ny = Math.min(window.innerHeight - EDGE - now.height - home.top, Math.max(EDGE - home.top, dy));
    if (Math.round(nx) !== last.x || Math.round(ny) !== last.y) keep(`${Math.round(nx)},${Math.round(ny)}`);
  }, [keep, box]);

  // A smaller window or a turned phone must not leave it outside.
  useEffect(() => {
    const again = () => put(x, y, { x, y });
    const t = setTimeout(again, 450); // after what it sits in has arrived
    window.addEventListener("resize", again);
    return () => { clearTimeout(t); window.removeEventListener("resize", again); };
  }, [put, x, y]);

  return {
    style: { transform: `translate(${x}px, ${y}px)`, touchAction: "none" as const },
    /** True once after a move, so the press that ends it does nothing. */
    wasMoved: () => { const moved = justMoved.current; justMoved.current = false; return moved; },
    handlers: {
      onMouseDown: (e: ReactMouseEvent) => e.preventDefault(), // or the browser drags the link that lies under it
      onPointerDown: (e: ReactPointerEvent) => { if (e.button === 0) { e.currentTarget.setPointerCapture(e.pointerId); justMoved.current = false; from.current = { x: e.clientX, y: e.clientY, dx: x, dy: y, moved: false }; } },
      onPointerMove: (e: ReactPointerEvent) => {
        const f = from.current;
        if (!f || (!f.moved && Math.hypot(e.clientX - f.x, e.clientY - f.y) < A_PRESS)) return;
        f.moved = true;
        put(f.dx + e.clientX - f.x, f.dy + e.clientY - f.y, { x, y });
      },
      onPointerUp: () => { justMoved.current = from.current?.moved ?? false; from.current = null; },
      onPointerCancel: () => { from.current = null; },
      onKeyDown: (e: ReactKeyboardEvent) => {
        const step = { ArrowLeft: [-24, 0], ArrowRight: [24, 0], ArrowUp: [0, -24], ArrowDown: [0, 24] }[e.key];
        if (step) { e.preventDefault(); put(x + step[0]!, y + step[1]!, { x, y }); }
      },
    },
  };
}
