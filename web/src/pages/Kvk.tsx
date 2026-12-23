// KvK (Kingdom vs Kingdom) for the server's kingdom: the latest match first (one scoreboard of
// the two kingdoms with the preparation day by day), then its record over every KvK, then a
// side-by-side comparison with another kingdom, as /kvk shows them in Discord. Between two KvKs
// the dates of the next one stand above them. Read-only, for every member. The words speak from
// the server's side: "we" is its kingdom.
import { type FormEvent, type KeyboardEvent, type ReactNode, useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router";

import type { KvkBoardEntry, KvkComparison, KvkDetails, KvkForecast, KvkMatch, KvkPrepDay, KvkRecord } from "../types";
import { Failure, Loading, PlayerName, Tag } from "../components/bits";
import { type Column, type Entry, Table } from "../components/Table";
import { Button } from "../components/ui";
import { compact, num, onClock, plural, relative, yourTime, zoneLabel } from "../format";
import { GameStatus, GameUnavailable, type GameProblemWords, NoKingdom, useGameData } from "../game";
import { LOCALE, t } from "../i18n";
import { useScope } from "../me";
import "./kvk.css";

const pct = (value: number): string => `${Math.round(value)}%`;

// History dates are game days (YYYY-MM-DD, UTC); Ukrainian dates lose the trailing " р.".
const dayFormat = new Intl.DateTimeFormat(LOCALE, { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
const gameDay = (day: string): string => dayFormat.format(new Date(`${day.slice(0, 10)}T00:00:00Z`)).replace(" р.", "");

function Outcome({ value }: { value: string }) {
  if (value === "win") return <Tag tone="good">{t("won", "перемога")}</Tag>;
  if (value === "loss") return <Tag tone="bad">{t("lost", "поразка")}</Tag>;
  return <Tag tone="quiet">{t("not decided", "не визначено")}</Tag>;
}

const SIDES: Record<string, string> = { attacker: t("attacking", "в атаці"), defender: t("defending", "в обороні") };

/** What became of the castle, as the side the kingdom played saw it. */
function castleNote(match: KvkMatch): string | null {
  if (match.side === "attacker" && match.castle === "win" && match.castleCaptured) return t("took their castle", "захопили їхній замок");
  if (match.side === "defender" && match.castleCaptured) return t("our castle fell", "наш замок захопили");
  if (match.side === "defender" && match.castle === "win") return t("held the castle", "утримали замок");
  return null;
}

function historyColumns(rows: KvkMatch[]): Column<KvkMatch>[] {
  const withPoints = rows.some((match) => match.prepPoints != null && match.opponentPrepPoints != null);
  return [
    {
      key: "date",
      header: t("Battle day", "День битви"),
      sort: (match) => match.date ?? null,
      render: (match) => (match.date ? gameDay(match.date) : t("unknown", "невідомо")),
    },
    { key: "opponent", header: t("Against", "Проти"), kind: "num", sort: (match) => match.opponent, render: (match) => (match.opponent ? `#${match.opponent}` : "–") },
    { key: "side", header: t("Side", "Сторона"), render: (match) => SIDES[match.side] ?? t("unknown", "невідомо") },
    { key: "prep", header: t("Preparation", "Підготовка"), render: (match) => <Outcome value={match.prep} /> },
    ...(withPoints
      ? [
          {
            key: "prepPoints",
            header: t("Points", "Очки"),
            kind: "num",
            render: (match: KvkMatch) =>
              match.prepPoints != null && match.opponentPrepPoints != null ? (
                <>
                  {compact(match.prepPoints)} <span className="dim">: {compact(match.opponentPrepPoints)}</span>
                </>
              ) : (
                <span className="dim">–</span>
              ),
          } satisfies Column<KvkMatch>,
        ]
      : []),
    {
      key: "castle",
      header: t("Castle battle", "Битва за замок"),
      render: (match) => {
        const note = castleNote(match);
        return (
          <>
            <Outcome value={match.castle} />
            {note && <span className="sub">{note}</span>}
          </>
        );
      },
    },
  ];
}

/** What the outcomes of a past KvK leave out: the preparation points and what became of the castle. */
function historyNote(match: KvkMatch): string {
  const points =
    match.prepPoints != null && match.opponentPrepPoints != null && t(`points ${compact(match.prepPoints)} : ${compact(match.opponentPrepPoints)}`, `очки ${compact(match.prepPoints)} : ${compact(match.opponentPrepPoints)}`);
  return [points, castleNote(match)].filter(Boolean).join(", ");
}

/** A KvK on a phone: who it was against, and both of its outcomes. */
const historyEntry = (match: KvkMatch): Entry => ({
  title: match.opponent ? t(`against #${match.opponent}`, `проти #${match.opponent}`) : t("opponent unknown", "суперник невідомий"),
  sub: [match.date && gameDay(match.date), SIDES[match.side]].filter(Boolean).join(", "),
  end: (
    <dl className="kvk-entry">
      <dt>{t("Preparation", "Підготовка")}</dt>
      <dd>
        <Outcome value={match.prep} />
      </dd>
      <dt>{t("Castle", "Замок")}</dt>
      <dd>
        <Outcome value={match.castle} />
      </dd>
    </dl>
  ),
  foot: historyNote(match) && <span className="sub">{historyNote(match)}</span>,
});

// The KvK record's words for `GameUnavailable`; the rest are the bot's and read the same everywhere.
const RECORD_WORDS: GameProblemWords = {
  not_tracked: [t("No KvK record yet", "Ще немає даних про KvK"), t("kingshot.net does not follow this kingdom yet. It usually starts a few weeks after a kingdom opens.", "kingshot.net ще не стежить за цим королівством. Зазвичай це починається за кілька тижнів після його відкриття.")],
  unavailable: [t("KvK couldn't be loaded", "Не вдалося завантажити KvK"), t("The game's data service didn't answer. Try again in a minute.", "Сервіс даних гри не відповів. Спробуйте ще раз за хвилину.")],
};

const COMPARE_WORDS: GameProblemWords = {
  not_tracked: [t("No KvK record for that kingdom", "Немає даних про KvK цього королівства"), t("kingshot.net does not follow that kingdom yet, so there is nothing to compare.", "kingshot.net ще не стежить за тим королівством, тож порівнювати нічого.")],
  unavailable: [t("The comparison couldn't be loaded", "Не вдалося завантажити порівняння"), t("The game's data service didn't answer. Try again in a minute.", "Сервіс даних гри не відповів. Спробуйте ще раз за хвилину.")],
};

export function KvkPage() {
  const scope = useScope();
  const [params, setParams] = useSearchParams();
  const vs = params.get("vs");
  const record = useGameData<KvkRecord>(`${scope.api}/kvk`);
  const data = record.data;
  // The kingdom to compare with first: this KvK's opponent while it runs, else the last one met.
  const details = data?.data?.details ?? null;
  // A KvK whose dates are not all known is shown as the last one, so it is no running one here either.
  const phase = details ? phaseOf(details, Date.now()) : "unknown";
  const current = details?.opponent != null && phase !== "ended" && phase !== "unknown" ? details.opponent : null;
  // Until the draw. A copy may be older than the draw, so a KvK already drawn wins over it.
  const forecast = data?.data?.forecast ?? null;
  const upcoming = forecast && Date.parse(forecast.drawAt) > Date.now() && !["matchmaking", "preparation", "battle"].includes(phase) ? forecast : null;
  const suggestion = current ?? details?.opponent ?? data?.data?.history[0]?.opponent ?? null;

  return (
    <main className="page kvk-page">
      <div className="page-head">
        <h1>KvK</h1>
      </div>
      {record.error && !data ? (
        <Failure message={record.error} retry={record.reload} />
      ) : !data ? (
        <Loading lines={8} />
      ) : !data.kingdom ? (
        <NoKingdom />
      ) : (
        <>
          {data.data || (data.refreshing && !record.waitedTooLong) ? (
            <GameStatus data={data} waitedTooLong={record.waitedTooLong} retry={record.reload} loading={record.loading} />
          ) : null}
          {!data.data ? (
            data.refreshing && !record.waitedTooLong ? (
              <Loading lines={8} />
            ) : (
              <GameUnavailable data={data} waitedTooLong={record.waitedTooLong} retry={record.reload} loading={record.loading} words={RECORD_WORDS} />
            )
          ) : (
            <>
              {upcoming && <NextKvk forecast={upcoming} timeZone={data.timeZone} />}
              <Latest record={data.data} kingdom={data.kingdom} timeZone={data.timeZone} />
            </>
          )}
          {/* The record and the comparison: one under the other, side by side on a wide screen. */}
          <div className="kvk-lower">
            {data.data && <Record record={data.data} />}
            <Compare
              kingdom={data.kingdom}
              suggestion={suggestion}
              suggestionRunning={current != null}
              opponent={vs}
              onPick={(opponent) => setParams(opponent ? { vs: opponent } : {}, { replace: true })}
            />
          </div>
        </>
      )}
    </main>
  );
}

// A finished KvK's details stay on the page this long after the event (as under /kvk).
const SHOWN_AFTER_END_MS = 21 * 24 * 3600 * 1000;
const DAY_MS = 24 * 3600 * 1000;
// Players of each side under a day's top (the bot names the first ten of each).
const SIDE_TOP = 10;

type Phase = "matchmaking" | "preparation" | "battle" | "after" | "ended" | "unknown";

function phaseOf(details: KvkDetails, now: number): Phase {
  const at = (iso: string | null) => (iso ? Date.parse(iso) : NaN);
  const [start, battle, battleEnd, end] = [at(details.prepStart), at(details.battleAt), at(details.battleEnd), at(details.endsAt)];
  if ([start, battle, battleEnd, end].some(Number.isNaN)) return "unknown";
  if (now < start) return "matchmaking";
  if (now < battle) return "preparation";
  if (now < battleEnd) return "battle";
  if (now < end) return "after";
  return "ended";
}

/**
 * The next KvK while nobody knows the opponent: when the draw, the preparation and the battle
 * are, and where the opponent comes from. The kingdoms closest in strength are no prediction
 * (the first one is drawn about once in fifty), so the text says that the draw decides.
 */
function NextKvk({ forecast, timeZone }: { forecast: KvkForecast; timeZone: string }) {
  const date = (label: string, iso: string) => {
    const own = yourTime(iso, timeZone);
    return (
      <div>
        <dt>{label}</dt>
        <dd>
          <b>{onClock(iso, timeZone)}</b> {own && <span>{own}</span>}
        </dd>
      </div>
    );
  };
  const closest = forecast.closest.map((kingdom) => `#${kingdom}`).join(", ");
  const zone = zoneLabel(timeZone, forecast.drawAt);
  return (
    <section className="kvk-next" aria-labelledby="kvk-next">
      <div className="kvk-match-head">
        <h2 id="kvk-next">{t("Next KvK", "Наступний KvK")}</h2>
        <p>
          {t(`The draw is expected ${relative(forecast.drawAt)}.`, `Жеребкування очікується ${relative(forecast.drawAt)}.`)}{" "}
          {zone === "UTC" ? t("Times in UTC.", "Час за UTC.") : t(`Server time (${zone}).`, `Час сервера (${zone}).`)}
        </p>
      </div>
      <dl className="kvk-stats">
        {date(t("Draw", "Жеребкування"), forecast.drawAt)}
        {date(t("Preparation starts", "Початок підготовки"), forecast.prepStart)}
        {date(t("Castle battle", "Битва за замок"), forecast.battleAt)}
        <div>
          <dt>{t("Opponent from kingdoms", "Суперник із королівств")}</dt>
          <dd>
            <b>{t(`#${forecast.lowest} to #${forecast.highest}`, `від #${forecast.lowest} до #${forecast.highest}`)}</b>
          </dd>
        </div>
      </dl>
      <p className="kvk-note">
        {t("The draw decides the opponent, almost always from this range.", "Суперника визначає жеребкування, майже завжди з цього діапазону.")}{" "}
        {closest && t(`Closest to us in strength: ${closest}.`, `Найближчі до нас за силою: ${closest}.`)}
      </p>
    </section>
  );
}

/** The hero of the page: the running, next or last KvK; else the newest one in the history. */
function Latest({ record, kingdom, timeZone }: { record: KvkRecord; kingdom: number; timeZone: string }) {
  const details = record.details;
  const now = Date.now();
  if (details) {
    const phase = phaseOf(details, now);
    const stale = phase === "ended" && details.endsAt != null && now - Date.parse(details.endsAt) > SHOWN_AFTER_END_MS;
    if (!stale) return <LatestKvk details={details} kingdom={kingdom} phase={phase} now={now} timeZone={timeZone} />;
  }
  const match = record.history[0];
  if (!match) return null;
  return (
    <section className="kvk-match" aria-labelledby="kvk-latest">
      <div className="kvk-duel">
        <Scoreboard
          heading={t("Last KvK", "Останній KvK")}
          when={match.date ? t(`Castle battle on ${gameDay(match.date)}.`, `Битва за замок ${gameDay(match.date)}.`) : null}
          kingdom={kingdom}
          opponent={match.opponent}
          attacking={match.side === "attacker" ? true : match.side === "defender" ? false : null}
          past
          verdict={castleVerdict(match.castle === "win" ? kingdom : match.castle === "loss" ? match.opponent : null, kingdom, castleNote(match))}
        />
        {match.prepPoints != null && match.opponentPrepPoints != null && (
          <Preparation kingdom={kingdom} opponent={match.opponent} total={[match.prepPoints, match.opponentPrepPoints]} days={[]} />
        )}
      </div>
    </section>
  );
}

/** What stands between the two kingdoms: the outcome in a word, or the score while it is still being made. */
interface Verdict {
  main: ReactNode;
  tone?: "good" | "bad" | "warn" | "quiet";
  sub?: ReactNode;
}

function castleVerdict(winner: number | null | undefined, kingdom: number, note?: string | null): Verdict {
  if (winner == null) return { main: t("No result yet", "Результату ще немає"), tone: "quiet", sub: t("castle battle", "битва за замок") };
  return winner === kingdom
    ? { main: t("Won", "Перемога"), tone: "good", sub: note ?? t("the castle battle", "у битві за замок") }
    : { main: t("Lost", "Поразка"), tone: "bad", sub: note ?? t("the castle battle", "у битві за замок") };
}

/** Three figures at most: two scores side by side fit a phone, and nobody compares the fourth. */
const points = (value: number): string => compact(Number(value.toPrecision(3)));

/** Which of two numbers is the larger one; the larger is written in full ink. */
const ink = (own: number | null, other: number | null): string | undefined => (own != null && other != null && own < other ? "less" : undefined);

/** While the preparation runs: its score, and by how much we are ahead or behind. */
function prepVerdict(ours: number | null, theirs: number | null): Verdict {
  if (ours == null || theirs == null) return { main: t("vs", "проти"), sub: t("no points yet", "очок ще немає") };
  const margin = points(Math.abs(ours - theirs));
  return {
    main: (
      <>
        <span className="visually-hidden">{t("Preparation points: ", "Очки підготовки: ")}</span>
        <span className={ink(ours, theirs)}>{points(ours)}</span> <span className="kvk-colon">:</span> <span className={ink(theirs, ours)}>{points(theirs)}</span>
      </>
    ),
    sub:
      ours === theirs ? (
        <Tag tone="quiet">{t("Level", "Нарівні")}</Tag>
      ) : ours > theirs ? (
        <Tag tone="good">{t(`Ahead by ${margin}`, `Випереджаємо на ${margin}`)}</Tag>
      ) : (
        <Tag tone="bad">{t(`Behind by ${margin}`, `Відстаємо на ${margin}`)}</Tag>
      ),
  };
}

/** What a kingdom does in the castle battle, said from the server's side: "we" is its kingdom. */
function roleWords(ours: boolean, attacks: boolean | null, past: boolean): string {
  if (attacks == null) return ours ? t("our kingdom", "наше королівство") : t("opponent", "суперник");
  if (ours) {
    if (attacks) return past ? t("we attacked", "ми атакували") : t("we attack", "ми атакуємо");
    return past ? t("we defended", "ми оборонялися") : t("we defend", "ми обороняємося");
  }
  if (attacks) return past ? t("they attacked", "атакували") : t("they attack", "атакують");
  return past ? t("they defended", "оборонялися") : t("they defend", "обороняються");
}

/** Our kingdom at the left edge, theirs at the right, the outcome or the score between them. */
function Scoreboard({
  heading,
  when,
  kingdom,
  opponent,
  attacking,
  past,
  verdict,
}: {
  heading: string;
  when: ReactNode;
  kingdom: number;
  opponent: number | null;
  /** Whether our kingdom attacks the castle; null while the sides are not known. */
  attacking: boolean | null;
  past: boolean;
  verdict: Verdict;
}) {
  return (
    <>
      <div className="kvk-match-head">
        <h2 id="kvk-latest">{heading}</h2>
        {when && <p>{when}</p>}
      </div>
      <div className="kvk-board">
        <p className="kvk-side ours">
          <strong>#{kingdom}</strong>
          <span>{roleWords(true, attacking, past)}</span>
        </p>
        <p className={verdict.tone ? `kvk-verdict ${verdict.tone}` : "kvk-verdict"}>
          <strong>{verdict.main}</strong>
          {verdict.sub && <span>{verdict.sub}</span>}
        </p>
        <p className="kvk-side theirs">
          <strong>{opponent ? `#${opponent}` : "?"}</strong>
          <span>{opponent ? roleWords(false, attacking == null ? null : !attacking, past) : t("not known yet", "ще невідомо хто")}</span>
        </p>
      </div>
    </>
  );
}

function LatestKvk({ details, kingdom, phase, now, timeZone }: { details: KvkDetails; kingdom: number; phase: Phase; now: number; timeZone: string }) {
  const prep = details.prep;
  const past = phase === "after" || phase === "ended";
  const running = phase === "preparation";
  const prepDay = running && details.prepStart ? Math.min(5, Math.max(1, Math.floor((now - Date.parse(details.prepStart)) / DAY_MS) + 1)) : null;

  const heading =
    phase === "matchmaking" ? t("Next KvK", "Наступний KvK") : phase === "ended" || phase === "unknown" ? t("Last KvK", "Останній KvK") : t("This KvK", "Цей KvK");
  // On the server's clock, as the calendar and the bot's pings give times, with the clock
  // named, and the visitor's own time beside it when theirs reads differently.
  const clock = (iso: string) => [onClock(iso, timeZone), zoneLabel(timeZone, iso), yourTime(iso, timeZone)].filter(Boolean).join(" ");
  const battle = details.battleAt ? t(`Castle battle on ${clock(details.battleAt)}.`, `Битва за замок ${clock(details.battleAt)}.`) : null;
  let when: string | null = battle;
  if (phase === "matchmaking") {
    when = details.prepStart && t(`Preparation starts ${relative(details.prepStart)}, ${clock(details.prepStart)}.`, `Підготовка почнеться ${relative(details.prepStart)}, ${clock(details.prepStart)}.`);
  } else if (running) {
    when = [t(`Preparation: day ${prepDay} of 5.`, `Підготовка: день ${prepDay} з 5.`), battle].filter(Boolean).join(" ");
  } else if (phase === "battle" && details.battleEnd) {
    when = t(`The castle battle ends on ${clock(details.battleEnd)}.`, `Битва за замок триває до ${clock(details.battleEnd)}.`);
  }

  let verdict: Verdict;
  if (phase === "matchmaking") verdict = { main: t("vs", "проти") };
  else if (running) verdict = prepVerdict(prep?.points ?? null, prep?.opponentPoints ?? null);
  else if (phase === "battle") verdict = { main: t("Battle", "Битва"), tone: "warn", sub: t("under way", "триває зараз") };
  else verdict = castleVerdict(details.winner, kingdom);

  return (
    <section className="kvk-match" aria-labelledby="kvk-latest">
      <div className="kvk-duel">
        <Scoreboard
          heading={heading}
          when={when}
          kingdom={kingdom}
          opponent={details.opponent}
          attacking={details.attackSide == null ? null : details.attackSide === kingdom}
          past={past}
          verdict={verdict}
        />
        {prep && (
          <Preparation
            kingdom={kingdom}
            opponent={details.opponent}
            days={prep.days.filter((day) => day.points != null || day.opponentPoints != null)}
            today={prepDay}
            // While it runs, the scoreboard above says the total.
            total={!running && prep.points != null && prep.opponentPoints != null ? [prep.points, prep.opponentPoints] : null}
            // Points last read before the end may still have changed.
            final={!details.prepObservedAt || !details.battleAt || Date.parse(details.prepObservedAt) >= Date.parse(details.battleAt)}
          />
        )}
      </div>
      <DayTops details={details} kingdom={kingdom} today={prepDay} />
    </section>
  );
}

/**
 * The preparation on the scoreboard's own grid: our points under our kingdom, theirs under
 * theirs, and between them the day and who took it, in a word with a shape. Two bars grow from
 * the middle, the longest one of the best day. `today` is the day still running: it is led, not won.
 * A finished day without a leader was last read before its end: it has points and no word.
 *
 * The rows are laid out as grids, so the table's roles are written out: a browser may drop them
 * from a table that is not displayed as one.
 */
function Preparation({
  kingdom,
  opponent,
  days,
  today = null,
  total,
  final = true,
}: {
  kingdom: number;
  opponent: number | null;
  days: KvkPrepDay[];
  today?: number | null;
  total: [number, number] | null;
  /** Whether the total was read after the preparation ended. */
  final?: boolean;
}) {
  if (days.length === 0 && !total) return null;
  const them = opponent ? `#${opponent}` : t("Opponent", "Суперник");
  const top = Math.max(1, ...days.flatMap((day) => [day.points ?? 0, day.opponentPoints ?? 0]));
  const bar = (value: number | null) => ({ width: `${((value ?? 0) / top) * 100}%` });
  // By the points beside the word; the game's own word for who led only where a side has none.
  const lead = (ours: number | null, theirs: number | null, leader: number | null = null): number | null =>
    ours != null && theirs != null ? ours - theirs : leader == null ? null : leader === kingdom ? 1 : -1;
  const row = (key: string, name: string, ours: number | null, theirs: number | null, margin: number | null, running: boolean, bars: boolean) => (
    <tr key={key} role="row" className={bars ? undefined : "total"}>
      <td role="cell" className={ink(ours, theirs)}>
        {ours == null ? "–" : points(ours)}
      </td>
      <th role="rowheader" scope="row">
        <span>{name}</span>
        {margin === null ? null : margin === 0 ? (
          <Tag tone="quiet">{t("level", "нарівні")}</Tag>
        ) : margin > 0 ? (
          <Tag tone="good">{running ? t("ahead", "ведемо") : t("won", "виграли")}</Tag>
        ) : (
          <Tag tone="bad">{running ? t("behind", "відстаємо") : t("lost", "програли")}</Tag>
        )}
      </th>
      <td role="cell" className={ink(theirs, ours)}>
        {theirs == null ? "–" : points(theirs)}
      </td>
      {bars && (
        <td role="presentation" className="kvk-bars" aria-hidden="true">
          <i style={bar(ours)} />
          <i style={bar(theirs)} />
        </td>
      )}
    </tr>
  );
  return (
    <table className="kvk-days" role="table" aria-label={t("Preparation points by day", "Очки підготовки за днями")}>
      <thead className="visually-hidden" role="rowgroup">
        <tr role="row">
          <th role="columnheader" scope="col">#{kingdom}</th>
          <th role="columnheader" scope="col">{t("Day", "День")}</th>
          <th role="columnheader" scope="col">{them}</th>
        </tr>
      </thead>
      <tbody role="rowgroup">
        {total && row("total", t("Preparation", "Підготовка"), total[0], total[1], final ? lead(total[0], total[1]) : null, false, false)}
        {days.map((day) => {
          const open = day.day !== today && day.leader == null && day.points !== day.opponentPoints;
          const margin = open ? null : lead(day.points, day.opponentPoints, day.leader);
          return row(String(day.day), t(`Day ${day.day}`, `День ${day.day}`), day.points, day.opponentPoints, margin, day.day === today, true);
        })}
      </tbody>
    </table>
  );
}

/** The best players of a preparation day, each kingdom's first ten side by side. */
function DayTops({ details, kingdom, today }: { details: KvkDetails; kingdom: number; today: number | null }) {
  const boardDays = Object.keys(details.boards)
    .map(Number)
    .filter((day) => details.boards[String(day)]?.entries.length)
    .sort((a, b) => a - b);
  const [picked, setPicked] = useState<number | null>(null);
  const day = picked != null && boardDays.includes(picked) ? picked : (boardDays[boardDays.length - 1] ?? null);
  if (day == null) return null;
  const board = details.boards[String(day)];

  return (
    <div className="kvk-tops">
      <div className="kvk-tops-head">
        <h3>
          {t(`Top players, day ${day}`, `Найкращі гравці, день ${day}`)} {!board.final && day === today && <Tag tone="warn">{t("still running", "ще триває")}</Tag>}
        </h3>
        {boardDays.length > 1 && (
          <div className="kvk-pick" role="group" aria-label={t("Preparation day", "День підготовки")}>
            {boardDays.map((option) => (
              <button key={option} type="button" aria-pressed={option === day} onClick={() => setPicked(option)}>
                <span className="visually-hidden">{t("Day ", "День ")}</span>
                {option}
              </button>
            ))}
          </div>
        )}
      </div>
      <div className="kvk-tops-sides">
        {[kingdom, details.opponent].map((side) => (
          <TopList
            key={String(side)}
            title={side ? `#${side}` : t("Opponent", "Суперник")}
            entries={board.entries.filter((row) => row.kingdom === side).slice(0, SIDE_TOP)}
          />
        ))}
      </div>
      <p className="kvk-note">{t("Places are among the players of both kingdoms.", "Місця рахуються серед гравців обох королівств.")}</p>
    </div>
  );
}

function TopList({ title, entries }: { title: string; entries: KvkBoardEntry[] }) {
  return (
    <div className="kvk-top">
      <h4>{title}</h4>
      {entries.length === 0 ? (
        <p className="dim">{t("No one from this kingdom made the top that day.", "Ніхто з цього королівства не потрапив до топу того дня.")}</p>
      ) : (
        <ol>
          {entries.map((row) => (
            <li key={row.rank}>
              <span className="kvk-rank">{num(row.rank)}</span>
              <span className="kvk-who">
                {row.tag && <span className="dim">[{row.tag}]</span>}
                <PlayerName name={row.name} none={row.playerId ? t(`Player ${row.playerId}`, `Гравець ${row.playerId}`) : undefined} />
              </span>
              <span className="kvk-points">{row.score != null ? compact(row.score) : "–"}</span>
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}

/** "W3" as words. */
function streakText(streak: string): string | null {
  const match = /^([WL])(\d+)$/.exec(streak);
  if (!match) return null;
  const count = Number(match[2]);
  if (count === 1) return match[1] === "W" ? t("Won the last one.", "Останню виграли.") : t("Lost the last one.", "Останню програли.");
  return match[1] === "W"
    ? t(`${plural(count, ["win", "wins"], ["перемога", "перемоги", "перемог"])} in a row.`, `${plural(count, ["win", "wins"], ["перемога", "перемоги", "перемог"])} поспіль.`)
    : t(`${plural(count, ["loss", "losses"], ["поразка", "поразки", "поразок"])} in a row.`, `${plural(count, ["loss", "losses"], ["поразка", "поразки", "поразок"])} поспіль.`);
}

/** A castle battle in words: "13 Dec 2025, against #795: won". */
function battleLabel(match: KvkMatch): string {
  const word = match.castle === "win" ? t("won", "перемога") : match.castle === "loss" ? t("lost", "поразка") : t("not decided", "не визначено");
  return `${match.date ? gameDay(match.date) : "?"}, ${t("against", "проти")} #${match.opponent ?? "?"}: ${word}`;
}

/**
 * The castle battles as a row of marks, oldest first. Each mark is a button: a tap (or a
 * hover, or the keyboard) shows which battle it was in a line under the row, so a phone gets
 * it too. The newest is shown until another is picked.
 *
 * The row is one stop for Tab, whatever the number of KvKs: the arrow keys, Home and End move
 * between the marks. A focused mark already reads out its battle, so the line under the row
 * is not a live region (it would say each battle twice).
 */
function FormMarks({ matches, streak }: { matches: KvkMatch[]; streak: string | null }) {
  const [picked, setPicked] = useState<number | null>(null);
  const [hovered, setHovered] = useState<number | null>(null);
  const marks = useRef<(HTMLButtonElement | null)[]>([]);
  const current = picked != null && picked < matches.length ? picked : matches.length - 1;
  const shown = hovered != null && hovered < matches.length ? hovered : current;
  const pick = (index: number) => {
    setHovered(null);
    setPicked(index);
  };
  const move = (event: KeyboardEvent<HTMLOListElement>) => {
    const last = matches.length - 1;
    const to =
      event.key === "ArrowRight" || event.key === "ArrowDown"
        ? Math.min(current + 1, last)
        : event.key === "ArrowLeft" || event.key === "ArrowUp"
          ? Math.max(current - 1, 0)
          : event.key === "Home"
            ? 0
            : event.key === "End"
              ? last
              : null;
    if (to === null) return;
    event.preventDefault();
    // A key wins over a pointer left resting on the row, so the line names the focused battle.
    setHovered(null);
    setPicked(to);
    marks.current[to]?.focus();
  };
  return (
    <div className="kvk-form">
      <span className="kvk-form-label">{t("Castle battles, oldest to newest", "Битви за замок, від найдавнішої")}</span>
      <ol className="kvk-form-marks" onKeyDown={move} onMouseLeave={() => setHovered(null)}>
        {matches.map((match, index) => (
          <li key={`${match.season}-${match.date}-${index}`}>
            <button
              ref={(node) => {
                marks.current[index] = node;
              }}
              type="button"
              className={index === shown ? `${match.castle} shown` : match.castle}
              aria-current={index === current ? "true" : undefined}
              aria-label={battleLabel(match)}
              tabIndex={index === current ? 0 : -1}
              onClick={() => pick(index)}
              onMouseEnter={() => setHovered(index)}
              onFocus={() => pick(index)}
            />
          </li>
        ))}
      </ol>
      {streak && <span className="kvk-streak">{streak}</span>}
      {matches[shown] && <p className="kvk-form-detail">{battleLabel(matches[shown])}</p>}
    </div>
  );
}

function Record({ record }: { record: KvkRecord }) {
  if (record.matchCount === 0) {
    return (
      <section className="section kvk-record">
        <h2>{t("Every KvK", "Усі KvK")}</h2>
        <p className="empty-line">{t("kingshot.net has no KvK of this kingdom yet.", "kingshot.net ще не має жодного KvK цього королівства.")}</p>
      </section>
    );
  }
  const decided = record.wins + record.losses;
  const prepDecided = record.prepWins + record.prepLosses;
  const oldestFirst = [...record.history].reverse();
  const streak = streakText(record.currentStreak);
  const first = oldestFirst.find((match) => match.date)?.date;
  const matches = plural(record.matchCount, ["match", "matches"], ["матч", "матчі", "матчів"]);
  const columns = historyColumns(record.history);

  const total = (label: string, value: number, of: number) => (
    <div>
      <dt>{label}</dt>
      <dd>
        <b>{num(value)}</b> {t(`of ${num(of)}`, `з ${num(of)}`)}
      </dd>
    </div>
  );

  return (
    <section className="section kvk-record" aria-labelledby="kvk-record">
      <div className="section-head">
        <h2 id="kvk-record">{t("Every KvK", "Усі KvK")}</h2>
        <span className="count">
          {first
            ? t(`${num(record.matchCount)} since ${gameDay(first)}`, `${matches}, перший ${gameDay(first)}`)
            : matches}
        </span>
      </div>
      <FormMarks matches={oldestFirst} streak={streak} />
      <dl className="kvk-stats">
        {total(t("Castle battles won", "Виграні битви за замок"), record.wins, decided)}
        {total(t("Preparations won", "Виграні підготовки"), record.prepWins, prepDecided)}
        {total(t("Castles taken when attacking", "Захоплені замки в атаці"), record.castleCaptures, record.attacks)}
        {total(t("Castles held when defending", "Утримані замки в обороні"), record.defensesHeld, record.defenses)}
      </dl>
      <div className="kvk-history">
        <Table label={t("KvK history", "Історія KvK")} columns={columns} rows={record.history} rowKey={(match) => `${match.season}-${match.opponent}-${match.date}`} entry={historyEntry} initialSort={{ key: "date", descending: true }} />
      </div>
      <p className="kvk-note">{t("Data: kingshot.net, Jeabslist.", "Дані: kingshot.net, Jeabslist.")}</p>
    </section>
  );
}

/**
 * The comparison's rows: each category the bot scores (services/kvk_service.py
 * compare_kingdoms), in the order of its card, so the marked rows add up to the score above
 * them. A rate is shown only for a kingdom with a decided battle; head-to-head wins come from
 * their meetings.
 */
interface Metric {
  key: string;
  label: string;
  hint?: string;
  value: (comparison: KvkComparison, side: "a" | "b") => number | null;
  format: (value: number) => string;
}

const field =
  (key: keyof KvkRecord) =>
  (comparison: KvkComparison, side: "a" | "b"): number | null => {
    const value = Number((side === "a" ? comparison.kingdomA : comparison.kingdomB)[key]);
    return Number.isFinite(value) ? value : null;
  };

const rate =
  (key: "winRate" | "prepWinRate", wins: "wins" | "prepWins", losses: "losses" | "prepLosses") =>
  (comparison: KvkComparison, side: "a" | "b"): number | null => {
    const record = side === "a" ? comparison.kingdomA : comparison.kingdomB;
    return record[wins] + record[losses] > 0 ? record[key] : null;
  };

const METRICS: Metric[] = [
  { key: "winRate", label: t("Castle battle win rate", "Частка виграних битв за замок"), value: rate("winRate", "wins", "losses"), format: pct },
  { key: "wins", label: t("Castle battles won", "Виграні битви за замок"), value: field("wins"), format: num },
  { key: "losses", label: t("Castle battles lost", "Програні битви за замок"), hint: t("fewer is better", "що менше, то краще"), value: field("losses"), format: num },
  { key: "prepWinRate", label: t("Preparation win rate", "Частка виграних підготовок"), value: rate("prepWinRate", "prepWins", "prepLosses"), format: pct },
  { key: "prepWins", label: t("Preparations won", "Виграні підготовки"), value: field("prepWins"), format: num },
  { key: "castleCaptures", label: t("Castles taken", "Захоплені замки"), value: field("castleCaptures"), format: num },
  { key: "defensesHeld", label: t("Castles held", "Утримані замки"), value: field("defensesHeld"), format: num },
  {
    key: "headToHeadWins",
    label: t("Wins against each other", "Перемоги одне над одним"),
    value: (comparison, side) => (comparison.headToHead.available ? (side === "a" ? comparison.headToHead.winsA : comparison.headToHead.winsB) : null),
    format: num,
  },
];

function Compare({
  kingdom,
  suggestion,
  suggestionRunning,
  opponent,
  onPick,
}: {
  kingdom: number;
  suggestion: number | null;
  /** Whether the suggestion is the opponent of the KvK under way (else the last one met). */
  suggestionRunning: boolean;
  opponent: string | null;
  onPick: (opponent: string | null) => void;
}) {
  const scope = useScope();
  const [typed, setTyped] = useState(opponent ?? "");
  // Back, or a link of the menu, changes the opponent in the address: the box follows.
  useEffect(() => setTyped(opponent ?? ""), [opponent]);
  const valid = /^\d{1,5}$/.test(typed) && Number(typed) >= 1 && Number(typed) !== kingdom;
  const comparison = useGameData<KvkComparison>(opponent ? `${scope.api}/kvk/${encodeURIComponent(opponent)}` : null);
  const data = comparison.data;
  const offered = suggestion && suggestion !== kingdom ? suggestion : null;
  const example = offered ?? (kingdom === 1 ? 2 : kingdom - 1);
  const own = typed !== "" && Number(typed) === kingdom;

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (valid) onPick(String(Number(typed)));
  };

  return (
    <section className="section kvk-compare" aria-labelledby="kvk-compare">
      <div className="section-head">
        <h2 id="kvk-compare">{t("Compare with another kingdom", "Порівняти з іншим королівством")}</h2>
      </div>
      <form className="toolbar kvk-compare-form" onSubmit={submit}>
        <input
          className="field"
          inputMode="numeric"
          aria-label={t("Kingdom number", "Номер королівства")}
          aria-invalid={own || undefined}
          placeholder={t(`for example ${example}`, `наприклад ${example}`)}
          value={typed}
          onChange={(event) => setTyped(event.target.value.trim())}
        />
        <Button type="submit" variant="primary" disabled={!valid}>
          {t("Compare", "Порівняти")}
        </Button>
        {opponent && (
          <Button
            onClick={() => {
              setTyped("");
              onPick(null);
            }}
          >
            {t("Clear", "Очистити")}
          </Button>
        )}
      </form>
      {own ? (
        <p className="kvk-note bad">{t("That is this server's own kingdom. Enter another one.", "Це королівство самого сервера. Введіть інше.")}</p>
      ) : !opponent ? (
        offered !== null && (
          <p className="kvk-note">
            <button
              type="button"
              className="link-button"
              onClick={() => {
                setTyped(String(offered));
                onPick(String(offered));
              }}
            >
              {t(`Compare with #${offered}`, `Порівняти з #${offered}`)}
            </button>
            {suggestionRunning ? t(", this KvK's opponent", ", суперником цього KvK") : t(", the last opponent", ", останнім суперником")}
          </p>
        )
      ) : comparison.error && !data ? (
        <Failure message={comparison.error} retry={comparison.reload} />
      ) : !data ? (
        <Loading lines={5} />
      ) : (
        <>
          {data.data || (data.refreshing && !comparison.waitedTooLong) ? (
            <GameStatus data={data} waitedTooLong={comparison.waitedTooLong} retry={comparison.reload} loading={comparison.loading} />
          ) : null}
          {!data.data ? (
            data.refreshing && !comparison.waitedTooLong ? (
              <Loading lines={5} />
            ) : (
              <GameUnavailable data={data} waitedTooLong={comparison.waitedTooLong} retry={comparison.reload} loading={comparison.loading} words={COMPARE_WORDS} />
            )
          ) : (
            <Comparison comparison={data.data} />
          )}
        </>
      )}
    </section>
  );
}

function Comparison({ comparison }: { comparison: KvkComparison }) {
  const a = comparison.kingdomA;
  const b = comparison.kingdomB;
  const score = (kingdom: number) => comparison.score[String(kingdom)] ?? 0;
  const head = comparison.headToHead;
  // Scored by the bot; a tie counts for neither, so the two scores may add up to less.
  const categories = Object.keys(comparison.advantages).length;
  const cell = (side: "a" | "b", metric: Metric) => {
    const leads = comparison.advantages[metric.key] === (side === "a" ? a : b).kingdom;
    const value = metric.value(comparison, side);
    return (
      <td className={leads ? "num lead" : "num"}>
        {leads && <span className="visually-hidden">{t("better: ", "краще: ")}</span>}
        {value == null ? <span className="dim">–</span> : metric.format(value)}
      </td>
    );
  };
  return (
    <>
      <p className="kvk-compare-score">
        <span>#{a.kingdom}</span>
        <strong>
          {num(score(a.kingdom))} : {num(score(b.kingdom))}
        </strong>
        <span>#{b.kingdom}</span>
      </p>
      <p className="kvk-note">
        {t(`Categories each kingdom leads, out of ${categories}.`, `У скількох категоріях із ${categories} веде кожне королівство.`)}
      </p>
      <table className="kvk-tape">
        <thead>
          <tr>
            <th scope="col">
              <span className="visually-hidden">{t("Category", "Категорія")}</span>
            </th>
            <th scope="col" className="num">#{a.kingdom}</th>
            <th scope="col" className="num">#{b.kingdom}</th>
          </tr>
        </thead>
        <tbody>
          <tr>
            <th scope="row">{t("KvKs played", "Зіграні KvK")}</th>
            <td className="num">{num(a.matchCount)}</td>
            <td className="num">{num(b.matchCount)}</td>
          </tr>
          {METRICS.map((metric) => (
            <tr key={metric.key}>
              <th scope="row">
                {metric.label} {metric.hint && <span className="dim">{metric.hint}</span>}
              </th>
              {cell("a", metric)}
              {cell("b", metric)}
            </tr>
          ))}
        </tbody>
      </table>
      <h3 className="kvk-sub">{t("Against each other", "Одне проти одного")}</h3>
      {!head.available ? (
        <p className="empty-line">{t("Their meetings could not be loaded.", "Їхні зустрічі не вдалося завантажити.")}</p>
      ) : head.matches.length === 0 ? (
        <p className="empty-line">{t("They have not met in KvK yet.", "Вони ще не зустрічалися в KvK.")}</p>
      ) : (
        <div className="kvk-history">
          <Table label={t("Their meetings", "Їхні зустрічі")} columns={historyColumns(head.matches)} rows={head.matches} rowKey={(match) => `${match.season}-${match.date}`} entry={historyEntry} initialSort={{ key: "date", descending: true }} />
        </div>
      )}
    </>
  );
}
