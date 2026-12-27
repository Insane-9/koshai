"use client";

import { MiraMark } from "@/components/brand";

/** She heard her name: light runs around the edge of the screen and Mira pops up in the middle. It never takes a click. */
export function WakeFlash({ asked, onDone }: { asked: boolean; onDone: () => void }) {
  return (
    <div role="status" data-testid="wake-flash" onAnimationEnd={(e) => { if (e.target === e.currentTarget) onDone(); }}
      className="pointer-events-none fixed inset-0 z-[70] flex items-center justify-center" style={{ animation: "wake-hold 1.5s ease-out both" }}>
      <span aria-hidden="true" className="wake-edge absolute inset-0" />
      <div className="relative flex flex-col items-center" style={{ animation: "wake-pop 1.5s var(--ease-out-expo) both" }}>
        {[0, 1, 2].map((i) => (
          <span key={i} aria-hidden="true" className="absolute top-0 h-24 w-24 rounded-full border-2 border-accent" style={{ animation: `wake-ring 1.1s ${i * 0.16}s var(--ease-out-expo) both` }} />
        ))}
        <span className="relative flex h-24 w-24 items-center justify-center rounded-full border border-line bg-surface shadow-lg"><MiraMark size={56} dotClassName="fill-accent" /></span>
        <span className="mt-4 rounded-full bg-ink px-4 py-1.5 text-[14px] font-medium text-ink-inverse shadow-lg">{asked ? "On it" : "Yes, I'm listening"}</span>
      </div>
    </div>
  );
}
