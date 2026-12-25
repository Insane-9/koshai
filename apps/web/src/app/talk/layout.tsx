import type { Metadata } from "next";
import type { ReactNode } from "react";

export const metadata: Metadata = {
  title: "About your payment",
  robots: { index: false, follow: false },
  referrer: "no-referrer",
};

export default function TalkLayout({ children }: { children: ReactNode }) {
  return children;
}
