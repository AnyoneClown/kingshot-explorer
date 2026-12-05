const LOCALE = "uk-UA";

const numberFormat = new Intl.NumberFormat(LOCALE);
const dateTimeFormat = new Intl.DateTimeFormat(LOCALE, {
  day: "numeric",
  month: "short",
  year: "numeric",
  hour: "2-digit",
  minute: "2-digit",
});
const dateFormat = new Intl.DateTimeFormat(LOCALE, { day: "numeric", month: "short", year: "numeric" });
const shortDayFormat = new Intl.DateTimeFormat(LOCALE, { day: "numeric", month: "short", timeZone: "UTC" });
const longDayFormat = new Intl.DateTimeFormat(LOCALE, {
  weekday: "long",
  day: "numeric",
  month: "long",
  timeZone: "UTC",
});
const relativeFormat = new Intl.RelativeTimeFormat(LOCALE, { numeric: "auto" });
const pluralRules = new Intl.PluralRules(LOCALE);

export const num = (value: number): string => numberFormat.format(value);

// Ukrainian dates end the year with " р."; in a table that is noise.
const withoutYearMark = (text: string): string => text.replace(" р.", "");

export const dateTime = (iso: string): string => withoutYearMark(dateTimeFormat.format(new Date(iso)));

export const date = (iso: string): string => withoutYearMark(dateFormat.format(new Date(iso)));

/** A YYYY-MM-DD day (UTC) as "3 груд." */
export const shortDay = (day: string): string => shortDayFormat.format(new Date(`${day}T00:00:00Z`));

/** A YYYY-MM-DD day (UTC) as "четвер, 3 грудня" */
export const longDay = (day: string): string => longDayFormat.format(new Date(`${day}T00:00:00Z`));

const UNITS: [Intl.RelativeTimeFormatUnit, number][] = [
  ["year", 365 * 24 * 3600],
  ["month", 30 * 24 * 3600],
  ["day", 24 * 3600],
  ["hour", 3600],
  ["minute", 60],
];

/** "2 дні тому", "через 3 години". */
export function relative(iso: string): string {
  const seconds = (new Date(iso).getTime() - Date.now()) / 1000;
  for (const [unit, size] of UNITS) {
    if (Math.abs(seconds) >= size) return relativeFormat.format(Math.round(seconds / size), unit);
  }
  return "щойно";
}

/** Ukrainian plural: plural(3, "гравець", "гравці", "гравців") → "3 гравці". */
export function plural(count: number, one: string, few: string, many: string): string {
  const rule = pluralRules.select(count);
  const word = rule === "one" ? one : rule === "few" ? few : many;
  return `${num(count)} ${word}`;
}

export function percent(part: number, whole: number): string {
  if (whole === 0) return "0%";
  return `${Math.round((part / whole) * 100)}%`;
}

/** Explanations of the redemption error codes seen most often. */
const ERROR_NOTES: Record<string, string> = {
  ALREADY_REDEEMED: "вже активовано",
  ALREADY_REDEEMED_BY_API: "вже активовано раніше",
  SPEND_REQUIREMENT_NOT_MET: "не виконано умову витрат",
  KINGDOM_MISMATCH: "код не для цього королівства",
  NETWORK_ERROR: "помилка мережі",
  TIMEOUT_RETRY: "тайм-аут, буде повтор",
  VALIDATION_ERROR: "помилка перевірки",
  "429": "забагато запитів",
};

export const errorNote = (code: string | null): string | undefined => (code ? ERROR_NOTES[code] : undefined);

/** How the owner recognises a server: by its kingdom, since the database keeps no server names. */
export function serverName(kingdomId: number | null): string {
  return kingdomId == null ? "Сервер без королівства" : `Королівство ${kingdomId}`;
}

/** The last days ending today (UTC), oldest first, as YYYY-MM-DD. */
export function lastDays(count: number): string[] {
  const today = new Date();
  const days: string[] = [];
  for (let back = count - 1; back >= 0; back -= 1) {
    const day = new Date(Date.UTC(today.getUTCFullYear(), today.getUTCMonth(), today.getUTCDate() - back));
    days.push(day.toISOString().slice(0, 10));
  }
  return days;
}

/** Slash commands are stored without the slash; context-menu commands ("Translate") have none. */
export function commandLabel(name: string): string {
  return /^[a-z]/.test(name) ? `/${name}` : `${name} (меню повідомлення)`;
}
