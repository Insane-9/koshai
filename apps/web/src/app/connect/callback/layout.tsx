import type { Metadata } from "next";
import type { ReactNode } from "react";

export const metadata: Metadata = { title: "Connecting", referrer: "no-referrer" };

export default function CallbackLayout({ children }: { children: ReactNode }) {
  return children;
}
