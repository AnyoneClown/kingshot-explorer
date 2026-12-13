// The theme follows the system until the visitor picks the other one; the choice is remembered.
// Picking the theme the system has anyway forgets the choice, so two presses lead back to
// following the system (and its changes, like a phone's evening switch).
//
// public/theme.js applies a remembered choice before the page is painted; this module keeps
// it up to date afterwards. Both use the same storage key and the same colours.
import { useSyncExternalStore } from "react";

export type Theme = "light" | "dark";

const KEY = "kingshot-web-theme";
/** The top of the sky (--sky-top in styles.css): the colour of a phone browser's own bar. */
const BAR_COLOUR: Record<Theme, string> = { light: "#b4cee5", dark: "#081120" };

const darkSystem = (): MediaQueryList => matchMedia("(prefers-color-scheme: dark)");
const systemTheme = (): Theme => (darkSystem().matches ? "dark" : "light");

function stored(): Theme | null {
  try {
    const value = localStorage.getItem(KEY);
    return value === "light" || value === "dark" ? value : null;
  } catch {
    return null;
  }
}

/** The bar colour of the browser: the system's choice per scheme, or the visitor's for both. */
function paintBrowserBar(chosen: Theme | null): void {
  for (const meta of document.querySelectorAll<HTMLMetaElement>('meta[name="theme-color"]')) {
    const scheme: Theme = meta.media.includes("dark") ? "dark" : "light";
    meta.content = BAR_COLOUR[chosen ?? scheme];
  }
}

export function currentTheme(): Theme {
  return stored() ?? systemTheme();
}

export function applyStoredTheme(): void {
  const theme = stored();
  if (theme) document.documentElement.dataset.theme = theme;
  paintBrowserBar(theme);
}

const listeners = new Set<() => void>();

export function setTheme(theme: Theme): void {
  // The system's own theme needs no choice: following it again is the way back.
  const chosen = theme === systemTheme() ? null : theme;
  if (chosen) document.documentElement.dataset.theme = chosen;
  else delete document.documentElement.dataset.theme;
  paintBrowserBar(chosen);
  try {
    if (chosen) localStorage.setItem(KEY, chosen);
    else localStorage.removeItem(KEY);
  } catch {
    // Private mode: the choice lasts for this visit (the attribute above holds it).
  }
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  const system = darkSystem();
  system.addEventListener("change", listener);
  return () => {
    listeners.delete(listener);
    system.removeEventListener("change", listener);
  };
}

/** The theme on screen now, following both the visitor's choice and the system's changes. */
export function useTheme(): Theme {
  return useSyncExternalStore(subscribe, () => (document.documentElement.dataset.theme as Theme | undefined) ?? systemTheme());
}
