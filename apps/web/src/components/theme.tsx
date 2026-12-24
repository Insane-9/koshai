"use client";

import { createContext, useContext, useEffect, useMemo, type ReactNode } from "react";
import { useMediaQuery, useStored } from "@/lib/use-stored";

type Theme = "light" | "dark" | "system";
interface ThemeContextValue {
  theme: Theme;
  resolved: "light" | "dark";
  setTheme: (theme: Theme) => void;
}
const ThemeContext = createContext<ThemeContextValue | null>(null);
const KEY = "koshai.theme"; // a display preference, not sensitive

export function ThemeProvider({ children }: { children: ReactNode }) {
  const [stored, setStored] = useStored(KEY, "system");
  const systemDark = useMediaQuery("(prefers-color-scheme: dark)");
  const theme: Theme = stored === "light" || stored === "dark" ? stored : "system";
  const resolved: "light" | "dark" = theme === "system" ? (systemDark ? "dark" : "light") : theme;

  // Reflect the theme onto the document (an external system): class for CSS, meta for the browser chrome.
  useEffect(() => {
    document.documentElement.classList.toggle("dark", resolved === "dark");
    document.querySelector('meta[name="theme-color"]')?.setAttribute("content", resolved === "dark" ? "#0d0c0a" : "#f7f5f0");
  }, [resolved]);

  const value = useMemo<ThemeContextValue>(() => ({ theme, resolved, setTheme: setStored }), [theme, resolved, setStored]);
  return <ThemeContext.Provider value={value}>{children}</ThemeContext.Provider>;
}

export function useTheme(): ThemeContextValue {
  const ctx = useContext(ThemeContext);
  if (!ctx) throw new Error("useTheme must be used inside <ThemeProvider>");
  return ctx;
}

/** Inline, nonce'd script: sets the theme class before first paint so there is no flash. */
export const themeBootScript = `(function(){try{var t=localStorage.getItem("${KEY}")||"system";var d=t==="dark"||(t==="system"&&matchMedia("(prefers-color-scheme: dark)").matches);if(d)document.documentElement.classList.add("dark")}catch(e){}})()`;
