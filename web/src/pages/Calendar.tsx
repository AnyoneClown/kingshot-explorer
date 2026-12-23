// The kingdom's event calendar, as /calendar shows it in Discord, read as one timeline: the
// KvK and the transfer ahead (with the kingdom's group in it), what runs now and how long it
// has left, then each coming day with what starts on it. Game days start at 00:00 UTC, so the
// days are UTC days; the times are on the server's clock. Read-only, for every member
// (docs/web.md, "Game data").
import { useEffect, useMemo, useState, type ReactNode } from "react";
import { Link } from "react-router";

import { EventArt } from "../eventArt";

import type { CalendarEventRow, CalendarStatus, KingdomCalendar, TransferGroup } from "../types";
import { Failure, Loading, Tag } from "../components/bits";
import { compact, num, onClock, ordinal, plural, relative, sameClockDay, yourTime, zoneLabel } from "../format";
import { GameStatus, NoGameData, NoKingdom, useGameData } from "../game";
import { LOCALE, t } from "../i18n";
import { useScope } from "../me";
import { CATEGORIES, DAY, at, dayKey, isPack, milestone, resetToReset, span, startOfDay } from "./calendarTime";
import "./calendar.css";

// Game days are UTC days.
const weekdayFormat = new Intl.DateTimeFormat(LOCALE, { weekday: "long", timeZone: "UTC" });
const dateFormat = new Intl.DateTimeFormat(LOCALE, { day: "numeric", month: "long", timeZone: "UTC" });
const shortDayFormat = new Intl.DateTimeFormat(LOCALE, { weekday: "short", day: "numeric", month: "short", timeZone: "UTC" });
const daysAway = new Intl.RelativeTimeFormat(LOCALE, { numeric: "auto" });

const capitalized = (text: string): string => text.charAt(0).toUpperCase() + text.slice(1);
/** The game day a moment falls on: "Fri 11 Dec". */
const shortDay = (moment: number): string => shortDayFormat.format(new Date(moment));
/** The last game day of an event whose end is exclusive. */
const lastDay = (event: CalendarEventRow): number => startOfDay(at(event.end) - 1);

const weekdayClocks = new Map<string, Intl.DateTimeFormat>();

/** An hour on the server's clock with its weekday, "Fri 01:00": short enough for the hour column. */
function weekdayClock(iso: string, zone: string): string {
  let format = weekdayClocks.get(zone);
  if (!format) {
    const options: Intl.DateTimeFormatOptions = { weekday: "short", hour: "2-digit", minute: "2-digit", hourCycle: "h23" };
    try {
      format = new Intl.DateTimeFormat(LOCALE, { ...options, timeZone: zone });
    } catch {
      format = new Intl.DateTimeFormat(LOCALE, { ...options, timeZone: "UTC" });
    }
    weekdayClocks.set(zone, format);
  }
  return format.format(new Date(iso));
}

/** How long an event runs: "3 days", or "5 h" for one that does not run whole days. */
const duration = (event: CalendarEventRow): string =>
  resetToReset(event) ? plural(Math.round((at(event.end) - at(event.start)) / DAY), ["day", "days"], ["день", "дні", "днів"]) : span(at(event.end) - at(event.start));

/** Now, again every half minute, so the countdowns move and an event moves on when it starts or ends. */
function useNow(): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 30_000);
    return () => window.clearInterval(timer);
  }, []);
  return now;
}

/** Which clock the page's times are on, once, for every section: a game day starts at 00:00 UTC either way. */
function clockSentence(zone: string): string {
  const label = zoneLabel(zone);
  return label === "UTC"
    ? t("Times in UTC; the game day starts at 00:00.", "Час за UTC, новий день у грі о 00:00.")
    : t(`Server time (${label}); the game day starts at 00:00 UTC.`, `Час сервера (${label}), новий день у грі о 00:00 UTC.`);
}

export function CalendarPage() {
  const scope = useScope();
  const { data, error, reload, loading, waitedTooLong } = useGameData<KingdomCalendar>(`${scope.api}/calendar`);
  const manages = scope.role === "owner" || scope.role === "manager";

  return (
    <main className="page calendar-page">
      <div className="page-head">
        <div>
          <h1>{t("Event calendar", "Календар подій")}</h1>
          {data?.data && (
            <p>
              {t(`Kingdom ${data.kingdom}.`, `Королівство ${data.kingdom}.`)} {clockSentence(data.timeZone)}{" "}
              {/* Pings before events are set in one place, the server's Reminders page; this only leads there. */}
              {manages && <Link to={`${scope.base}/reminders#event-pings`}>{t("Set up event pings", "Налаштувати сповіщення")}</Link>}
            </p>
          )}
        </div>
      </div>
      {error && !data ? (
        <Failure message={error} retry={reload} />
      ) : !data ? (
        <Loading lines={8} />
      ) : !data.kingdom ? (
        <NoKingdom />
      ) : (
        <>
          {/* With no copy at all the empty state below says what went wrong; the status would repeat it. */}
          {data.data || (data.refreshing && !waitedTooLong) ? (
            <GameStatus data={data} waitedTooLong={waitedTooLong} retry={reload} loading={loading} />
          ) : null}
          {!data.data ? (
            data.refreshing && !waitedTooLong ? <Loading lines={8} /> : <NoGameData data={data} waitedTooLong={waitedTooLong} retry={reload} loading={loading} />
          ) : (
            <Content calendar={data.data} zone={data.timeZone} />
          )}
        </>
      )}
    </main>
  );
}

function Content({ calendar, zone }: { calendar: KingdomCalendar; zone: string }) {
  const now = useNow();
  const { running, shop, days } = useMemo(() => {
    const byStart = [...calendar.events].sort((a, b) => a.start.localeCompare(b.start) || Number(b.main) - Number(a.main) || a.title.localeCompare(b.title));
    const current = byStart.filter((event) => at(event.start) <= now && at(event.end) > now);
    const soonestEnd = (a: CalendarEventRow, b: CalendarEventRow) => a.end.localeCompare(b.end) || Number(b.main) - Number(a.main) || a.title.localeCompare(b.title);
    const ahead = new Map<string, CalendarEventRow[]>();
    for (const event of byStart) {
      if (at(event.start) <= now) continue;
      const key = dayKey(at(event.start));
      ahead.set(key, [...(ahead.get(key) ?? []), event]);
    }
    return {
      running: current.filter((event) => !isPack(event)).sort(soonestEnd),
      shop: current.filter(isPack).sort(soonestEnd),
      days: [...ahead.entries()].map(([key, events]) => ({ day: Date.parse(`${key}T00:00:00Z`), events })),
    };
  }, [calendar.events, now]);

  return (
    <>
      {(calendar.kvk || calendar.transfer) && (
        <section className="cal-ahead" aria-label={t("KvK and transfer", "KvK і переселення")}>
          {calendar.kvk && <Milestone status={calendar.kvk} zone={zone} />}
          {calendar.transfer && (
            <Milestone status={calendar.transfer} zone={zone}>
              {calendar.transferGroup && <GroupLines kingdom={calendar.kingdom} group={calendar.transferGroup} />}
            </Milestone>
          )}
        </section>
      )}
      <Now running={running} shop={shop} now={now} zone={zone} next={days.flatMap((day) => day.events).find((event) => !isPack(event))} />
      <Agenda days={days} now={now} zone={zone} missingNextWeek={!calendar.includesNextWeek} />
    </>
  );
}

/** The KvK or the transfer: which one, and when its next step comes, in a sentence. */
function Milestone({ status, zone, children }: { status: CalendarStatus; zone: string; children?: ReactNode }) {
  const { kvk, name, counting, phase, when } = milestone(status);
  return (
    <div className="cal-milestone">
      <EventArt art={kvk ? "kingdom-of-power" : "kingdom-transfer"} title={name} category={kvk ? "WAR" : "SPECIAL"} />
      <div>
        <p className="cal-milestone-name">
          {name}
          {!counting && phase && <Tag tone="good">{phase}</Tag>}
        </p>
        {when ? <p className="cal-milestone-when">{when}</p> : <p className="cal-milestone-when">{phase}</p>}
        {status.target && (
          <p className="cal-muted">
            <time dateTime={status.target}>
              {onClock(status.target, zone)} {zoneLabel(zone, status.target)}
            </time>{" "}
            {yourTime(status.target, zone)}
          </p>
        )}
        {children}
      </div>
    </div>
  );
}

/** The kingdom's group in the next transfer: who is in it and the power limit, then where the kingdom stands. */
function GroupLines({ kingdom, group }: { kingdom: number; group: TransferGroup }) {
  const { firstKingdom: first, lastKingdom: last, powerLimit, place, places, leadingChance } = group;
  // Worked out by the source and not published by the game: nobody should spend passes on it.
  const expected = (guess: boolean): string => (guess ? t(" (expected)", " (орієнтовно)") : "");
  const kingdoms = last === null ? t(`Kingdoms from ${first} on`, `Королівства від ${first}`) : t(`Kingdoms ${first} to ${last}`, `Королівства ${first}–${last}`);
  const chance = leadingChance ? Math.round(leadingChance * 100) : 0;
  const ranked = place !== null && places !== null;
  return (
    <div className="cal-group">
      <p>
        {kingdoms}
        {expected(group.kingdomsExpected)}.
        {powerLimit !== null && ` ${t("Power\u00a0limit", "Ліміт\u00a0сили")}\u00a0${compact(powerLimit)}${expected(group.powerLimitExpected)}.`}
      </p>
      {(ranked || chance > 0) && (
        <p>
          {ranked &&
            t(
              `Kingdom ${kingdom} is ${ordinal(place)} of\u00a0${num(places)} by Transfer Score.`,
              `За очками переселення королівство ${kingdom} на\u00a0${num(place)}\u2011му місці із\u00a0${num(places)}.`,
            )}
          {ranked && chance > 0 && " "}
          {chance > 0 &&
            (ranked
              ? t(`It may be a Leading kingdom (${chance}% chance).`, `Воно може стати провідним (Leading), шанс ${chance}%.`)
              : t(`Kingdom ${kingdom} may be a Leading kingdom (${chance}% chance).`, `Королівство ${kingdom} може стати провідним (Leading), шанс ${chance}%.`))}
        </p>
      )}
    </div>
  );
}

function Now({ running, shop, now, zone, next }: { running: CalendarEventRow[]; shop: CalendarEventRow[]; now: number; zone: string; next?: CalendarEventRow }) {
  const endingToday = running.filter((event) => at(event.end) <= startOfDay(now) + DAY).length;
  const count = plural(running.length, ["event", "events"], ["подія", "події", "подій"]);
  const summary = endingToday
    ? `${count}, ${plural(endingToday, ["ends today", "end today"], ["закінчується сьогодні", "закінчуються сьогодні", "закінчуються сьогодні"])}`
    : count;
  return (
    <section className="cal-now" aria-labelledby="cal-now-title">
      <div className="cal-head">
        <h2 id="cal-now-title">{t("On now", "Зараз триває")}</h2>
        {running.length > 0 && <span className="cal-muted">{summary}</span>}
      </div>
      {running.length === 0 ? (
        <p className="empty-line">
          {t("No event is running right now.", "Зараз жодна подія не триває.")}{" "}
          {next && t(`${next.title} starts ${relative(next.start)}.`, `${next.title} почнеться ${relative(next.start)}.`)}
        </p>
      ) : (
        <ul className="cal-running">
          {running.map((event) => (
            <RunningRow key={`${event.slot}@${event.start}`} event={event} now={now} zone={zone} />
          ))}
        </ul>
      )}
      {shop.length > 0 && (
        <div className="cal-shop">
          <h3>{t("Packs in the shop", "Набори в магазині")}</h3>
          <ul className="cal-packs">
            {shop.map((event) => (
              <li key={`${event.slot}@${event.start}`}>
                <EventArt art={event.key} title={event.title} category={event.category} small />
                <span className="cal-pack-name">{event.title}</span>
                <span className="cal-muted" title={onClock(event.end, zone)}>
                  {t(`${span(at(event.end) - now)} left`, `ще ${span(at(event.end) - now)}`)}
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </section>
  );
}

function RunningRow({ event, now, zone }: { event: CalendarEventRow; now: number; zone: string }) {
  const start = at(event.start);
  const end = at(event.end);
  const today = startOfDay(now);
  const finalDay = end <= today + DAY;
  const done = Math.min(100, Math.max(0, ((now - start) / (end - start)) * 100));
  const left = span(end - now);
  return (
    <li className={finalDay ? "cal-run last" : "cal-run"}>
      <EventArt art={event.key} title={event.title} category={event.category} />
      <div className="cal-run-body">
        <p className={event.main ? "cal-name main" : "cal-name"}>{event.title}</p>
        <p className="cal-meta">
          <span>{CATEGORIES[event.category] ?? event.category}</span>
          {finalDay ? <Tag tone="warn">{t("Last day", "Останній день")}</Tag> : start >= today && <Tag tone="good">{t("Started today", "Почалася сьогодні")}</Tag>}
          {event.estimated && <Tag tone="quiet">{t("estimated", "орієнтовно")}</Tag>}
        </p>
      </div>
      <p className="cal-left">
        <strong>{t(`${left} left`, `ще ${left}`)}</strong>
        <time className="cal-muted" dateTime={event.end} title={t(`Ends ${onClock(event.end, zone)}`, `Закінчиться ${onClock(event.end, zone)}`)}>
          {event.dayOnly
            ? t("hour not announced", "година невідома")
            : resetToReset(event)
              ? finalDay
                ? t(`ends at reset, ${onClock(event.end, zone, false)}`, `до скидання о ${onClock(event.end, zone, false)}`)
                : t(`to ${shortDay(lastDay(event))}`, `до ${shortDay(lastDay(event))}`)
              : t(`ends ${onClock(event.end, zone)}`, `до ${onClock(event.end, zone)}`)}
        </time>
      </p>
      <span
        className="cal-bar"
        role="meter"
        aria-label={t(`${event.title}: how far it is`, `${event.title}: скільки минуло`)}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={Math.round(done)}
        aria-valuetext={t(`${left} left`, `ще ${left}`)}
      >
        <i style={{ width: `${done}%` }} />
      </span>
    </li>
  );
}

function Agenda({ days, now, zone, missingNextWeek }: { days: { day: number; events: CalendarEventRow[] }[]; now: number; zone: string; missingNextWeek: boolean }) {
  const today = startOfDay(now);
  return (
    <section className="cal-agenda" aria-labelledby="cal-agenda-title">
      <div className="cal-head">
        <h2 id="cal-agenda-title">{t("Coming up", "Далі")}</h2>
      </div>
      {days.length === 0 ? (
        <p className="empty-line">{t("Nothing else is on the calendar yet. kingshot.net adds dates about a week ahead.", "Більше в календарі поки нічого немає. kingshot.net додає дати приблизно на тиждень наперед.")}</p>
      ) : (
        <ol className="cal-days">
          {days.map(({ day, events }, index) => {
            const away = Math.round((day - today) / DAY);
            const newWeek = index > 0 && new Date(day).getUTCDay() === 1;
            const main = events.filter((event) => !isPack(event));
            const packs = events.filter(isPack);
            return (
              <li key={day} className={newWeek ? "cal-day new-week" : "cal-day"}>
                {newWeek && <p className="cal-week">{t("Next week", "Наступний тиждень")}</p>}
                <h3 className="cal-date">
                  <span className="cal-weekday">{capitalized(weekdayFormat.format(new Date(day)))}</span>
                  <span className="cal-muted">
                    {dateFormat.format(new Date(day))}
                    {away <= 7 && <span className="cal-away">{daysAway.format(away, "day")}</span>}
                  </span>
                </h3>
                <div className="cal-day-body">
                  {main.length > 0 && (
                    <ul className="cal-starts">
                      {main.map((event) => (
                        <AgendaRow key={`${event.slot}@${event.start}`} event={event} day={dayKey(day)} zone={zone} />
                      ))}
                    </ul>
                  )}
                  {packs.length > 0 && (
                    <p className="cal-day-packs">
                      <span className="cal-muted">{plural(packs.length, ["pack", "packs"], ["набір", "набори", "наборів"])}</span>
                      {packs.map((event) => (
                        <span key={`${event.slot}@${event.start}`} className="cal-pack" title={t(`${event.title}, ${duration(event)}`, `${event.title}, ${duration(event)}`)}>
                          <EventArt art={event.key} title={event.title} category={event.category} small />
                          {event.title}
                        </span>
                      ))}
                    </p>
                  )}
                </div>
              </li>
            );
          })}
        </ol>
      )}
      {missingNextWeek && (
        <p className="empty-line">
          {t("Next week's dates didn't load from kingshot.net. They will appear here once it answers.", "Дати наступного тижня не завантажилися з kingshot.net. Вони з'являться тут, щойно сайт відповість.")}
        </p>
      )}
    </section>
  );
}

/**
 * One event under the game day (UTC) it starts on. The hours are on the server's clock, where
 * that moment may fall on the day before or after: then the hour carries its weekday ("Fri
 * 01:00"), so it is not read as a time of the day it is listed under. The end the same way.
 */
function AgendaRow({ event, day, zone }: { event: CalendarEventRow; day: string; zone: string }) {
  const whole = resetToReset(event);
  const start = sameClockDay(event.start, day, zone) ? onClock(event.start, zone, false) : weekdayClock(event.start, zone);
  const ends = onClock(event.end, zone, !sameClockDay(event.end, day, zone));
  return (
    <li className="cal-start">
      <EventArt art={event.key} title={event.title} category={event.category} />
      <div className="cal-run-body">
        <p className={event.main ? "cal-name main" : "cal-name"}>{event.title}</p>
        <p className="cal-meta">
          <span>{CATEGORIES[event.category] ?? event.category}</span>
          <span>
            {event.dayOnly
              ? t("hour not announced", "година невідома")
              : whole
                ? lastDay(event) === startOfDay(at(event.start))
                  ? t("this day only", "лише цей день")
                  : t(`${duration(event)}, to ${shortDay(lastDay(event))}`, `${duration(event)}, до ${shortDay(lastDay(event))}`)
                : t(`${duration(event)}, until ${ends}`, `${duration(event)}, до ${ends}`)}
          </span>
          {event.estimated && <Tag tone="quiet">{t("estimated", "орієнтовно")}</Tag>}
        </p>
      </div>
      {!whole && (
        <time className="cal-hour" dateTime={event.start}>
          {start}
        </time>
      )}
    </li>
  );
}
