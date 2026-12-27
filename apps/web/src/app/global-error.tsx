"use client";

import { useState } from "react";
import { sendReport } from "@/lib/report";

/** The whole app broke, so nothing of it can be used here: no theme, no dialog. */
export default function GlobalError({ error }: { error: Error & { digest?: string } }) {
  const [state, setState] = useState<"new" | "sending" | "sent" | "failed">("new");
  const shown = `The app could not be shown. ${error.name}: ${error.message}`.slice(0, 500);
  const report = async () => {
    setState("sending");
    try {
      await sendReport({ source: "error", shown, code: error.digest ?? "app_broke" }, "");
      setState("sent");
    } catch { setState("failed"); }
  };
  const button = { padding: "10px 18px", borderRadius: 10, border: "1px solid #999", background: "transparent", color: "inherit", font: "inherit", cursor: "pointer" };
  return (
    <html lang="en">
      <body style={{ margin: 0, minHeight: "100dvh", display: "grid", placeContent: "center", justifyItems: "center", gap: 14, padding: 24, textAlign: "center", fontFamily: "system-ui, sans-serif", colorScheme: "light dark" }}>
        <title>KoshAI could not be shown</title>
        <h1 style={{ margin: 0 }}>KoshAI could not be shown</h1>
        <p style={{ margin: 0 }}>Your books are safe. Load the page again, or report it so we can fix it.</p>
        <div style={{ display: "flex", gap: 10, justifyContent: "center" }}>
          <button type="button" style={button} onClick={() => window.location.reload()}>Load again</button>
          <button type="button" style={button} disabled={state === "sending" || state === "sent"} onClick={() => void report()}>{state === "sent" ? "Reported, thank you" : state === "failed" ? "Could not send. Try again" : "Report"}</button>
        </div>
        <p style={{ margin: 0, maxWidth: 520, fontSize: 13, opacity: 0.75, overflowWrap: "anywhere" }}>Report sends this: {shown}</p>
      </body>
    </html>
  );
}
