// Two languages: English, or Ukrainian for a visitor whose browser asks for it or who picked it.
//
// The choice is read once, when the page loads, and changing it reloads the page. So a text
// can be chosen anywhere, constants included, and no component has to listen for a change.
// Both versions of a text are written where it is used: t("Players", "Гравці").

export type Lang = "en" | "uk";

const KEY = "kingshot-web-lang";

/** Ukrainian when the browser lists it among the languages it prefers (any of them, not only the first). */
function browserPrefersUkrainian(): boolean {
  if (typeof navigator === "undefined") return false;
  const languages = navigator.languages?.length ? navigator.languages : [navigator.language ?? ""];
  return languages.some((language) => language.toLowerCase().startsWith("uk"));
}

// A choice made with the switch wins; without one the browser's languages decide. Russian is
// left to English on purpose: the site is written in English and Ukrainian only.
function stored(): Lang {
  try {
    const value = localStorage.getItem(KEY);
    if (value === "uk" || value === "en") return value;
  } catch {
    // Private mode: nothing stored, so the browser decides.
  }
  return browserPrefersUkrainian() ? "uk" : "en";
}

export const LANG: Lang = stored();

/** For dates and numbers. British English: day before month, 24-hour clock. */
export const LOCALE = LANG === "uk" ? "uk-UA" : "en-GB";

export const t = (en: string, uk: string): string => (LANG === "uk" ? uk : en);

export const OTHER_LANG: Lang = LANG === "uk" ? "en" : "uk";

// Switching reloads the page, which throws away a form being filled in. unsaved.ts sets this
// to ask first (it is set from there, not imported here: that module needs the texts of this one).
let mayLeave: () => boolean = () => true;

/** Sets what is asked before the page reloads in the other language; false keeps the page. */
export function askBeforeSwitching(ask: () => boolean): void {
  mayLeave = ask;
}

/** Remembers the other language and loads the page again in it. */
export function switchLanguage(): void {
  if (!mayLeave()) return;
  try {
    localStorage.setItem(KEY, OTHER_LANG);
  } catch {
    // Private mode: the choice cannot be remembered, so nothing would change.
    return;
  }
  window.location.reload();
}
