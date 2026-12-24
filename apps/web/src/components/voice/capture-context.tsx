"use client";

import { createContext, useContext } from "react";

export interface CaptureController {
  /** Open the capture composer. `listen` starts recording immediately (push-to-talk). */
  open: (opts?: { listen?: boolean; text?: string }) => void;
  close: () => void;
  isOpen: boolean;
}

export const CaptureContext = createContext<CaptureController>({ open: () => undefined, close: () => undefined, isOpen: false });

export function useCapture(): CaptureController {
  return useContext(CaptureContext);
}
