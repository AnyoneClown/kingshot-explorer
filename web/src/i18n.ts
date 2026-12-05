// Two languages: English unless the visitor picked Ukrainian.
//
// The choice is read once, when the page loads, and changing it reloads the page. So a text
// can be chosen anywhere, constants included, and no component has to listen for a change.
// Both versions of a text are written where it is used: t("Players", "Гравці").

export type Lang = "en" | "uk";

const KEY = "kingshot-web-lang";

function stored(): Lang {
  try {
    return localStorage.getItem(KEY) === "uk" ? "uk" : "en";
  } catch {
    return "en";
  }
}

export const LANG: Lang = stored();

/** For dates and numbers. British English: day before month, 24-hour clock. */
export const LOCALE = LANG === "uk" ? "uk-UA" : "en-GB";

export const t = (en: string, uk: string): string => (LANG === "uk" ? uk : en);

export const OTHER_LANG: Lang = LANG === "uk" ? "en" : "uk";

/** Remembers the other language and loads the page again in it. */
export function switchLanguage(): void {
  try {
    localStorage.setItem(KEY, OTHER_LANG);
  } catch {
    // Private mode: the choice cannot be remembered, so nothing would change.
    return;
  }
  window.location.reload();
}
