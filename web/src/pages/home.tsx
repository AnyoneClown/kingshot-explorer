// What both overviews are built of: the codes that work now, the kingdom's day and the counts
// (docs/web.md, "Overview"). An overview answers what people open the site for before anything
// that is only good to know, so the codes come first and the counts are a list, not headlines.
import { type ReactNode } from "react";
import { Link } from "react-router";

import type { CodeRow, DayCount, GameData, KingdomCalendar } from "../types";
import { useApi } from "../api";
import { CopyId } from "../components/bits";
import { usePhone } from "../components/media";
import { DailyRedemptions, OutcomeBar, RedemptionLegend } from "../components/charts";
import { CodeStatus, isExpired, isRejected } from "../components/domain";
import { EventArt } from "../eventArt";
import { dateTime, done, num, plural, reach, relative } from "../format";
import { t } from "../i18n";
import { DAY, at, isPack, milestone, span } from "./calendarTime";

const MOST_CODES = 4;
const MOST_EVENTS = 5;

/**
 * The codes a player can still use, large enough to read out and copied with a press, with how
 * many of the accounts shown have each. `active`: how many work in all, more than are in `codes`
 * maybe. `base` starts the page addresses ("" or "/s/<id>").
 */
export function CodesNow({ codes, active, base }: { codes: CodeRow[]; active: number; base: string }) {
  const working = codes.filter((code) => !isExpired(code) && !isRejected(code));
  const more = active - Math.min(working.length, MOST_CODES);
  const last = codes[0];
  const phone = usePhone();
  return (
    <section className="home-codes" aria-labelledby="home-codes">
      <div className="section-head">
        <h2 id="home-codes">{t("Codes that work now", "Чинні коди")}</h2>
        <Link to={`${base}/codes`}>{t("All codes", "Усі коди")}</Link>
      </div>
      {working.length === 0 ? (
        <p className="empty-line">
          {t("None right now.", "Зараз немає жодного.")}{" "}
          {last && t(`The last one, ${last.code}, was found ${relative(last.discoveredAt)}.`, `Останній, ${last.code}, знайдено ${relative(last.discoveredAt)}.`)}
        </p>
      ) : (
        <ul className="codes-now">
          {working.slice(0, MOST_CODES).map((code) => (
            <li key={code.code}>
              <div className="code-now">
                <CopyId value={code.code} />
                <p className="sub">
                  {code.expiresAt
                    ? t(`until ${dateTime(code.expiresAt)}`, `до ${dateTime(code.expiresAt)}`)
                    : t(`found ${relative(code.discoveredAt)}, end not stated`, `знайдено ${relative(code.discoveredAt)}, строк не вказано`)}
                </p>
              </div>
              <Link className="code-reach" to={`${base}/codes/${encodeURIComponent(code.code)}`}>
                {code.status === "pending" ? (
                  <CodeStatus code={code} />
                ) : code.players === 0 ? (
                  <span>{t("nobody here yet", "ще ні для кого")}</span>
                ) : phone ? (
                  <span>{reach(code)}</span>
                ) : (
                  <span>{t(`${num(done(code))} of ${num(code.players)} have it`, `${num(done(code))} з ${num(code.players)} мають`)}</span>
                )}
                {!phone && code.players > 0 && <OutcomeBar ok={code.ok} already={code.already} failed={code.failed} />}
              </Link>
            </li>
          ))}
          {more > 0 && (
            <li>
              <Link to={`${base}/codes`}>{t("", "Ще ")}
                {plural(more, ["more working code", "more working codes"], ["чинний код", "чинні коди", "чинних кодів"])}</Link>
            </li>
          )}
        </ul>
      )}
    </section>
  );
}

/**
 * The kingdom's day from the saved calendar: what starts within a day, then what runs, soonest
 * end first. Without a kingdom or a saved copy there is nothing here: the calendar page says why.
 */
export function Today({ api, base }: { api: string; base: string }) {
  const { data } = useApi<GameData<KingdomCalendar>>(`${api}/calendar`);
  const calendar = data?.data;
  if (!calendar) return null;
  const now = Date.now();
  const events = calendar.events.filter((event) => !isPack(event));
  const soon = events.filter((event) => at(event.start) > now && at(event.start) <= now + DAY).sort((a, b) => at(a.start) - at(b.start));
  const running = events.filter((event) => at(event.start) <= now && at(event.end) > now).sort((a, b) => at(a.end) - at(b.end));
  const shown = [...soon, ...running].slice(0, MOST_EVENTS);
  const kvk = calendar.kvk && milestone(calendar.kvk);
  if (shown.length === 0 && !kvk) return null;
  return (
    <section aria-labelledby="home-today">
      <div className="section-head">
        <h2 id="home-today">{t(`Today in kingdom ${calendar.kingdom}`, `Сьогодні в королівстві ${calendar.kingdom}`)}</h2>
        <Link to={`${base}/calendar`}>{t("Calendar", "Календар")}</Link>
      </div>
      <ul className="today">
        {kvk && (
          <li>
            <EventArt art="kingdom-of-power" title={kvk.name} category="WAR" small />
            <Link to={`${base}/kvk`}>{kvk.name}</Link>
            <span className="today-when">{kvk.when ?? kvk.phase}</span>
          </li>
        )}
        {shown.map((event) => {
          const ahead = at(event.start) > now;
          return (
            <li key={`${event.slot}@${event.start}`}>
              <EventArt art={event.key} title={event.title} category={event.category} small />
              <span>{event.title}</span>
              <time className={ahead ? "today-when ahead" : "today-when"} dateTime={ahead ? event.start : event.end}>
                {ahead ? t(`in ${span(at(event.start) - now)}`, `через ${span(at(event.start) - now)}`) : t(`${span(at(event.end) - now)} left`, `ще ${span(at(event.end) - now)}`)}
              </time>
            </li>
          );
        })}
      </ul>
    </section>
  );
}

/** Counts with where each is looked into: a name and its number on one line. */
export function Ledger({ children }: { children: ReactNode }) {
  return <ul className="ledger">{children}</ul>;
}

export function Count({ to, label, figure, note }: { to: string; label: string; figure: number | string; note?: string | false | null }) {
  return (
    <li>
      <Link to={to}>
        <span className="ledger-label">
          {label}
          {note && <span className="sub">{note}</span>}
        </span>
        <span className="ledger-figure">{typeof figure === "number" ? num(figure) : figure}</span>
      </Link>
    </li>
  );
}

/** What the last month's codes came to, day by day; the counts stand in the legend. */
export function CodesByDay({ totals, days }: { totals: { redemptions30d: number; redemptionsOk30d: number; redemptionsAlready30d: number }; days: DayCount[] }) {
  if (totals.redemptions30d === 0) return null;
  const failed = totals.redemptions30d - totals.redemptionsOk30d - totals.redemptionsAlready30d;
  return (
    <section className="home-chart" aria-labelledby="home-chart">
      <div className="chart-head">
        <h2 id="home-chart">{t("Codes in 30 days", "Коди за 30 днів")}</h2>
        <RedemptionLegend counts={{ ok: totals.redemptionsOk30d, already: totals.redemptionsAlready30d, failed }} />
      </div>
      <DailyRedemptions data={days} />
    </section>
  );
}
