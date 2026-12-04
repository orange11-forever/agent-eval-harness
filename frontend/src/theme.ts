import { useEffect, useState } from "react";

export type Theme = "light" | "dark";

const STORAGE_KEY = "eval-harness-theme";
const listeners = new Set<() => void>();

export function getTheme(): Theme {
  if (typeof document === "undefined") return "light";
  return document.documentElement.dataset.theme === "dark" ? "dark" : "light";
}

export function setTheme(next: Theme) {
  document.documentElement.dataset.theme = next;
  try {
    localStorage.setItem(STORAGE_KEY, next);
  } catch {
    // Ignore storage errors in restricted contexts.
  }
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute("content", next === "dark" ? "#09090b" : "#fafafa");
  listeners.forEach(notify => notify());
}

export function useTheme() {
  const [theme, setLocal] = useState<Theme>(getTheme);
  useEffect(() => {
    const sync = () => setLocal(getTheme());
    listeners.add(sync);
    return () => { listeners.delete(sync); };
  }, []);
  return {
    theme,
    toggle: () => setTheme(getTheme() === "dark" ? "light" : "dark"),
  };
}
