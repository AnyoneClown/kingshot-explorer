// The kingdom calendar in words, for the pages that show it: the Calendar page, the server's
// overview and the event pings.
import type { CalendarEventRow, CalendarStatus } from "../types";
import { plural, relative } from "../format";
import { t } from "../i18n";

export const DAY = 86_400_000;
export const MINUTE = 60_000;

export const startOfDay = (moment: number): number => Math.floor(moment / DAY) * DAY;
export const dayKey = (moment: number): string => new Date(moment).toISOString().slice(0, 10);
export const at = (iso: string): number => Date.parse(iso);
export const isPack = (event: CalendarEventRow): boolean => event.category === "PACK";

/** The game's categories of events, in the order a list of them follows. */
export const CATEGORIES: Record<string, string> = {
  WAR: t("War", "Війна"),
  ALLIANCE: t("Alliance", "Альянс"),
  GROWTH: t("Growth", "Розвиток"),
  DEALS: t("Deals", "Знижки"),
  SPECIAL: t("Other", "Інше"),
  PACK: t("Pack", "Набір"),
};

/** Runs from one daily reset to another (00:00 UTC): its days say it all, no hour needed. */
export const resetToReset = (event: CalendarEventRow): boolean => event.dayOnly || (at(event.start) % DAY === 0 && at(event.end) % DAY === 0);

/** A time span as a countdown reads it: "4 days", "1 day 21 h", "5 h 12 min", "12 min". */
export function span(ms: number): string {
  const minutes = Math.max(1, Math.round(ms / MINUTE));
  const days = Math.floor(minutes / (24 * 60));
  const hours = Math.floor((minutes % (24 * 60)) / 60);
  const rest = minutes % 60;
  const dayWords = (count: number) => plural(count, ["day", "days"], ["день", "дні", "днів"]);
  if (days >= 3) return dayWords(days);
  if (days >= 1) return hours ? `${dayWords(days)} ${hours} ${t("h", "год")}` : dayWords(days);
  if (hours >= 1) return rest ? `${hours} ${t("h", "год")} ${rest} ${t("min", "хв")}` : `${hours} ${t("h", "год")}`;
  return `${rest} ${t("min", "хв")}`;
}

// The phases by the names the game's data gives them; one it adds later is shown as it is named there.
const PHASES: Record<string, string> = {
  preparation: t("Preparation", "Підготовка"),
  battle: t("Battle", "Битва"),
  "pre-transfer": t("Pre-transfer", "Перед переселенням"),
  invitational: t("By invitation", "За запрошенням"),
  open: t("Open transfer", "Вільне переселення"),
  countdown: t("Not started yet", "Ще не почалося"),
};

/** The KvK or the transfer: which one, and when its next step comes, in a few words. */
export function milestone(status: CalendarStatus): { kvk: boolean; name: string; counting: boolean; phase: string; when: string | null } {
  const kvk = status.kind === "kvk";
  const title = kvk ? "KvK" : t("Transfer", "Переселення");
  const name = status.number ? `${title} #${status.number}` : title;
  const counting = status.phase === "countdown";
  const phase = PHASES[status.phase] ?? status.phaseName;
  const when = status.target
    ? counting
      ? t(`starts ${relative(status.target)}`, `почнеться ${relative(status.target)}`)
      : kvk && status.phase === "preparation"
        ? t(`battle ${relative(status.target)}`, `битва ${relative(status.target)}`)
        : t(`ends ${relative(status.target)}`, `закінчиться ${relative(status.target)}`)
    : null;
  return { kvk, name, counting, phase, when };
}
