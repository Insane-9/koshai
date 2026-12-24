"use client";

import { Download } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { api, errorMessage } from "@/lib/api";
import { useSession } from "@/lib/session";

/** CSV download from `/exports/*`. Shown only to roles that may export; the API records every export. */
export function ExportButton({ path, query, filename, disabled }: { path: string; query: Record<string, string | undefined>; filename: string; disabled?: boolean }) {
  const { can } = useSession();
  const [busy, setBusy] = useState(false);
  if (!can("ledger.export")) return null;
  const run = async () => {
    setBusy(true);
    try {
      await api.download(`/exports/${path}`, query, filename);
    } catch (error) {
      toast.error(errorMessage(error, "The export could not be prepared."));
    } finally {
      setBusy(false);
    }
  };
  return <Button icon={<Download className="h-4 w-4" />} loading={busy} disabled={disabled} onClick={() => void run()}>Export CSV</Button>;
}
