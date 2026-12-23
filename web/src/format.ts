import type { Outcome } from "./types";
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

/** Midnight of a moment's day on the visitor's clock, as a count of days. */
const dayNumber = (moment: Date): number => Date.UTC(moment.getFullYear(), moment.getMonth(), moment.getDate()) / 86_400_000;

/** "2 дні тому", "через 3 години". Days are counted by the calendar: "tomorrow" is the next date, not 24 hours. */
export function relative(iso: string): string {
  const moment = new Date(iso);
  const seconds = (moment.getTime() - Date.now()) / 1000;
  for (const [unit, size] of UNITS) {
    if (Math.abs(seconds) < size) continue;
    const count = unit === "day" ? dayNumber(moment) - dayNumber(new Date()) : Math.round(seconds / size);
    return relativeFormat.format(count, unit);
  }
  return t("just now", "щойно");
}

/** A name as it can be shown: null for none, and for one made only of characters nobody sees. */
export const shownName = (name: string | null | undefined): string | null => (name && !/^[\s\p{Cf}\u115F\u1160\u3164\u2800\uFFA0]*$/u.test(name) ? name : null);

/** "[TAG] Name", or the alliance's number while the game gives no name. */
export const allianceName = (alliance: { tag: string | null; name: string | null; aid: string }): string =>
  `${alliance.tag ? `[${alliance.tag}] ` : ""}${shownName(alliance.name) ?? t(`Alliance ${alliance.aid}`, `Альянс ${alliance.aid}`)}`;

/** A count with its noun: plural(3, ["player", "players"], ["гравець", "гравці", "гравців"]) → "3 players" or "3 гравці". */
export function plural(count: number, en: [string, string], uk: [string, string, string]): string {
  if (LANG === "en") return `${num(count)} ${count === 1 ? en[0] : en[1]}`;
  const rule = pluralRules.select(count);
  return `${num(count)} ${rule === "one" ? uk[0] : rule === "few" ? uk[1] : uk[2]}`;
}

const ENDINGS: Partial<Record<Intl.LDMLPluralRule, string>> = { one: "st", two: "nd", few: "rd" };
const ordinals = new Intl.PluralRules("en", { type: "ordinal" });

/** "1st", "2nd", "3rd", "11th": for the English texts only. */
export const ordinal = (place: number): string => `${num(place)}${ENDINGS[ordinals.select(place)] ?? "th"}`;

export function percent(part: number, whole: number): string {
  if (whole === 0) return "0%";
  return `${Math.round((part / whole) * 100)}%`;
}

/** A person's own limit, reached or passed: how many they have and how many to remove before the next one fits. */
export function ownLimitText(owned: number, most: number): string {
  if (owned <= most) return t(`You have ${num(owned)} of ${num(most)} accounts. Remove one to add another.`, `У вас ${num(owned)} з ${num(most)} акаунтів. Щоб додати новий, вилучіть один.`);
  const have = plural(owned, ["account", "accounts"], ["акаунт", "акаунти", "акаунтів"]);
  const spare = num(owned - most + 1);
  return t(`You have ${have}; the limit is ${num(most)}. Remove at least ${spare} to add another.`, `У вас ${have}, ліміт ${num(most)}. Щоб додати новий, вилучіть щонайменше ${spare}.`);
}

/**
 * Why a redemption did not go through, grouped the way the bot groups its answers
 * (services/gift_redemption_service.py):
 * - already: the player had the code before. Not a failure: they have the reward.
 * - account: the Governor ID or its kingdom is wrong. Someone has to fix the account.
 * - requirement: the account does not qualify for this code (Town Center, spending, VIP).
 * - code: the code no longer works, for anyone.
 * - temporary: the game or the network was busy; the bot tries again later.
 * - other: the game refused the bot's request for its own reasons.
 */
export type ErrorGroup = "already" | "account" | "requirement" | "code" | "temporary" | "other";

const ERROR_NOTES: Record<string, [ErrorGroup, string]> = {
  ALREADY_REDEEMED: ["already", t("already had it", "вже мав")],
  ALREADY_REDEEMED_BY_API: ["already", t("already had it (taken in the game)", "вже мав (отримано в грі)")],

  INVALID_ID: ["account", t("not a valid Governor ID", "недійсний ID правителя")],
  INVALID_USER_ID: ["account", t("no such Governor ID in the game", "у грі немає такого ID правителя")],
  INVALID_PLAYER_ID: ["account", t("no such Governor ID in the game", "у грі немає такого ID правителя")],
  "40004": ["account", t("no such Governor ID in the game", "у грі немає такого ID правителя")],
  KINGDOM_MISMATCH: ["account", t("the kingdom doesn't match the account", "королівство не збігається з акаунтом")],
  MISSING_KINGDOM: ["account", t("the account's kingdom is unknown", "невідоме королівство акаунта")],
  PLAYER_LOOKUP_FAILED: ["account", t("the game couldn't find this account", "гра не знайшла цей акаунт")],

  CASTLE_LEVEL_TOO_LOW: ["requirement", t("Town Center too low for this code", "Ратуша замала для цього коду")],
  SPEND_REQUIREMENT_NOT_MET: ["requirement", t("spend requirement not met", "не виконано умову витрат")],
  VIP_REQUIREMENT_NOT_MET: ["requirement", t("VIP level too low for this code", "замалий рівень VIP для цього коду")],

  GIFT_CODE_EXPIRED: ["code", t("the code has expired", "термін дії коду минув")],
  "40007": ["code", t("the code has expired", "термін дії коду минув")],
  GIFT_CODE_NOT_FOUND: ["code", t("the game doesn't know this code", "гра не знає цього коду")],
  "40014": ["code", t("the game doesn't know this code", "гра не знає цього коду")],
  GIFT_CODE_CLAIM_LIMIT_REACHED: ["code", t("the code is used up", "код вичерпано")],
  SKIPPED_GLOBAL_CODE_ERROR: ["code", t("skipped: the code no longer works", "пропущено: код більше не діє")],

  TIMEOUT_RETRY: ["temporary", t("game server busy", "сервер гри перевантажений")],
  RATE_LIMITED: ["temporary", t("too many requests", "забагато запитів")],
  "40019": ["temporary", t("too many requests", "забагато запитів")],
  "429": ["temporary", t("too many requests", "забагато запитів")],
  NETWORK_ERROR: ["temporary", t("network error", "помилка мережі")],
  PROXY_ERROR: ["temporary", t("connection error", "помилка з'єднання")],
  GATEWAY_ERROR: ["temporary", t("game server unreachable", "сервер гри недоступний")],
  MAX_RETRIES_EXCEEDED: ["temporary", t("the game server didn't answer", "сервер гри не відповів")],
  HTTP_ERROR: ["temporary", t("game server error", "помилка сервера гри")],
  "500": ["temporary", t("game server error", "помилка сервера гри")],
  "502": ["temporary", t("game server error", "помилка сервера гри")],
  "503": ["temporary", t("game server error", "помилка сервера гри")],
  "504": ["temporary", t("game server error", "помилка сервера гри")],
  API_ERROR: ["temporary", t("unreadable answer from the game", "незрозуміла відповідь гри")],
  UNEXPECTED_ERROR: ["temporary", t("unexpected error", "неочікувана помилка")],
  UNKNOWN_ERROR: ["temporary", t("unexpected error", "неочікувана помилка")],
  PLAYER_LOOKUP_UNAVAILABLE: ["temporary", t("account lookup unavailable", "пошук акаунта недоступний")],
  KINGDOM_REFRESH_UNAVAILABLE: ["temporary", t("couldn't check the account's kingdom", "не вдалося перевірити королівство акаунта")],

  SIGN_ERROR: ["other", t("the game refused the bot's request", "гра відхилила запит бота")],
  SESSION_REJECTED: ["other", t("the game refused the bot's session", "гра відхилила сесію бота")],
  API_REJECTED: ["other", t("refused by the game", "відхилено грою")],
  VALIDATION_ERROR: ["other", t("validation error", "помилка перевірки")],
  MISSING_API_KEY: ["other", t("account lookup is not set up", "пошук акаунтів не налаштовано")],
};

/** A redemption error code in words; undefined for a code the bot never explains. */
export const errorNote = (code: string | null): string | undefined => (code ? ERROR_NOTES[code]?.[1] : undefined);

/** Which kind of answer an error code is; "other" for one the bot does not know. */
export const errorGroup = (code: string | null): ErrorGroup => (code ? ERROR_NOTES[code]?.[0] : undefined) ?? "other";

/** A reason for a list or a filter: its words, or the bare code with a word around it. */
export const errorLabel = (code: string | null): string =>
  errorNote(code) ?? (code ? t(`error ${code}`, `помилка ${code}`) : t("no error code", "без коду помилки"));

/**
 * What the game said, word for word, for the one kind of failure whose reason above says too
 * little ("refused by the game", "error 40099"). Every other answer is already in our words, in
 * the page's language; the stored text would only repeat it in English.
 */
export const gameAnswer = (attempt: { outcome: Outcome; errorCode: string | null; message: string | null }): string | null =>
  attempt.outcome === "failed" && errorGroup(attempt.errorCode) === "other" ? attempt.message : null;

/**
 * The groups in the order a breakdown lists them, most actionable first, with their names. A
 * `hint` says what to do or what happens next; a group whose reasons say it all has none.
 */
export const ERROR_GROUPS: { group: ErrorGroup; label: string; hint?: string }[] = [
  {
    group: "account",
    label: t("Account problem", "Проблема з акаунтом"),
    hint: t("Check the Governor ID and kingdom in the account's details.", "Перевірте ID правителя і королівство в деталях акаунта."),
  },
  {
    group: "requirement",
    label: t("Not eligible", "Не відповідає умовам"),
  },
  {
    group: "code",
    label: t("Code no longer works", "Код більше не діє"),
  },
  {
    group: "temporary",
    label: t("Temporary", "Тимчасово"),
    hint: t("The bot tries again on its next run.", "Бот спробує ще раз під час наступного запуску."),
  },
  {
    group: "other",
    label: t("Other", "Інше"),
    hint: t("The bot owners can look into it.", "Це можуть перевірити власники бота."),
  },
  {
    group: "already",
    label: t("Already had it", "Вже мали"),
    hint: t("The player took the code before: they have the reward.", "Гравець отримав код раніше: нагорода в нього є."),
  },
];

/** Accounts that have the reward: redeemed now or had it already. What a success rate counts, as the bot's cards do. */
export const done = (counts: { ok: number; already?: number }): number => counts.ok + (counts.already ?? 0);

/** A code's results in words, for a phone: it has no room for the bar, and nowhere to explain its colours. */
export const reach = (code: { ok: number; already?: number; failed: number; players: number }): string =>
  code.failed > 0
    ? t(`${num(done(code))} have it, ${num(code.failed)} don't`, `${num(done(code))} мають, ${num(code.failed)} ні`)
    : code.players === 1
      ? t("1 account has it", "1 акаунт має")
      : t(`all ${num(code.players)} have it`, `усі ${num(code.players)} мають`);

/** A server by its kingdom, for a server whose Discord name the bot has not saved. */
export function serverName(kingdomId: number | null): string {
  return kingdomId == null ? t("Server without a kingdom", "Сервер без королівства") : t(`Kingdom ${kingdomId}`, `Королівство ${kingdomId}`);
}

/** A server by its Discord name, else by its kingdom. */
export function serverTitle(guild: { name: string | null; kingdomId: number | null }): string {
  return shownName(guild.name) ?? serverName(guild.kingdomId);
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
export function townCenter(stored: number | string): string {
  // An account keeps it as text: a number past 30, or already a name.
  const level = Number(stored);
  if (!Number.isInteger(level)) return String(stored);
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

// --- clocks ---------------------------------------------------------------------------
// Codes and the redemption log show times on the visitor's clock (dateTime). The calendar,
// KvK and reminders use the server's clock (onClock): name it where a time is shown.

const zoneNameFormats = new Map<string, Intl.DateTimeFormat>();

/** A time zone's short name at a moment, as the visitor's language writes it: "UTC", "GMT+2", "CET". */
export function zoneLabel(zone: string, at: string | Date = new Date()): string {
  if (zone === "UTC" || zone === "Etc/UTC") return "UTC";
  let format = zoneNameFormats.get(zone);
  if (!format) {
    try {
      format = new Intl.DateTimeFormat(LOCALE, { timeZone: zone, timeZoneName: "short" });
    } catch {
      return "UTC";
    }
    zoneNameFormats.set(zone, format);
  }
  const moment = typeof at === "string" ? new Date(at) : at;
  return format.formatToParts(moment).find((part) => part.type === "timeZoneName")?.value ?? zone;
}

/** The visitor's own time zone, as the browser names it ("Europe/Kyiv"). */
export function visitorZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  } catch {
    return "UTC";
  }
}

/** Whether a server's clock reads differently from the visitor's at a moment (another offset). */
export function clockDiffers(zone: string, at: string | Date = new Date()): boolean {
  const moment = typeof at === "string" ? new Date(at) : at;
  return onClock(moment.toISOString(), zone) !== onClock(moment.toISOString(), visitorZone());
}

/** "(14:00 your time)" when the visitor's clock reads differently from the server's; "" when it doesn't. */
export function yourTime(iso: string, zone: string): string {
  if (!clockDiffers(zone, iso)) return "";
  const own = onClock(iso, visitorZone(), false);
  return t(`(${own} your time)`, `(${own} за вашим часом)`);
}

const dayFormats = new Map<string, Intl.DateTimeFormat>();

/** The YYYY-MM-DD date of a moment on a server's clock. An unknown zone is read as UTC. */
export function clockDay(iso: string, zone: string): string {
  let format = dayFormats.get(zone);
  if (!format) {
    const options: Intl.DateTimeFormatOptions = { year: "numeric", month: "2-digit", day: "2-digit" };
    try {
      format = new Intl.DateTimeFormat("en-CA", { ...options, timeZone: zone });
    } catch {
      format = new Intl.DateTimeFormat("en-CA", { ...options, timeZone: "UTC" });
    }
    dayFormats.set(zone, format);
  }
  return format.format(new Date(iso));
}

/**
 * Whether a moment falls on a game day (YYYY-MM-DD, UTC) on the server's clock too. The
 * calendar groups events by game day; when this is false the hour alone would put the
 * event on the wrong weekday, so show it with its day: onClock(iso, zone, true).
 */
export const sameClockDay = (iso: string, gameDay: string, zone: string): boolean => clockDay(iso, zone) === gameDay;

const visitorTimeFormat = new Intl.DateTimeFormat(LOCALE, {
  day: "numeric",
  month: "short",
  year: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  timeZoneName: "short",
});

/** A moment on the visitor's clock with its zone named: "13 Dec 2026, 14:00 GMT+2". For a time that gets quoted or screenshotted. */
export const dateTimeZoned = (iso: string): string => withoutYearMark(visitorTimeFormat.format(new Date(iso)));

const GAME_CLOCK = /^(\d{1,2}):(\d{2})$/;
const GAME_DATE = /^(\d{4})-(\d{2})-(\d{2})[ T](\d{1,2}):(\d{2})$/;

/**
 * The moment a Bear Trap time typed in game time (UTC) stands for, as the bot reads it
 * (services/calendar_ping_service.py: parse_bear_trap_time): "19:30" is the next 19:30 UTC,
 * "2026-12-11 19:30" that moment. Null for an empty or unreadable text; the bot's own
 * answer says what is wrong.
 */
export function gameTime(text: string, now: Date = new Date()): string | null {
  const typed = text.trim();
  const clock = GAME_CLOCK.exec(typed);
  if (clock) {
    const [hour, minute] = [Number(clock[1]), Number(clock[2])];
    if (hour > 23 || minute > 59) return null;
    const start = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate(), hour, minute));
    if (start <= now) start.setUTCDate(start.getUTCDate() + 1);
    return start.toISOString();
  }
  const full = GAME_DATE.exec(typed);
  if (!full) return null;
  const [year, month, day, hour, minute] = full.slice(1).map(Number);
  if (month < 1 || month > 12 || day < 1 || day > 31 || hour > 23 || minute > 59) return null;
  const start = new Date(Date.UTC(year, month - 1, day, hour, minute));
  return start.getUTCDate() === day ? start.toISOString() : null;
}

/**
 * A ranking's score in the page's language, so it reads like the gaps beside it: a Town
 * Center level as the game names it, a score the bot writes whole (stages, prosperity) as a
 * whole number, the rest shortened as the game does (151.2M). A score the bot could not read
 * keeps the bot's text.
 */
export function scoreText(entry: { value: number | null; text: string }, how: { townCenter: boolean; exact: boolean }): string {
  if (entry.value === null) return entry.text;
  if (how.townCenter) return townCenter(entry.value);
  return how.exact ? num(entry.value) : compact(entry.value);
}
