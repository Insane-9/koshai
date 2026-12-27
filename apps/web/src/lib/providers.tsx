"use client";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { Toaster } from "sonner";
import { ApiError } from "@/lib/api";
import { reportableToasts } from "@/lib/report";
import { SessionProvider } from "@/lib/session";
import { ReportDialog } from "@/components/report/report-dialog";
import { ServiceWorker } from "@/components/service-worker";
import { StepUpProvider } from "@/components/step-up";
import { ThemeProvider } from "@/components/theme";
import { TooltipProvider } from "@/components/ui/tooltip";

reportableToasts();

export function Providers({ children }: { children: ReactNode }) {
  const [client] = useState(
    () =>
      new QueryClient({
        defaultOptions: {
          queries: {
            staleTime: 15_000,
            refetchOnWindowFocus: true,
            retry: (count, error) => {
              // Never retry what will not change: auth, permission, validation, not-found.
              if (error instanceof ApiError && error.status >= 400 && error.status < 500) return false;
              return count < 2;
            },
          },
          mutations: { retry: false },
        },
      }),
  );
  return (
    <ThemeProvider>
      <QueryClientProvider client={client}>
        <SessionProvider>
          <TooltipProvider>
            <StepUpProvider>{children}</StepUpProvider>
            <ReportDialog />
          </TooltipProvider>
        </SessionProvider>
        <ServiceWorker />
        <Toaster
          position="top-center"
          // Below the 56px top bar, so a message never covers its buttons.
          offset={{ top: 66 }}
          mobileOffset={{ top: 66, left: 12, right: 12 }}
          toastOptions={{
            classNames: {
              toast: "!bg-surface !text-ink !border !border-line !shadow-md !rounded-[10px] !font-sans",
              description: "!text-ink-2",
              cancelButton: "!bg-transparent !px-1.5 !text-[12px] !font-normal !text-ink-3 hover:!text-ink hover:!underline", // "Report"
            },
          }}
        />
      </QueryClientProvider>
    </ThemeProvider>
  );
}
