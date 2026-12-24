"use client";

import { Mic, Square } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { Spinner } from "@/components/ui/button";
import { useRecorder } from "@/components/voice/use-recorder";
import { errorMessage } from "@/lib/api";
import { cn } from "@/lib/cn";
import { koshApi } from "@/lib/kosh";
import { joinText, takeMicrophone } from "@/lib/microphone";
import { useSession } from "@/lib/session";

const BLOCKED = { description: "Allow it in your browser's site settings, or type instead." };
const MIN_BYTES = 1200; // less than this is a tap, not words

/**
 * Speak to type, for any text box. The words land in the box for the person to check; nothing is sent.
 * Sarvam writes them down; without a key the button says so.
 */
export function DictateButton({ value, onChange, maxLength, onDone, disabled = false, label = "Speak to type", className }: {
  value: string; onChange: (text: string) => void; maxLength: number; onDone?: (text: string) => void; disabled?: boolean; label?: string; className?: string;
}) {
  const { session, can } = useSession();
  const [phase, setPhase] = useState<"idle" | "listening" | "writing">("idle");
  const live = useRef({ value, onChange, onDone });
  useEffect(() => { live.current = { value, onChange, onDone }; });
  const release = useRef<(() => void) | null>(null);
  const mounted = useRef(true);

  const finish = () => { release.current?.(); release.current = null; if (mounted.current) setPhase("idle"); };
  const transcribe = async (blob: Blob | null) => {
    if (!blob || blob.size < MIN_BYTES) { finish(); return; }
    setPhase("writing");
    try {
      const { text } = await koshApi.transcribe(blob);
      if (mounted.current) {
        const all = joinText(live.current.value, text, maxLength);
        live.current.onChange(all);
        if (text.trim()) live.current.onDone?.(all);
      }
    } catch (err) {
      toast.error(errorMessage(err));
    }
    finish();
  };
  const recorder = useRecorder((blob) => void transcribe(blob), finish);

  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; release.current?.(); release.current = null; };
  }, []);

  // Sent while still listening: the box was emptied, so what is being said now must not land in the next message.
  const before = useRef(value);
  useEffect(() => {
    const emptied = before.current !== "" && value === "";
    before.current = value;
    if (emptied && phase === "listening") { recorder.cancel(); release.current?.(); release.current = null; setPhase("idle"); }
  }, [value, phase, recorder]);

  // Sarvam needs a signed-in person who may talk to Mira.
  const sarvam = session?.ai_provider === "sarvam" && (can("capture.create") || can("copilot.ask"));

  const start = async () => {
    if (!sarvam) {
      toast.message("Voice needs a Sarvam API key", { description: "Typing works the same." });
      return;
    }
    release.current = takeMicrophone();
    setPhase("listening");
    if (!(await recorder.start({ handsFree: true }))) {
      toast.error("The microphone is not available", BLOCKED);
      finish();
    }
  };

  const stop = async () => {
    await transcribe(await recorder.stop());
  };

  const listening = phase === "listening";
  return (
    <button type="button" disabled={(disabled && !listening) || phase === "writing"} aria-pressed={listening} onClick={() => void (listening ? stop() : start())}
      aria-label={listening ? "Stop listening" : phase === "writing" ? "Writing down what you said" : label} title={listening ? "Stop listening" : label}
      className={cn("relative flex shrink-0 items-center justify-center rounded-full transition-colors disabled:opacity-60",
        listening ? "bg-accent text-accent-ink" : "bg-accent-soft text-accent hover:bg-accent hover:text-accent-ink", className)}>
      {listening && <span className="absolute inset-0 rounded-full bg-accent/25 motion-safe:animate-ping" aria-hidden="true" />}
      {phase === "writing" ? <Spinner className="h-4 w-4" /> : listening ? <Square className="relative h-3 w-3 fill-current" /> : <Mic className="h-4 w-4" />}
      <span className="sr-only" role="status">{listening ? "Listening" : ""}</span>
    </button>
  );
}
