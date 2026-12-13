// The browser tab's title: which page, of which server, so tabs, history and screen readers can
// tell pages apart ("Players · Kingdom 812 · FKA").
//
// The frame (Shell) names the section and the server by itself. A page or a drawer may put a
// name in front with usePageTitle ("Arthur · Players · Kingdom 812 · FKA"); the innermost one
// that is mounted wins, and leaving it gives the title back.
import { useEffect, useId } from "react";

import { t } from "./i18n";

const BRAND = "FKA";
const SEPARATOR = " · ";

/** The title of a page outside the frame (the sign-in page) and of the site in search results. */
export const siteTitle = (): string => t("FKA — KingShot gift codes", "FKA — подарункові коди KingShot");

/** What the frame says: the section and the server, either may be missing. */
let frame: string[] = [];
/** What pages put in front, in the order they were mounted. */
const named: { id: string; title: string }[] = [];

function write(): void {
  const parts = [named[named.length - 1]?.title, ...frame].filter((part): part is string => Boolean(part));
  document.title = parts.length === 0 ? siteTitle() : [...parts, BRAND].join(SEPARATOR);
}

/** The frame's part: the section and the server it shows. Only the frame calls it. */
export function useFrameTitle(section: string | null, server: string | null): void {
  useEffect(() => {
    frame = [section, server].filter((part): part is string => Boolean(part));
    write();
    return () => {
      frame = [];
      write();
    };
  }, [section, server]);
}

/**
 * Puts a name in front of the section in the tab's title while the component is mounted: the
 * player or code a drawer shows, or the page itself outside the frame. Null or empty (still
 * loading) leaves the title as it is.
 */
export function usePageTitle(title: string | null | undefined): void {
  const id = useId();
  useEffect(() => {
    if (!title) return;
    named.push({ id, title });
    write();
    return () => {
      const at = named.findIndex((entry) => entry.id === id);
      if (at >= 0) named.splice(at, 1);
      write();
    };
  }, [id, title]);
}
