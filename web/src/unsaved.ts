// Changes typed into a form and not saved yet: the site asks before throwing them away.
//
// A page says it has some with useUnsavedChanges(dirty). Then three ways of leaving ask first:
// a link or a server switch inside the site (one router blocker, in <UnsavedChangesGuard>),
// switching the language (it reloads the page) and closing or reloading the tab (the browser
// asks in its own words). Moving inside the same page (a drawer, a filter) does not ask: the
// form stays on screen.
//
// The router lets only one blocker be active at a time, so the pages don't each make one: they
// only mark themselves here, and the guard, mounted once at the root, blocks for all of them.
import { useEffect, useId } from "react";
import { type BlockerFunction, useBlocker } from "react-router";

import { askBeforeSwitching, t } from "./i18n";
import { sectionOf } from "./me";

/** The pages (one id per hook) that hold unsaved changes right now. */
const dirty = new Set<string>();
/** The visitor already said to leave: the reload or sign-out that follows doesn't ask again. */
let leaving = false;

export const hasUnsavedChanges = (): boolean => dirty.size > 0;

/**
 * Asks whether to leave when a page holds unsaved changes; true without asking when none does.
 * A yes also lets the page go without the browser's own question (for a reload that follows).
 */
export function confirmLeaving(): boolean {
  if (dirty.size === 0 || leaving) return true;
  const yes = window.confirm(t("Your changes are not saved yet. Leave without saving them?", "Зміни ще не збережено. Піти, не зберігши їх?"));
  if (yes) {
    leaving = true;
    // In case the page stays after all (the reload was cancelled, private mode): ask next time.
    setTimeout(() => {
      leaving = false;
    }, 2000);
  }
  return yes;
}

askBeforeSwitching(confirmLeaving);

function onBeforeUnload(event: BeforeUnloadEvent): void {
  if (dirty.size === 0 || leaving) return;
  // The browser shows its own question; neither the text nor the look can be chosen.
  event.preventDefault();
  event.returnValue = "";
}

/**
 * Marks the page as holding unsaved changes while `dirty` is true: leaving it then asks first.
 * Call it in the page (or form) that owns the changes; it stops asking when that unmounts.
 */
export function useUnsavedChanges(isDirty: boolean): void {
  const id = useId();
  useEffect(() => {
    if (!isDirty) return;
    dirty.add(id);
    if (dirty.size === 1) window.addEventListener("beforeunload", onBeforeUnload);
    return () => {
      dirty.delete(id);
      if (dirty.size === 0) window.removeEventListener("beforeunload", onBeforeUnload);
    };
  }, [id, isDirty]);
}

/** A move to another page (not a drawer or a filter of the same one) while changes are unsaved. */
const shouldBlock: BlockerFunction = ({ currentLocation, nextLocation }) =>
  dirty.size > 0 && !leaving && sectionOf(currentLocation.pathname) !== sectionOf(nextLocation.pathname);

/** The one router blocker for every page with unsaved changes. Mounted once, at the root. */
export function UnsavedChangesGuard(): null {
  const blocker = useBlocker(shouldBlock);
  useEffect(() => {
    if (blocker.state !== "blocked") return;
    if (confirmLeaving()) blocker.proceed();
    else blocker.reset();
  }, [blocker]);
  return null;
}
