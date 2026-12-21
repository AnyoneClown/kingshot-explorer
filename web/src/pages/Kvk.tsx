// KvK (Kingdom vs Kingdom) for the server's kingdom: the latest match first (who won, and the
// preparation day by day), then its record over every KvK, then a side-by-side comparison with
// another kingdom, as /kvk shows them in Discord. Read-only, for every member.
import { type FormEvent, type KeyboardEvent, type ReactNode, useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router";

import type { KvkBoardEntry, KvkComparison, KvkDetails, KvkMatch, KvkPrepDay, KvkRecord } from "../types";
import { Failure, Loading, Tag } from "../components/bits";
import { type Column, Table } from "../components/Table";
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

const SIDES: Record<string, string> = { attacker: t("attacked", "атакувало"), defender: t("defended", "оборонялося") };

/** What became of the castle, as the side the kingdom played saw it. */
function castleNote(match: KvkMatch): string | null {
  if (match.side === "attacker" && match.castle === "win" && match.castleCaptured) return t("took their castle", "захопило їхній замок");
  if (match.side === "defender" && match.castleCaptured) return t("our castle fell", "наш замок захопили");
  if (match.side === "defender" && match.castle === "win") return t("held the castle", "утримало замок");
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
          <span className="kvk-castle">
            <Outcome value={match.castle} />
            {note && <span className="dim">{note}</span>}
          </span>
        );
      },
    },
  ];
}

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
  const suggestion = current ?? details?.opponent ?? data?.data?.history[0]?.opponent ?? null;

  return (
    <main className="page kvk-page">
      <div className="page-head">
        <div>
          <h1>KvK</h1>
          <p>
            {data?.kingdom
              ? t(
                  `How Kingdom ${data.kingdom} does in Kingdom vs Kingdom: the latest match, every one before it, and how it measures up to any other kingdom.`,
                  `Як королівство ${data.kingdom} виступає в KvK: останній матч, усі попередні й порівняння з будь-яким іншим королівством.`,
                )
              : t("The server's kingdom in Kingdom vs Kingdom, as /kvk shows it in Discord.", "Королівство сервера в битвах KvK, як його показує /kvk у Discord.")}
          </p>
        </div>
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
            <Latest record={data.data} kingdom={data.kingdom} timeZone={data.timeZone} />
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
      <Scoreboard
        heading={t("Last KvK", "Останній KvK")}
        when={match.date ? t(`Castle battle on ${gameDay(match.date)}.`, `Битва за замок ${gameDay(match.date)}.`) : null}
        kingdom={kingdom}
        opponent={match.opponent}
        ourRole={match.side === "attacker" ? t("attacked", "атакувало") : match.side === "defender" ? t("defended", "оборонялося") : null}
        theirRole={match.side === "attacker" ? t("defended", "оборонялося") : match.side === "defender" ? t("attacked", "атакувало") : null}
        verdict={castleVerdict(match.castle === "win" ? kingdom : match.castle === "loss" ? match.opponent : null, kingdom, castleNote(match))}
      />
      {match.prepPoints != null && match.opponentPrepPoints != null && (
        <p className="kvk-prep-line">
          {prepSentence(kingdom, match.opponent, match.prepPoints, match.opponentPrepPoints, true)}
        </p>
      )}
    </section>
  );
}

interface Verdict {
  word: string;
  tone: "good" | "bad" | "warn" | "quiet" | "plain";
  sub: string;
}

function castleVerdict(winner: number | null | undefined, kingdom: number, note?: string | null): Verdict {
  if (winner == null) return { word: t("Not decided yet", "Ще не визначено"), tone: "quiet", sub: t("castle battle result", "результат битви за замок") };
  return winner === kingdom
    ? { word: t("Won", "Перемога"), tone: "good", sub: note ?? t("the castle battle", "у битві за замок") }
    : { word: t("Lost", "Поразка"), tone: "bad", sub: note ?? t("the castle battle", "у битві за замок") };
}

/** While the preparation runs: ahead or behind on points, and by how much. */
function prepVerdict(ours: number | null, theirs: number | null): Verdict {
  if (ours == null || theirs == null) return { word: t("vs", "проти"), tone: "plain", sub: t("preparation under way", "підготовка триває") };
  const margin = compact(Math.abs(ours - theirs));
  if (ours === theirs) return { word: t("Level", "Нарівні"), tone: "quiet", sub: t("in preparation points", "за очками підготовки") };
  return ours > theirs
    ? { word: t("Ahead", "Попереду"), tone: "good", sub: t(`by ${margin} in preparation`, `на ${margin} у підготовці`) }
    : { word: t("Behind", "Позаду"), tone: "bad", sub: t(`by ${margin} in preparation`, `на ${margin} у підготовці`) };
}

/** Our kingdom on the left, theirs on the right, the outcome between them. */
function Scoreboard({
  heading,
  when,
  kingdom,
  opponent,
  ourRole,
  theirRole,
  verdict,
}: {
  heading: string;
  when: ReactNode;
  kingdom: number;
  opponent: number | null;
  ourRole: string | null;
  theirRole: string | null;
  verdict: Verdict;
}) {
  return (
    <>
      <div className="kvk-match-head">
        <h2 id="kvk-latest">{heading}</h2>
        {when && <p>{when}</p>}
      </div>
      <div className="kvk-board">
        <div className="kvk-side ours">
          <span className="kvk-kingdom">#{kingdom}</span>
          <span className="kvk-role">{ourRole ? t(`Our kingdom, ${ourRole}`, `Наше королівство, ${ourRole}`) : t("Our kingdom", "Наше королівство")}</span>
        </div>
        <div className={`kvk-verdict ${verdict.tone}`}>
          <strong>{verdict.word}</strong>
          <span>{verdict.sub}</span>
        </div>
        <div className="kvk-side theirs">
          <span className="kvk-kingdom">{opponent ? `#${opponent}` : "?"}</span>
          <span className="kvk-role">{opponent ? (theirRole ?? t("opponent", "суперник")) : t("opponent not known yet", "суперник ще невідомий")}</span>
        </div>
      </div>
    </>
  );
}

/** "#793 won the preparation by 3.17B" or, while it runs, "#795 leads by 120M". */
function prepSentence(kingdom: number, opponent: number | null, ours: number, theirs: number, over: boolean): string {
  const them = opponent ? `#${opponent}` : t("The opponent", "Суперник");
  const margin = compact(Math.abs(ours - theirs));
  if (ours === theirs) return over ? t("The preparation ended level.", "Підготовка завершилася нарівні.") : t("The preparation is level so far.", "Поки що в підготовці нарівні.");
  if (over) {
    return ours > theirs
      ? t(`#${kingdom} won the preparation by ${margin}.`, `#${kingdom} виграло підготовку з перевагою ${margin}.`)
      : t(`${them} won the preparation by ${margin}.`, `${them} виграло підготовку з перевагою ${margin}.`);
  }
  return ours > theirs
    ? t(`#${kingdom} leads the preparation by ${margin}.`, `#${kingdom} веде в підготовці з перевагою ${margin}.`)
    : t(`${them} leads the preparation by ${margin}.`, `${them} веде в підготовці з перевагою ${margin}.`);
}

function LatestKvk({ details, kingdom, phase, now, timeZone }: { details: KvkDetails; kingdom: number; phase: Phase; now: number; timeZone: string }) {
  const opponent = details.opponent;
  const prep = details.prep;
  const days = (prep?.days ?? []).filter((day) => day.points != null || day.opponentPoints != null);
  const past = phase === "after" || phase === "ended";
  const prepOver = phase !== "matchmaking" && phase !== "preparation";
  const prepDay = details.prepStart ? Math.min(5, Math.max(1, Math.floor((now - Date.parse(details.prepStart)) / DAY_MS) + 1)) : null;
  const daysWon = days.filter((day) => day.leader === kingdom).length;
  const daysLost = days.filter((day) => day.leader != null && day.leader !== kingdom).length;

  const heading =
    phase === "matchmaking" ? t("Next KvK", "Наступний KvK") : phase === "ended" || phase === "unknown" ? t("Last KvK", "Останній KvK") : t("This KvK", "Цей KvK");
  // On the server's clock, as the calendar and the bot's pings give times, with the clock
  // named, and the visitor's own time beside it when theirs reads differently.
  const clock = (iso: string) => [onClock(iso, timeZone), zoneLabel(timeZone, iso), yourTime(iso, timeZone)].filter(Boolean).join(" ");
  const battle = details.battleAt ? clock(details.battleAt) : null;
  const when =
    phase === "matchmaking"
      ? details.prepStart
        ? t(`Preparation starts ${relative(details.prepStart)}, ${clock(details.prepStart)}.`, `Підготовка почнеться ${relative(details.prepStart)}, ${clock(details.prepStart)}.`)
        : null
      : phase === "preparation"
        ? battle
          ? t(`Preparation day ${prepDay} of 5. Castle battle on ${battle}.`, `${prepDay}-й день підготовки з 5. Битва за замок ${battle}.`)
          : t(`Preparation day ${prepDay} of 5.`, `${prepDay}-й день підготовки з 5.`)
        : phase === "battle"
          ? t("The castle battle is on now.", "Битва за замок триває зараз.")
          : battle
            ? t(`Castle battle on ${battle}.`, `Битва за замок ${battle}.`)
            : null;

  const attacks = details.attackSide == null ? null : details.attackSide === kingdom;
  const role = (attacking: boolean | null) =>
    attacking == null ? null : attacking ? (past ? t("attacked", "атакувало") : t("attacking", "атакує")) : past ? t("defended", "оборонялося") : t("defending", "обороняється");

  let verdict: Verdict;
  if (phase === "matchmaking") verdict = { word: t("vs", "проти"), tone: "plain", sub: t("preparation not started", "підготовка ще не почалася") };
  else if (phase === "preparation") verdict = prepVerdict(prep?.points ?? null, prep?.opponentPoints ?? null);
  else if (phase === "battle") verdict = { word: t("Battle", "Битва"), tone: "warn", sub: t("under way", "триває") };
  else verdict = castleVerdict(details.winner, kingdom);

  return (
    <section className="kvk-match" aria-labelledby="kvk-latest">
      <Scoreboard
        heading={heading}
        when={when}
        kingdom={kingdom}
        opponent={opponent}
        ourRole={role(attacks)}
        theirRole={role(attacks == null ? null : !attacks)}
        verdict={verdict}
      />
      {prep?.points != null && prep.opponentPoints != null && days.length > 0 && (
        <div className="kvk-prep">
          <h3>{t("Preparation", "Підготовка")}</h3>
          <p className="kvk-prep-line">
            {/* While it runs, the scoreboard already says who leads and by how much. */}
            {prepOver ? `${prepSentence(kingdom, opponent, prep.points, prep.opponentPoints, true)} ` : null}
            {prepOver || daysWon + daysLost > 0
              ? t(`Days won: ${num(daysWon)} to ${num(daysLost)}.`, `Виграні дні: ${num(daysWon)} проти ${num(daysLost)}.`)
              : null}
          </p>
          <PrepDays days={days} kingdom={kingdom} opponent={opponent} total={[prep.points, prep.opponentPoints]} />
        </div>
      )}
      <DayTops details={details} kingdom={kingdom} />
    </section>
  );
}

/** Each preparation day as two bars facing each other: ours to the left, theirs to the right. */
function PrepDays({ days, kingdom, opponent, total }: { days: KvkPrepDay[]; kingdom: number; opponent: number | null; total: [number, number] }) {
  const top = Math.max(1, ...days.flatMap((day) => [day.points ?? 0, day.opponentPoints ?? 0]));
  const width = (value: number | null) => `${((value ?? 0) / top) * 100}%`;
  const them = opponent ? `#${opponent}` : t("Opponent", "Суперник");
  const value = (points: number | null, won: boolean) =>
    points == null ? (
      <span className="dim">–</span>
    ) : (
      <span className={won ? "kvk-val won" : "kvk-val"}>
        {won && <span className="visually-hidden">{t("won the day: ", "виграло день: ")}</span>}
        {compact(points)}
      </span>
    );
  return (
    <table className="kvk-days">
      <caption className="visually-hidden">{t(`Preparation points by day, #${kingdom} against ${them}`, `Очки підготовки по днях, #${kingdom} проти ${them}`)}</caption>
      <thead>
        <tr>
          <th scope="col" className="num">#{kingdom}</th>
          <th scope="col" aria-hidden="true" />
          <th scope="col" className="kvk-mid">{t("Day", "День")}</th>
          <th scope="col" aria-hidden="true" />
          <th scope="col">{them}</th>
        </tr>
      </thead>
      <tbody>
        {days.map((day) => (
          <tr key={day.day}>
            <td className="num">{value(day.points, day.leader === kingdom)}</td>
            <td className="kvk-bar ours" aria-hidden="true">
              <i style={{ width: width(day.points) }} />
            </td>
            <th scope="row" className="kvk-mid">{num(day.day)}</th>
            <td className="kvk-bar theirs" aria-hidden="true">
              <i style={{ width: width(day.opponentPoints) }} />
            </td>
            <td>{value(day.opponentPoints, day.leader != null && day.leader !== kingdom)}</td>
          </tr>
        ))}
      </tbody>
      <tfoot>
        <tr>
          <td className="num">{value(total[0], total[0] > total[1])}</td>
          <td aria-hidden="true" />
          <th scope="row" className="kvk-mid">{t("Total", "Разом")}</th>
          <td aria-hidden="true" />
          <td>{value(total[1], total[1] > total[0])}</td>
        </tr>
      </tfoot>
    </table>
  );
}

/** The best players of a preparation day, each kingdom's first ten side by side. */
function DayTops({ details, kingdom }: { details: KvkDetails; kingdom: number }) {
  const boardDays = Object.keys(details.boards)
    .map(Number)
    .filter((day) => details.boards[String(day)]?.entries.length)
    .sort((a, b) => a - b);
  const [picked, setPicked] = useState<number | null>(null);
  const day = picked != null && boardDays.includes(picked) ? picked : (boardDays[boardDays.length - 1] ?? null);
  if (day == null) return null;
  const board = details.boards[String(day)];
  const opponent = details.opponent;

  return (
    <div className="kvk-tops">
      <div className="kvk-tops-head">
        <h3>
          {t(`Top players, day ${day}`, `Найкращі гравці, ${day}-й день`)} {!board.final && <Tag tone="warn">{t("still running", "ще триває")}</Tag>}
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
        {[kingdom, opponent].map((side) => (
          <TopList
            key={String(side)}
            title={side === kingdom ? `#${kingdom}` : side ? `#${side}` : t("Opponent", "Суперник")}
            note={side === kingdom ? t("our kingdom", "наше королівство") : null}
            entries={board.entries.filter((row) => row.kingdom === side).slice(0, SIDE_TOP)}
          />
        ))}
      </div>
      <p className="kvk-note">
        {t("The number before a name is the player's place among both kingdoms that day.", "Число перед іменем — місце гравця серед обох королівств того дня.")}
      </p>
    </div>
  );
}

function TopList({ title, note, entries }: { title: string; note: string | null; entries: KvkBoardEntry[] }) {
  return (
    <div className="kvk-top">
      <h4>
        {title} {note && <span className="dim">{note}</span>}
      </h4>
      {entries.length === 0 ? (
        <p className="dim">{t("No one from this kingdom made the top that day.", "Ніхто з цього королівства не потрапив до топу того дня.")}</p>
      ) : (
        <ol>
          {entries.map((row) => (
            <li key={row.uid}>
              <span className="kvk-rank">{num(row.rank)}</span>
              <span className="kvk-who">
                {row.tag && <span className="dim">[{row.tag}] </span>}
                {row.name ?? t(`Player ${row.uid}`, `Гравець ${row.uid}`)}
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
  if (count === 1) return match[1] === "W" ? t("Won the last one.", "Останню виграло.") : t("Lost the last one.", "Останню програло.");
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
  const columns = historyColumns(record.history);

  const stat = (label: string, value: number, of: number, note: string | null) => (
    <div>
      <dt>{label}</dt>
      <dd>
        <span className="kvk-figure">{num(value)}</span> <span className="kvk-of">{t(`of ${num(of)}`, `з ${num(of)}`)}</span>
        {note && <span className="kvk-stat-note">{note}</span>}
      </dd>
    </div>
  );

  return (
    <section className="section kvk-record" aria-labelledby="kvk-record">
      <div className="section-head">
        <h2 id="kvk-record">{t("Every KvK", "Усі KvK")}</h2>
        <span className="count">
          {first
            ? t(`${num(record.matchCount)} since ${gameDay(first)}`, `${num(record.matchCount)} з ${gameDay(first)}`)
            : num(record.matchCount)}
        </span>
      </div>
      <FormMarks matches={oldestFirst} streak={streak} />
      <dl className="kvk-stats">
        {stat(t("Castle battles won", "Виграні битви за замок"), record.wins, decided, decided ? pct(record.winRate) : null)}
        {stat(t("Preparations won", "Виграні підготовки"), record.prepWins, prepDecided, prepDecided ? pct(record.prepWinRate) : null)}
        {stat(t("Castles taken", "Захоплені замки"), record.castleCaptures, record.attacks, t("when attacking", "в атаці"))}
        {stat(t("Castles held", "Утримані замки"), record.defensesHeld, record.defenses, t("when defending", "в обороні"))}
      </dl>
      <div className="kvk-history">
        <Table label={t("KvK history", "Історія KvK")} columns={columns} rows={record.history} rowKey={(match) => `${match.season}-${match.opponent}-${match.date}`} initialSort={{ key: "date", descending: true }} />
      </div>
      <p className="kvk-note">
        {t(
          "The history is kingshot.net's; preparation points and the daily tops come from the KingShot Data API.",
          "Історія — з kingshot.net; очки підготовки й топи днів — з KingShot Data API.",
        )}
      </p>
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
  { key: "losses", label: t("Castle battles lost", "Програні битви за замок"), hint: t("fewer is better", "менше — краще"), value: field("losses"), format: num },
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
  const example = suggestion && suggestion !== kingdom ? suggestion : kingdom === 1 ? 2 : kingdom - 1;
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
          placeholder={t(`Kingdom number, e.g. ${example}`, `Номер королівства, напр. ${example}`)}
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
        <p className="kvk-note">
          {suggestion && suggestion !== kingdom ? (
            <>
              {t("Compare with ", "Порівняйте з ")}
              <button
                type="button"
                className="link-button"
                onClick={() => {
                  setTyped(String(suggestion));
                  onPick(String(suggestion));
                }}
              >
                #{suggestion}
              </button>
              {suggestionRunning
                ? t(
                    ", this KvK's opponent, or enter any other kingdom to see both records side by side and every time they met.",
                    ", суперником цього KvK, або введіть будь-яке інше королівство, щоб побачити обидва підсумки поруч і всі їхні зустрічі.",
                  )
                : t(
                    ", the last opponent, or enter any other kingdom to see both records side by side and every time they met.",
                    ", останнім суперником, або введіть будь-яке інше королівство, щоб побачити обидва підсумки поруч і всі їхні зустрічі.",
                  )}
            </>
          ) : (
            t(
              "Enter the kingdom you meet next, or any other, to see both records side by side and every time they met.",
              "Введіть королівство наступного суперника чи будь-яке інше, щоб побачити обидва підсумки поруч і всі їхні зустрічі.",
            )
          )}
        </p>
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
        {t(
          `Categories where each kingdom is ahead, out of ${categories}; a tie counts for neither. The better figure is marked, as on the /kvk card in Discord.`,
          `Категорії, де кожне королівство попереду, з ${categories}; нічия не йде нікому. Краще значення позначене, як на картці /kvk у Discord.`,
        )}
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
        <>
          <p className="kvk-note">
            {t(`#${a.kingdom} won ${num(head.winsA)}, #${b.kingdom} won ${num(head.winsB)}.`, `#${a.kingdom} виграло ${num(head.winsA)}, #${b.kingdom} виграло ${num(head.winsB)}.`)}
          </p>
          <div className="kvk-history">
            <Table label={t("Their meetings", "Їхні зустрічі")} columns={historyColumns(head.matches)} rows={head.matches} rowKey={(match) => `${match.season}-${match.date}`} initialSort={{ key: "date", descending: true }} />
          </div>
        </>
      )}
    </>
  );
}
