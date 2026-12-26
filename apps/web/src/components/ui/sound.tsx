"use client";

import { useEffect, useState } from "react";
import { api, errorMessage } from "@/lib/api";
import { Skeleton } from "./card";

/** A sound that needs the caller's session or link to be fetched, so its address cannot sit in the page. */
export function Sound({ path, label, headers }: { path: string; label: string; headers?: Record<string, string> }) {
  const [url, setUrl] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const token = headers?.["X-Talk-Token"];
  useEffect(() => {
    let made: string | null = null;
    let gone = false;
    const extra: Record<string, string> = token ? { "X-Talk-Token": token } : {};
    api.get<Response>(path, undefined, { raw: true, quiet401: Boolean(token), headers: { Accept: "audio/wav", ...extra } })
      .then((r) => r.blob())
      .then((b) => { if (!gone) { made = URL.createObjectURL(b); setUrl(made); } })
      .catch((e: unknown) => { if (!gone) setProblem(errorMessage(e)); });
    return () => { gone = true; if (made) URL.revokeObjectURL(made); };
  }, [path, token]);
  if (problem) return <p role="alert" className="text-sm text-neg">{problem}</p>;
  if (!url) return <Skeleton className="h-11 w-full rounded-full" />;
  return <audio controls preload="auto" src={url} aria-label={label} className="h-11 w-full" />;
}
