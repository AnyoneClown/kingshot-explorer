// The kingdom's event calendar, as /calendar shows it in Discord: today, the next days, this
// week and next week. Game days start at 00:00 UTC, so the days are UTC days; the times are on
// the server's clock. Read-only, for every member (docs/web.md, "Game data").
import { useMemo, useState } from "react";
import { Link } from "react-router";

import type { CalendarEventRow, CalendarStatus, KingdomCalendar } from "../types";
import { Failure, Loading, Tag } from "../components/bits";
import { Checkbox } from "../components/ui";
import { longDay, onClock, relative } from "../format";
import { GameStatus, NoGameData, NoKingdom, useGameData } from "../game";
import { t } from "../i18n";
import { useScope } from "../me";

type Tab = "today" | "next" | "week" | "next-week";

const TABS: { id: Tab; label: string }[] = [
  { id: "today", label: t("Today", "Сьогодні") },
  { id: "next", label: t("Next days", "Найближчі дні") },
  { id: "week", label: t("This week", "Цей тиждень") },
  { id: "next-week", label: t("Next week", "Наступний тиждень") },
];

const CATEGORIES: Record<string, { label: string; tone?: "good" | "warn" | "bad" | "quiet" }> = {
  WAR: { label: t("War", "Війна"), tone: "bad" },
  ALLIANCE: { label: t("Alliance", "Альянс"), tone: "warn" },
  GROWTH: { label: t("Growth", "Розвиток"), tone: "good" },
  DEALS: { label: t("Deals", "Знижки") },
  SPECIAL: { label: t("Special", "Особливі") },
  PACK: { label: t("Pack", "Набір"), tone: "quiet" },
};

// The event artwork the bot draws on its cards (images/events/<event id>.png), built into the
// site as static files: hashed names, cached for good, no request to the API or the game.
const ART: Record<string, string> = Object.fromEntries(
  Object.entries(import.meta.glob<string>("../../../images/events/*.png", { eager: true, query: "?url", import: "default" })).map(([path, url]) => [
    path.slice(path.lastIndexOf("/") + 1, -".png".length),
    url,
  ]),
);

/** The event's picture on a tile in its category color; a letter when none is bundled. */
function EventArt({ event }: { event: CalendarEventRow }) {
  const tone = CATEGORIES[event.category]?.tone ?? "plain";
  const art = ART[event.key];
  return (
    <span className={`event-art ${tone}`} aria-hidden="true">
      {art ? <img src={art} alt="" loading="lazy" decoding="async" /> : <span className="event-art-letter">{event.title.trim().charAt(0).toUpperCase() || "?"}</span>}
    </span>
  );
}

const DAY = 86_400_000;
const dayOf = (iso: string): string => new Date(iso).toISOString().slice(0, 10);
const startOfDay = (moment: number): number => Math.floor(moment / DAY) * DAY;
/** Monday 00:00 UTC of the week of `moment` (game weeks run Monday to Sunday, UTC). */
const startOfWeek = (moment: number): number => {
  const day = startOfDay(moment);
  const weekday = (new Date(day).getUTCDay() + 6) % 7;
  return day - weekday * DAY;
};

export function CalendarPage() {
  const scope = useScope();
  const { data, error, reload, waitedTooLong } = useGameData<KingdomCalendar>(`${scope.api}/calendar`);
  const [tab, setTab] = useState<Tab>("today");
  const [packs, setPacks] = useState(false);
  const manages = scope.role === "owner" || scope.role === "manager";

  return (
    <main className="page">
      <div className="page-head">
        <div>
          <h1>{t("Event calendar", "Календар подій")}</h1>
          <p>
            {data?.kingdom
              ? t(
                  `The events of kingdom ${data.kingdom} this week and next, from kingshot.net: the same calendar as /calendar in Discord.`,
                  `Події королівства ${data.kingdom} на цей і наступний тиждень із kingshot.net: той самий календар, що й /calendar у Discord.`,
                )
              : t("The events of the server's kingdom, as /calendar shows them in Discord.", "Події королівства сервера, як їх показує /calendar у Discord.")}
          </p>
        </div>
        {manages && data?.kingdom && (
          <Link className="button" to={`${scope.base}/reminders#event-pings`}>
            {t("Event pings", "Сповіщення про події")}
          </Link>
        )}
      </div>
      {error && !data ? (
        <Failure message={error} retry={reload} />
      ) : !data ? (
        <Loading lines={8} />
      ) : !data.kingdom ? (
        <NoKingdom />
      ) : (
        <>
          <GameStatus data={data} waitedTooLong={waitedTooLong} retry={reload} />
          {!data.data ? (
            data.refreshing && !waitedTooLong ? <Loading lines={8} /> : <NoGameData data={data} retry={reload} />
          ) : (
            <Content calendar={data.data} zone={data.timeZone} tab={tab} onTab={setTab} packs={packs} onPacks={setPacks} />
          )}
        </>
      )}
    </main>
  );
}

interface ContentProps {
  calendar: KingdomCalendar;
  zone: string;
  tab: Tab;
  onTab: (tab: Tab) => void;
  packs: boolean;
  onPacks: (packs: boolean) => void;
}

function Content({ calendar, zone, tab, onTab, packs, onPacks }: ContentProps) {
  const now = Date.now();
  const events = useMemo(
    () => calendar.events.filter((event) => packs || event.category !== "PACK").sort((a, b) => a.start.localeCompare(b.start) || a.title.localeCompare(b.title)),
    [calendar.events, packs],
  );

  return (
    <>
      {(calendar.kvk || calendar.transfer) && (
        <dl className="facts">
          {calendar.kvk && <StatusFact status={calendar.kvk} label={t("Kingdom vs Kingdom", "Королівство проти королівства")} zone={zone} />}
          {calendar.transfer && <StatusFact status={calendar.transfer} label={t("Transfer", "Переселення")} zone={zone} />}
        </dl>
      )}
      <p className="zone-note calendar-note">
        {t("Days follow the game and start at 00:00 UTC. Times are on the server's clock:", "Дні йдуть за грою й починаються о 00:00 UTC. Час за годинником сервера:")} <strong>{zone}</strong>.
      </p>
      <div className="toolbar">
        <div className="segmented" role="group" aria-label={t("Which days", "Які дні")}>
          {TABS.map((entry) => (
            <button key={entry.id} type="button" aria-pressed={tab === entry.id} className={tab === entry.id ? "on" : undefined} onClick={() => onTab(entry.id)}>
              {entry.label}
            </button>
          ))}
        </div>
        <span className="spacer" />
        <Checkbox checked={packs} onChange={onPacks} label={t("Show packs", "Показувати набори")} />
      </div>
      {tab === "today" ? (
        <Today events={events} now={now} zone={zone} />
      ) : tab === "next" ? (
        <Days events={events.filter((event) => Date.parse(event.start) >= startOfDay(now) + DAY && Date.parse(event.start) < startOfDay(now) + 4 * DAY)} zone={zone} now={now} empty={t("Nothing starts in the next three days.", "У найближчі три дні нічого не починається.")} />
      ) : (
        <Week events={events} start={startOfWeek(now) + (tab === "next-week" ? 7 * DAY : 0)} zone={zone} now={now} missing={tab === "next-week" && !calendar.includesNextWeek} />
      )}
    </>
  );
}

function StatusFact({ status, label, zone }: { status: CalendarStatus; label: string; zone: string }) {
  return (
    <div className="fact">
      <dt>{label}</dt>
      <dd>
        <span className="figure small">{status.number ? `${status.phaseName} · #${status.number}` : status.phaseName}</span>
        {status.target && (
          <span className="note">
            {status.phase === "countdown" ? t("starts", "початок") : t("this phase ends", "етап закінчиться")} {relative(status.target)} · {onClock(status.target, zone)}
          </span>
        )}
      </dd>
    </div>
  );
}

function Today({ events, now, zone }: { events: CalendarEventRow[]; now: number; zone: string }) {
  const dayStart = startOfDay(now);
  const dayEnd = dayStart + DAY;
  const current = events.filter((event) => Date.parse(event.end) > now);
  const starting = current.filter((event) => Date.parse(event.start) >= dayStart && Date.parse(event.start) < dayEnd);
  const ending = current.filter((event) => Date.parse(event.start) < dayStart && Date.parse(event.end) <= dayEnd);
  const running = current.filter((event) => Date.parse(event.start) < dayStart && Date.parse(event.end) > dayEnd);
  if (starting.length + ending.length + running.length === 0) {
    return <p className="count">{t("Nothing runs today.", "Сьогодні нічого не відбувається.")}</p>;
  }
  return (
    <div className="columns calendar-columns">
      <EventList title={t("Starting today", "Починаються сьогодні")} events={starting} zone={zone} now={now} />
      <EventList title={t("Ending today", "Закінчуються сьогодні")} events={ending} zone={zone} now={now} ends />
      <EventList title={t("Running", "Тривають")} events={running} zone={zone} now={now} ends />
    </div>
  );
}

function Days({ events, zone, now, empty }: { events: CalendarEventRow[]; zone: string; now: number; empty: string }) {
  const byDay = new Map<string, CalendarEventRow[]>();
  for (const event of events) byDay.set(dayOf(event.start), [...(byDay.get(dayOf(event.start)) ?? []), event]);
  if (byDay.size === 0) return <p className="count">{empty}</p>;
  return (
    <div className="columns calendar-columns">
      {[...byDay.entries()].map(([day, list]) => (
        <EventList key={day} title={longDay(day)} events={list} zone={zone} now={now} />
      ))}
    </div>
  );
}

function Week({ events, start, zone, now, missing }: { events: CalendarEventRow[]; start: number; zone: string; now: number; missing: boolean }) {
  if (missing) {
    return <p className="count">{t("Next week could not be loaded from kingshot.net. Try again later.", "Наступний тиждень не вдалося завантажити з kingshot.net. Спробуйте пізніше.")}</p>;
  }
  const end = start + 7 * DAY;
  const carried = events.filter((event) => Date.parse(event.start) < start && Date.parse(event.end) > Math.max(start, now));
  const within = events.filter((event) => Date.parse(event.start) >= start && Date.parse(event.start) < end);
  return (
    <>
      {carried.length > 0 && (
        <section className="section">
          <EventList title={t("Already running", "Уже тривають")} events={carried} zone={zone} now={now} ends />
        </section>
      )}
      <Days events={within} zone={zone} now={now} empty={t("Nothing is on the calendar for this week.", "На цей тиждень у календарі нічого немає.")} />
    </>
  );
}

function EventList({ title, events, zone, now, ends = false }: { title: string; events: CalendarEventRow[]; zone: string; now: number; ends?: boolean }) {
  if (events.length === 0) return null;
  return (
    <section className="section">
      <div className="section-head">
        <h2>{title}</h2>
      </div>
      <ul className="mini">
        {events.map((event) => {
          const category = CATEGORIES[event.category] ?? { label: event.category };
          const over = Date.parse(event.end) <= now;
          const shown = ends ? event.end : event.start;
          return (
            <li key={`${event.slot}@${event.start}`} className={over ? "event-row dim" : "event-row"}>
              <EventArt event={event} />
              <div className="event-body">
                <div className="line">
                  <span className={event.main ? "primary" : undefined}>{event.title}</span>
                  <span className="right">
                    {event.dayOnly ? t("hour not announced", "година невідома") : ends ? t(`ends ${onClock(shown, zone)}`, `до ${onClock(shown, zone)}`) : onClock(shown, zone)}
                  </span>
                </div>
                <div className="detail tags">
                  <Tag tone={category.tone}>{category.label}</Tag>
                  {event.estimated && <Tag tone="quiet">{t("estimated", "орієнтовно")}</Tag>}
                  {!ends && !event.dayOnly && <span>{t(`until ${onClock(event.end, zone)}`, `до ${onClock(event.end, zone)}`)}</span>}
                </div>
              </div>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
