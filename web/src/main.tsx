import "@fontsource-variable/ysabeau-office";
import "./styles.css";

import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { type Location, ScrollRestoration, createBrowserRouter } from "react-router";
import { RouterProvider } from "react-router/dom";

import { App } from "./App";
import { Broken } from "./components/Broken";
import { ToastProvider } from "./components/ui";
import { LANG } from "./i18n";
import { sectionOf } from "./me";
import { siteTitle } from "./pageTitle";
import { applyStoredTheme } from "./theme";
import { UnsavedChangesGuard } from "./unsaved";

applyStoredTheme();
// index.html is written in English; the page may be in Ukrainian.
document.documentElement.lang = LANG;
document.title = siteTitle();

// --- what an on-screen keyboard leaves -------------------------------------------------------
// On an iPhone the keyboard covers the page without changing the window's height, so a dialog
// sized by the window keeps its buttons under it. While it is open the part still seen goes to
// the styles (:root[data-keyboard]). Android's browsers shrink the page themselves (the viewport
// line of index.html). Not while the page is zoomed: then the part seen is the visitor's choice.

const seen = window.visualViewport;
if (seen) {
  const measure = () => {
    const root = document.documentElement;
    const open = seen.scale < 1.01 && seen.height < window.innerHeight - 120;
    root.toggleAttribute("data-keyboard", open);
    if (!open) return;
    root.style.setProperty("--visible-height", `${Math.round(seen.height)}px`);
    root.style.setProperty("--visible-top", `${Math.max(Math.round(seen.offsetTop), 0)}px`);
  };
  seen.addEventListener("resize", measure);
  seen.addEventListener("scroll", measure);
  measure();
}

// --- where the page is scrolled -------------------------------------------------------------
// The window scrolls, not a box inside the page, so without help a new page opens as far down
// as the last one was. <ScrollRestoration> opens a new page at the top and brings Back and
// Forward to where the visitor was. Moving inside a page (opening a row's drawer, a filter, the
// next page of a list) is not a new page: it shares the position of the address it came from,
// so the list doesn't jump to its top. The router keys positions by these names.

const SCROLL_KEYS = "kingshot-web-scroll-keys";
const MOST_SCROLL_KEYS = 200;

function readScrollKeys(): [string, string][] {
  try {
    const value: unknown = JSON.parse(sessionStorage.getItem(SCROLL_KEYS) ?? "[]");
    return Array.isArray(value) ? (value as [string, string][]) : [];
  } catch {
    return [];
  }
}

/** Each history entry's position name: its own, or that of the entry of the same page it followed. */
const scrollKeys = new Map<string, string>(readScrollKeys());
let lastSeen: { name: string; section: string } | null = null;

function scrollKey(location: Location): string {
  const section = sectionOf(location.pathname);
  let name = scrollKeys.get(location.key);
  if (name === undefined) {
    // The router asks for the page being left before the one arriving: `lastSeen` is the former.
    name = lastSeen && lastSeen.section === section ? lastSeen.name : location.key;
    scrollKeys.set(location.key, name);
    while (scrollKeys.size > MOST_SCROLL_KEYS) scrollKeys.delete(scrollKeys.keys().next().value as string);
    try {
      sessionStorage.setItem(SCROLL_KEYS, JSON.stringify([...scrollKeys]));
    } catch {
      // Private mode: positions are kept for as long as the page stays loaded.
    }
  }
  lastSeen = { name, section };
  return name;
}

// A data router (not <BrowserRouter>) for what only it offers: asking before unsaved changes
// are thrown away (useBlocker in unsaved.ts) and the scroll positions above. The site's own
// routes stay a <Routes> tree in App, under this one route that matches every address.
function Root() {
  return (
    <ToastProvider>
      <App />
      <ScrollRestoration getKey={scrollKey} />
      <UnsavedChangesGuard />
    </ToastProvider>
  );
}

const router = createBrowserRouter([{ path: "*", element: <Root />, errorElement: <Broken /> }]);

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <RouterProvider router={router} />
  </StrictMode>,
);
