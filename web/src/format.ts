import { LANG, LOCALE, t } from "./i18n";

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
const pluralRules = new Intl.PluralRules("uk-UA");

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
  return t("just now", "щойно");
}

/** A count with its noun: plural(3, ["player", "players"], ["гравець", "гравці", "гравців"]) → "3 players" or "3 гравці". */
export function plural(count: number, en: [string, string], uk: [string, string, string]): string {
  if (LANG === "en") return `${num(count)} ${count === 1 ? en[0] : en[1]}`;
  const rule = pluralRules.select(count);
  return `${num(count)} ${rule === "one" ? uk[0] : rule === "few" ? uk[1] : uk[2]}`;
}

export function percent(part: number, whole: number): string {
  if (whole === 0) return "0%";
  return `${Math.round((part / whole) * 100)}%`;
}

/** Explanations of the redemption error codes seen most often. */
const ERROR_NOTES: Record<string, string> = {
  ALREADY_REDEEMED: t("already redeemed", "вже активовано"),
  ALREADY_REDEEMED_BY_API: t("redeemed earlier", "вже активовано раніше"),
  SPEND_REQUIREMENT_NOT_MET: t("spend requirement not met", "не виконано умову витрат"),
  KINGDOM_MISMATCH: t("code is not for this kingdom", "код не для цього королівства"),
  NETWORK_ERROR: t("network error", "помилка мережі"),
  TIMEOUT_RETRY: t("timed out, will retry", "тайм-аут, буде повтор"),
  VALIDATION_ERROR: t("validation error", "помилка перевірки"),
  "429": t("too many requests", "забагато запитів"),
};

export const errorNote = (code: string | null): string | undefined => (code ? ERROR_NOTES[code] : undefined);

/** A server by its kingdom, for a server whose Discord name the bot has not saved. */
export function serverName(kingdomId: number | null): string {
  return kingdomId == null ? t("Server without a kingdom", "Сервер без королівства") : t(`Kingdom ${kingdomId}`, `Королівство ${kingdomId}`);
}

/** A server by its Discord name, else by its kingdom. */
export function serverTitle(guild: { name: string | null; kingdomId: number | null }): string {
  return guild.name ?? serverName(guild.kingdomId);
}

/** A channel as Discord shows it: "#name" for text channels. */
export function channelLabel(name: string, kind = "text"): string {
  return ["voice", "stage_voice", "category"].includes(kind) ? name : `#${name}`;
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
  return /^[a-z]/.test(name) ? `/${name}` : `${name} (${t("message menu", "меню повідомлення")})`;
}

/**
 * A message as Discord shows it: a timestamp tag (`<t:1765000000:R>`, which event pings
 * carry) becomes the time it stands for. Everything else stays as stored.
 */
export function messageText(message: string): string {
  return message.replace(/<t:(\d{1,12})(?::([tTdDfFR]))?>/g, (_, seconds: string, style?: string) => {
    const iso = new Date(Number(seconds) * 1000).toISOString();
    return style === "R" ? relative(iso) : dateTime(iso);
  });
}

// As the game and the bot's cards write it (K, M, B), in both languages.
const compactFormat = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 2 });

/** A large number as the game shows it: "772.55M", "1.2K". */
export const compact = (value: number): string => compactFormat.format(value);

/** A signed change: "+12.5M", "−3K". */
export const change = (value: number): string => (value > 0 ? `+${compact(value)}` : value < 0 ? `−${compact(-value)}` : compact(0));

/** A Town Center level as the game names it: 28, 30-2, TG3, TG3-4 (services/leaderboard_service.py). */
export function townCenter(level: number): string {
  if (level <= 30) return String(level);
  const truegold = Math.floor((level - 30) / 5);
  const step = (level - 30) % 5;
  const base = truegold ? `TG${truegold}` : "30";
  return step ? `${base}-${step}` : base;
}

const clockFormats = new Map<string, Intl.DateTimeFormat>();

/** A moment on a server's clock: "Mon 8 Dec, 14:00", or only "14:00". An unknown zone is read as UTC. */
export function onClock(iso: string, zone: string, withDay = true): string {
  const key = `${zone}|${withDay}`;
  let format = clockFormats.get(key);
  if (!format) {
    const options: Intl.DateTimeFormatOptions = withDay
      ? { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hourCycle: "h23" }
      : { hour: "2-digit", minute: "2-digit", hourCycle: "h23" };
    try {
      format = new Intl.DateTimeFormat(LOCALE, { ...options, timeZone: zone });
    } catch {
      format = new Intl.DateTimeFormat(LOCALE, { ...options, timeZone: "UTC" });
    }
    clockFormats.set(key, format);
  }
  return format.format(new Date(iso));
}
