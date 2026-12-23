// An account over time, in the player drawer: power and kills of the last 90 days as two small
// lines, and what the player scored in the last KvK preparations. Facts only: Jeabslist also rates
// players, and none of that is shown.
//
// It is opened with a button. Most drawers are opened for the codes switch, one after another,
// and every history costs the bot two requests and one of the three the visitor may have waiting.
import { type PointerEvent, useRef, useState } from "react";

import type { PlayerHistory, PlayerPreparation, PlayerRow } from "../types";
import { Button, Spinner } from "../components/ui";
import { compact, num, ordinal, plural, shortDay } from "../format";
import { GameStatus, useGameData } from "../game";
import { t } from "../i18n";
import "./player-history.css";

/** `api`: the address of the account's server. */
export function HistorySection({ api, player }: { api: string; player: PlayerRow }) {
  const [open, setOpen] = useState(false);
  const heading = useRef<HTMLHeadingElement>(null);
  return (
    <section className="player-history" aria-labelledby="player-history">
      <h3 id="player-history" ref={heading} tabIndex={-1}>
        {t("Power, kills and KvK", "Сила, убивства і KvK")}
      </h3>
      {open ? (
        <History path={`${api}/players/${encodeURIComponent(player.playerId)}/history`} kingdom={player.kingdom} />
      ) : (
        <Button
          small
          onClick={() => {
            setOpen(true);
            // The button is gone then: the keyboard goes on from the heading over what it opened.
            heading.current?.focus({ preventScroll: true });
          }}
        >
          {t("Show history", "Показати історію")}
        </Button>
      )}
    </section>
  );
}

function History({ path, kingdom }: { path: string; kingdom: string | null }) {
  const state = useGameData<PlayerHistory>(path);
  const answer = state.data;
  if (!answer) {
    return state.error ? (
      <div className="player-history-failed">
        <p className="empty-line">{state.error}</p>
        <Button small busy={state.loading} onClick={state.reload}>
          {t("Try again", "Спробувати ще раз")}
        </Button>
      </div>
    ) : (
      <p className="game-status" role="status">
        <Spinner size={12} /> {t("Loading…", "Завантаження…")}
      </p>
    );
  }
  const status = <GameStatus data={answer} waitedTooLong={state.waitedTooLong} retry={state.reload} loading={state.loading} />;
  const history = answer.data;
  if (!history) {
    return answer.error === "empty" ? (
      <p className="empty-line">{t("Nothing is stored about this player for the last 90 days.", "За останні 90 днів про цього гравця нічого не збережено.")}</p>
    ) : (
      status
    );
  }
  const power = known(history, "power");
  const kills = known(history, "kills");
  return (
    <>
      {/* Every number below has its own date, so a copy is spoken of only when it is being renewed or can't be. */}
      {(answer.refreshing || answer.error) && status}
      {power.length + kills.length === 0 ? (
        <p className="empty-line">{t("No power or kills are stored for the last 90 days.", "За останні 90 днів ні сили, ні вбивств не збережено.")}</p>
      ) : (
        <>
          <Trend label={t("Power", "Сила")} readings={power} change={history.powerChange} history={history} />
          <Trend label={t("Kills", "Убивства")} readings={kills} change={history.killsChange} history={history} />
          {history.readings.length > 1 && <AsTable history={history} />}
        </>
      )}
      <h4>{t("KvK preparation points", "Очки підготовки до KvK")}</h4>
      {history.preparations.length === 0 ? (
        <p className="empty-line">{t("None are stored.", "Нічого не збережено.")}</p>
      ) : (
        <ul className="mini">
          {history.preparations.map((preparation) => (
            <li key={preparation.season}>
              <div className="line">
                <span>{scored(preparation, kingdom)}</span>
                {preparation.battleDay && <span className="right">{shortDay(preparation.battleDay)}</span>}
              </div>
              {preparation.opponent && <div className="detail">{t(`against #${preparation.opponent}`, `проти #${preparation.opponent}`)}</div>}
            </li>
          ))}
        </ul>
      )}
    </>
  );
}

// --- KvK preparations -------------------------------------------------------------------

/** "74.3M points, 1st in the kingdom". A kingdom the player has left since is named. */
function scored({ points, atLeast, rank, kingdom: then }: PlayerPreparation, kingdom: string | null): string {
  // Three figures, as the KvK page writes its points.
  const score = compact(Number(points.toPrecision(3)));
  const text = atLeast ? t(`At least ${score} points`, `Щонайменше ${score} очок`) : t(`${score} points`, `${score} очок`);
  if (rank === null) return text;
  const where = then === null || String(then) === kingdom ? "" : ` #${then}`;
  // A hyphen that does not break: "1-му" stays in one line.
  return `${text}, ${where ? t(`${ordinal(rank)} in kingdom${where}`, `на ${num(rank)}\u2011му місці в королівстві${where}`) : t(`${ordinal(rank)} in the kingdom`, `на ${num(rank)}\u2011му місці в королівстві`)}`;
}

// --- power and kills --------------------------------------------------------------------

interface Point {
  at: string;
  value: number;
}

const known = (history: PlayerHistory, measure: "power" | "kills"): Point[] =>
  history.readings.flatMap((reading) => (reading[measure] === null ? [] : [{ at: reading.at, value: reading[measure] }]));

/** The day of a reading in the game (UTC), as "23 Dec". */
const dayOf = (iso: string): string => shortDay(iso.slice(0, 10));

function changed({ by, days }: { by: number; days: number }): string {
  const span = plural(days, ["day", "days"], ["день", "дні", "днів"]);
  if (by === 0) return t(`No change in ${span}.`, `За ${span} без змін.`);
  const much = compact(Math.abs(by));
  return by > 0 ? t(`Up ${much} in ${span}.`, `За ${span} стало на ${much} більше.`) : t(`Down ${much} in ${span}.`, `За ${span} стало на ${much} менше.`);
}

/** Round numbers around the values, two to four of them, for the lines across a plot. It does not start at 0: a month's change would be a flat line. */
export function marks(values: number[]): number[] {
  const [low, high] = [Math.min(...values), Math.max(...values)];
  // Never finer than the two decimals the numbers are written with.
  const finest = 10 ** (Math.floor(Math.log10(high) / 3) * 3 - 2);
  const magnitude = Math.max(10 ** Math.floor(Math.log10((high - low || high / 10) / 3)), finest);
  const step = [1, 2, 5, 10, 20, 50].map((times) => times * magnitude).find((size) => Math.ceil(high / size) - Math.floor(low / size) <= 3)!;
  let [first, last] = [Math.floor(low / step), Math.ceil(high / step)];
  // A number that never changed runs through the middle.
  if (first === last) [first, last] = [first - 1, last + 1];
  return Array.from({ length: last - first + 1 }, (_, at) => (first + at) * step);
}

/** The first days of the months between two moments, as YYYY-MM-DD. */
function monthStarts(since: string, until: string): string[] {
  const starts: string[] = [];
  const day = new Date(since);
  day.setUTCHours(0, 0, 0, 0);
  for (day.setUTCMonth(day.getUTCMonth() + 1, 1); day.getTime() <= Date.parse(until); day.setUTCMonth(day.getUTCMonth() + 1)) {
    starts.push(day.toISOString().slice(0, 10));
  }
  return starts;
}

// So few readings are dotted, or the line would look as if every day were known.
const DOTTED = 12;

/** One number over the 90 days: its last value, the change in words, and a line on a true time axis. */
function Trend({ label, readings, change, history }: { label: string; readings: Point[]; change: { by: number; days: number } | null; history: PlayerHistory }) {
  const [hover, setHover] = useState<number | null>(null);
  const last = readings.at(-1);
  if (!last) return null;

  const [since, until] = [Date.parse(history.since), Date.parse(history.until)];
  const levels = marks(readings.map((reading) => reading.value));
  const [bottom, top] = [levels[0], levels.at(-1)!];
  // Percent of the plot, so the line needs no measuring and follows the drawer's width.
  const across = (iso: string) => ((Date.parse(iso) - since) / (until - since)) * 100;
  const up = (value: number) => ((value - bottom) / (top - bottom)) * 100;
  const place = (reading: Point) => ({ left: `${across(reading.at)}%`, bottom: `${up(reading.value)}%` });
  const values = readings.map((reading) => reading.value);
  const pointed = hover === null ? undefined : readings[hover];

  // The pointer aims at a date: the nearest reading answers.
  const aim = (event: PointerEvent<HTMLDivElement>) => {
    const box = event.currentTarget.getBoundingClientRect();
    const at = ((event.clientX - box.left) / box.width) * 100;
    const distance = (index: number) => Math.abs(across(readings[index].at) - at);
    setHover(readings.reduce((nearest, _, index) => (distance(index) < distance(nearest) ? index : nearest), 0));
  };

  return (
    <div className="trend">
      <h4>{label}</h4>
      <p className="trend-now">
        <strong>{compact(last.value)}</strong> <span>{t(`on ${dayOf(last.at)}`, `станом на ${dayOf(last.at)}`)}</span>
      </p>
      {change && <p className="trend-change">{changed(change)}</p>}
      {readings.length > 1 && (
        <div className="trend-plot" onPointerDown={aim} onPointerMove={aim} onPointerLeave={() => setHover(null)} onPointerCancel={() => setHover(null)}>
          {levels.map((level) => (
            <span key={level} className="trend-level" style={{ bottom: `${up(level)}%` }}>
              <span>{compact(level)}</span>
            </span>
          ))}
          {monthStarts(history.since, history.until).map((day) => (
            <span key={day} className="trend-month" style={{ left: `${across(`${day}T00:00:00Z`)}%` }}>
              {shortDay(day)}
            </span>
          ))}
          <svg
            viewBox="0 0 100 100"
            preserveAspectRatio="none"
            role="img"
            aria-label={t(
              `${label} over the last 90 days: between ${compact(Math.min(...values))} and ${compact(Math.max(...values))}.`,
              `${label} за останні 90 днів: від ${compact(Math.min(...values))} до ${compact(Math.max(...values))}.`,
            )}
          >
            <polyline points={readings.map((reading) => `${across(reading.at).toFixed(2)},${(100 - up(reading.value)).toFixed(2)}`).join(" ")} vectorEffect="non-scaling-stroke" />
          </svg>
          {(readings.length <= DOTTED ? readings : [last]).map((reading) => (
            <i key={reading.at} style={place(reading)} />
          ))}
          {pointed && (
            <>
              <span className="trend-aim" style={{ left: `${across(pointed.at)}%` }} />
              <i style={place(pointed)} />
              <div className="chart-tip" style={across(pointed.at) > 50 ? { right: `calc(${100 - across(pointed.at)}% + 10px)` } : { left: `calc(${across(pointed.at)}% + 10px)` }}>
                <strong>{compact(pointed.value)}</strong>
                {dayOf(pointed.at)}
              </div>
            </>
          )}
        </div>
      )}
    </div>
  );
}

function AsTable({ history }: { history: PlayerHistory }) {
  const cell = (value: number | null) => <td className="num">{value === null ? <span className="dim">{t("unknown", "невідомо")}</span> : compact(value)}</td>;
  return (
    <details className="as-table">
      <summary>{t("Show as a table", "Показати таблицею")}</summary>
      <div className="table-wrap">
        <table>
          <thead>
            <tr>
              <th>{t("Day (UTC)", "День (UTC)")}</th>
              <th className="num">{t("Power", "Сила")}</th>
              <th className="num">{t("Kills", "Убивства")}</th>
            </tr>
          </thead>
          <tbody>
            {[...history.readings].reverse().map((reading) => (
              <tr key={reading.at}>
                <td>{dayOf(reading.at)}</td>
                {cell(reading.power)}
                {cell(reading.kills)}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </details>
  );
}
