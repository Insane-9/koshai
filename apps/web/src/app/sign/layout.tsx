import type { Metadata } from "next";
import type { ReactNode } from "react";

export const metadata: Metadata = {
  title: "Sign a document",
  robots: { index: false, follow: false },
  referrer: "no-referrer",
};

export default function SignLayout({ children }: { children: ReactNode }) {
  return children;
}
