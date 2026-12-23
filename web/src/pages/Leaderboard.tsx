// The game's rankings (the top 100) of the server's kingdom, as /leaderboard shows them in
// Discord, and those of the special events that run now or ended lately. Read-only, for every
// member.
//
// One list, read from the top: the first three large, the rest as rows with a quiet bar
// for the size of each score and how far each is behind the one above. The visitor's own
// accounts (by Governor ID) are marked, and a line above says where they stand.
import { useSearchParams } from "react-router";

import type { EventRanking, EventRankings, PlayerList, Ranking } from "../types";
import { useApi } from "../api";
import { Empty, Failure, Loading, PlayerName } from "../components/bits";
import { Button } from "../components/ui";
import { compact, num, onClock, ordinal, plural, scoreText, shownName, zoneLabel } from "../format";
import { GameStatus, GameUnavailable, NoKingdom, type GameProblemWords, useGameData } from "../game";
import { LOCALE, t } from "../i18n";
import { useScope } from "../me";
import "./rankings.css";

type Entry = Ranking["entries"][number];
type GameState<Data> = ReturnType<typeof useGameData<Data>>;

const DEFAULT_BOARD = "3";
// Alliance Kills: an older link to it opens the first ranking.
const GONE_BOARD = "2";
const TOWN_CENTER_BOARD = 5;
// An event's ranking is drawn like the others; it has no number of its own among them.
const EVENT_BOARD = 0;

/**
 * The rankings' names and their score words in both languages. The API names them in
 * English, as the game does; the event towers and trials keep the game's own names, and so do
 * the special events, as on the Calendar page.
 */
const BOARD_WORDS: Record<number, { name?: [string, string]; unit: [string, string] }> = {
  3: { name: ["Personal Power", "Особиста сила"], unit: ["Power", "Сила"] },
  4: { name: ["Kill Count", "Убивства"], unit: ["Kills", "Убивства"] },
  1: { name: ["Alliance Power", "Сила альянсу"], unit: ["Power", "Сила"] },
  5: { name: ["Town Center Level", "Рівень Ратуші"], unit: ["Level", "Рівень"] },
  19: { name: ["Transfer Score", "Очки переселення"], unit: ["Score", "Очки"] },
  9: { name: ["Troops Power", "Сила військ"], unit: ["Power", "Сила"] },
  8: { name: ["Heroes' Total Power", "Сила всіх героїв"], unit: ["All heroes", "Усі герої"] },
  7: { name: ["Hero Power", "Сила героя"], unit: ["Strongest hero", "Найсильніший герой"] },
  13: { name: ["Hero Gear Power", "Сила спорядження героїв"], unit: ["Power", "Сила"] },
  14: { name: ["Governor Gear Power", "Сила спорядження правителя"], unit: ["Power", "Сила"] },
  15: { name: ["Governor Charm Power", "Сила амулетів правителя"], unit: ["Power", "Сила"] },
  16: { name: ["Total Pet Power", "Сила улюбленців"], unit: ["Pet power", "Сила улюбленців"] },
  29: { unit: ["Master power", "Сила майстра"] },
  18: { name: ["Island Prosperity", "Процвітання острова"], unit: ["Prosperity", "Процвітання"] },
  6: { unit: ["Stage", "Етап"] },
  20: { unit: ["Stages", "Етапи"] },
  21: { unit: ["Stages", "Етапи"] },
  22: { unit: ["Stages", "Етапи"] },
  23: { unit: ["Stages", "Етапи"] },
  24: { unit: ["Stages", "Етапи"] },
  25: { unit: ["Stages", "Етапи"] },
  26: { unit: ["Stages", "Етапи"] },
  [EVENT_BOARD]: { unit: ["Points", "Очки"] },
};

const boardName = (type: number, fallback: string): string => {
  const name = BOARD_WORDS[type]?.name;
  return name ? t(name[0], name[1]) : fallback;
};

const unitWord = (type: number, fallback: string): string => {
  const unit = BOARD_WORDS[type]?.unit;
  return unit ? t(unit[0], unit[1]) : fallback.charAt(0).toUpperCase() + fallback.slice(1);
};

const nameKey = (name: string): string => name.trim().toLocaleLowerCase();

/** How a ranking's scores are read: whether they can be drawn and subtracted. */
interface Reading {
  bars: boolean;
  gaps: boolean;
  top: number;
  exact: boolean;
}

function reading(ranking: Ranking): Reading {
  const values = ranking.entries.map((entry) => entry.value).filter((value): value is number => value !== null);
  const top = Math.max(...values, 0);
  // A Town Center level has steps (TG3-4), not amounts: nothing to draw or subtract.
  const amounts = ranking.board !== TOWN_CENTER_BOARD;
  return {
    bars: amounts && values.length > 0 && top > 0,
    gaps: amounts && values.length > 1,
    top,
    // Scores the bot writes whole (3,019 stages) are subtracted whole; the rest as the game
    // shortens them (151.2M).
    exact: ranking.entries.every((entry) => !/[KMB]$/.test(entry.text)),
  };
}

/** A score in the page's language, as the gaps beside it are written (format.ts scoreText). */
const score = (entry: Entry, ranking: Ranking, read: Reading): string => scoreText(entry, { townCenter: ranking.board === TOWN_CENTER_BOARD, exact: read.exact });

/** How far an entry is behind the one above it; null when that can't be told. */
function gapTo(entry: Entry, above: Entry | undefined, read: Reading): { text: string; tied: boolean } | null {
  if (!read.gaps || !above || entry.value === null || above.value === null) return null;
  const gap = above.value - entry.value;
  if (gap <= 0) return { text: t("tied", "нарівні"), tied: true };
  return { text: read.exact ? num(gap) : compact(gap), tied: false };
}

// The hyphen of "2‑го" and "12‑му" in Ukrainian: one a line can't be broken after.
const HYPHEN = "\u2011";

/** "151M behind 1st" under a place on the podium; the place is never alone on a second line. */
function behind(gap: { text: string; tied: boolean }, above: Entry): string {
  if (gap.tied) return t(`tied with\u00a0${ordinal(above.rank)}`, `нарівні з\u00a0${num(above.rank)}${HYPHEN}м`);
  return t(`${gap.text} behind\u00a0${ordinal(above.rank)}`, `${gap.text} до\u00a0${num(above.rank)}${HYPHEN}го`);
}

// Game days run from 00:00 UTC, and an event ends when the day after its last one begins.
const gameDays = new Intl.DateTimeFormat(LOCALE, { day: "numeric", month: "short", timeZone: "UTC" });
/** "Officer Project, 23–24 Dec": the same event may be there twice, on other days. */
const eventLabel = (event: EventRanking): string => `${event.name}, ${gameDays.formatRange(new Date(event.start), new Date(Date.parse(event.end) - 1))}`;

// How the menu tells an event from a ranking's number.
const EVENT_CHOICE = "event:";

export function LeaderboardPage() {
  const scope = useScope();
  const [params, setParams] = useSearchParams();
  const asked = params.get("board");
  const board = asked === null || asked === GONE_BOARD ? DEFAULT_BOARD : asked;
  const event = params.get("event");
  const rankings = useGameData<Ranking>(event === null ? `${scope.api}/leaderboard?${new URLSearchParams({ board })}` : null);
  // One answer has every event, so choosing another one asks for nothing. When it can't be had
  // the page is the rankings alone.
  const events = useGameData<EventRankings>(`${scope.api}/event-boards`);
  const eventRankings = events.data?.data?.events ?? [];

  // Either answer names the kingdom and the rankings to choose from.
  const known = rankings.data ?? events.data;
  const boards = known?.boards ?? [];
  const chosen = boards.find((option) => String(option.type) === board);
  // The visitor's own accounts: their rows are marked by Governor ID. A copy saved before the
  // IDs were kept has only names, and there a name stands for one player of the kingdom.
  const kingdom = known?.kingdom ?? null;
  const ownWanted = kingdom !== null && (event !== null || (chosen !== undefined && !chosen.alliance));
  const own = useApi<PlayerList>(ownWanted ? `${scope.api}/players?mine=true&limit=200` : null);
  const accounts = ownWanted ? (own.data?.rows ?? []) : [];
  const ownIds = new Set(accounts.map((row) => row.playerId));
  const ownNames = new Set(accounts.flatMap((row) => (row.name && row.kingdom === String(kingdom) ? [nameKey(row.name)] : [])));
  const isOwn = (entry: Entry) => (entry.playerId === undefined ? ownNames.has(nameKey(entry.name)) : ownIds.has(entry.playerId));
  const ownChecked = ownWanted && own.data !== undefined;

  const choice = event === null ? board : EVENT_CHOICE + event;
  const choose = (value: string) => setParams(value.startsWith(EVENT_CHOICE) ? { event: value.slice(EVENT_CHOICE.length) } : { board: value }, { replace: true });
  const boardOptions = boards.map((option) => (
    <option key={option.type} value={String(option.type)}>
      {boardName(option.type, option.name)}
    </option>
  ));

  return (
    <main className="page rankings-page">
      <div className="page-head">
        <div>
          <h1>{t("Rankings", "Рейтинги")}</h1>
          {kingdom !== null && <p>{t(`Kingdom ${kingdom}.`, `Королівство ${kingdom}.`)}</p>}
        </div>
      </div>
      {known && !known.kingdom ? (
        <NoKingdom />
      ) : (
        <>
          {known && (
            <div className="toolbar">
              <select className="field" aria-label={t("Ranking", "Рейтинг")} value={choice} onChange={(change) => choose(change.target.value)}>
                {/* The address names an event that is not in the list, or not yet. */}
                {event !== null && !eventRankings.some((one) => one.key === event) && <option value={choice}>{t("Event ranking", "Рейтинг події")}</option>}
                {eventRankings.length > 0 ? (
                  <>
                    <optgroup label={t("Events", "Події")}>
                      {eventRankings.map((one) => (
                        <option key={one.key} value={EVENT_CHOICE + one.key}>
                          {eventLabel(one)}
                        </option>
                      ))}
                    </optgroup>
                    <optgroup label={t("Kingdom rankings", "Рейтинги королівства")}>{boardOptions}</optgroup>
                  </>
                ) : (
                  boardOptions
                )}
              </select>
            </div>
          )}
          {event === null ? <Board state={rankings} board={Number(board)} isOwn={isOwn} ownChecked={ownChecked} /> : <EventBoard state={events} event={event} isOwn={isOwn} ownChecked={ownChecked} />}
        </>
      )}
    </main>
  );
}

/** Whose rows are the visitor's, and whether that is known yet. */
interface Own {
  isOwn: (entry: Entry) => boolean;
  ownChecked: boolean;
}

/** The ranking itself, or what stands in its place while there is none. */
function Board({ state, board, isOwn, ownChecked }: { state: GameState<Ranking>; board: number } & Own) {
  const { data, error, loading, waitedTooLong, reload: retry } = state;
  if (!data) return error ? <Failure message={error} retry={retry} /> : <Loading lines={10} />;
  const ranking = data.data;

  if (!ranking) {
    if (data.refreshing && !waitedTooLong) {
      return (
        <>
          <GameStatus data={data} waitedTooLong={waitedTooLong} retry={retry} loading={loading} />
          <Loading lines={10} />
        </>
      );
    }
    return <GameUnavailable data={data} waitedTooLong={waitedTooLong} retry={retry} loading={loading} words={RANKING_WORDS} />;
  }

  // While another ranking loads, the last one stays, dimmed, rather than jumping away.
  const outdated = ranking.board !== board;

  return (
    <>
      {/* The age of the numbers, not of the copy: the source reads a ranking in the game once a day at most. */}
      <GameStatus data={{ ...data, fetchedAt: ranking.fetchedAt ?? data.fetchedAt }} waitedTooLong={waitedTooLong} retry={retry} loading={loading} />
      {ranking.entries.length === 0 ? (
        <Empty
          title={t("This ranking is empty right now", "Цей рейтинг зараз порожній")}
          actions={
            <Button busy={loading} onClick={retry}>
              {t("Check again", "Перевірити ще раз")}
            </Button>
          }
        >
          {t("Seasonal rankings are empty between seasons. Pick another ranking above.", "Сезонні рейтинги порожні між сезонами. Оберіть інший рейтинг вище.")}
        </Empty>
      ) : (
        <Standings ranking={ranking} stale={outdated && loading} isOwn={isOwn} ownChecked={ownChecked && !outdated} />
      )}
    </>
  );
}

/** The ranking of one event, or what stands in its place while it is not here. */
function EventBoard({ state, event: key, isOwn, ownChecked }: { state: GameState<EventRankings>; event: string } & Own) {
  const { data, error, loading, waitedTooLong, reload: retry } = state;
  if (!data) return error ? <Failure message={error} retry={retry} /> : <Loading lines={10} />;
  const event = data.data?.events.find((one) => one.key === key);
  const status = <GameStatus data={data} waitedTooLong={waitedTooLong} retry={retry} loading={loading} />;

  if (!event) {
    if (data.refreshing && !waitedTooLong) {
      return (
        <>
          {status}
          <Loading lines={10} />
        </>
      );
    }
    if (!data.data || data.error || waitedTooLong) {
      return <GameUnavailable data={data} waitedTooLong={waitedTooLong} retry={retry} loading={loading} words={RANKING_WORDS} />;
    }
    return (
      <Empty title={t("This event's ranking is not here", "Рейтингу цієї події тут немає")}>
        {t("Rankings of events are kept for about a week after the event ends. Pick another one above.", "Рейтинги подій доступні близько тижня після завершення події. Оберіть інший рейтинг вище.")}
      </Empty>
    );
  }

  return (
    <>
      {/* How old the ranking is stands in the line under it; the copy is told of only when a new one is awaited or failed. */}
      {(data.refreshing || data.error) && status}
      <p className="event-facts">{eventFacts(event, data.data!.kingdom, data.timeZone)}</p>
      <Standings
        ranking={{ board: EVENT_BOARD, name: event.name, unit: "points", alliance: false, kingdom: data.data!.kingdom, entries: event.entries }}
        isOwn={isOwn}
        ownChecked={ownChecked}
      />
    </>
  );
}

/** When the ranking was read and what it says about the results, in a few sentences. */
function eventFacts(event: EventRanking, kingdom: number, zone: string): string {
  const end = onClock(event.end, zone);
  // The clock is named once, after the first time in the text.
  const onServer = (iso: string) => t(`${onClock(iso, zone)} server time (${zoneLabel(zone, iso)})`, `${onClock(iso, zone)} за часом сервера (${zoneLabel(zone, iso)})`);
  const facts: string[] = [];
  if (event.final) {
    facts.push(t(`Final results. The event ended ${onServer(event.end)}.`, `Остаточні результати. Подія завершилася ${onServer(event.end)}.`));
  } else {
    const read = event.capturedAt;
    if (read) facts.push(t(`As of ${onServer(read)}.`, `Станом на ${onServer(read)}.`));
    const until = read ? end : onServer(event.end);
    facts.push(
      Date.parse(event.end) > Date.now()
        ? t(`The event runs until ${until}.`, `Подія триває до ${until}.`)
        : t(`The event ended ${until}. The final places may differ.`, `Подія завершилася ${until}. Остаточні місця можуть відрізнятися.`),
    );
  }
  if (event.top200 !== null) facts.push(t(`Score needed for the top 200: ${num(event.top200)}.`, `Очки, потрібні для топ-200: ${num(event.top200)}.`));
  if (event.ownPlayersOnly) {
    facts.push(
      t(
        `The game ranks several kingdoms together here. These are the players of kingdom ${kingdom} and their places among themselves.`,
        `Тут гра ставить в один рейтинг кілька королівств. Показано гравців королівства ${kingdom} та їхні місця між собою.`,
      ),
    );
  }
  return facts.join(" ");
}

/** A ranking with rows: the first three large, the rest as a table. `stale`: another one is on its way. */
function Standings({ ranking, stale = false, isOwn, ownChecked }: { ranking: Ranking; stale?: boolean } & Own) {
  const entries = ranking.entries;
  const read = reading(ranking);
  const unit = unitWord(ranking.board, ranking.unit);
  const mine = ownChecked ? entries.filter(isOwn) : [];
  const isMine = (entry: Entry) => mine.includes(entry);
  const places = plural(entries.length, ["place", "places"], ["місце", "місця", "місць"]);

  return (
    <section className={stale ? "standings stale" : "standings"} aria-busy={stale} aria-labelledby="ranking-title">
      <h2 id="ranking-title" className="visually-hidden">
        {boardName(ranking.board, ranking.name)}, {t(`kingdom ${ranking.kingdom}`, `королівство ${ranking.kingdom}`)}
      </h2>
      {ownChecked && <WhereYouStand entries={entries} mine={mine} ranking={ranking} read={read} />}
      <ol className="podium">
        {entries.slice(0, 3).map((entry, index) => {
          const above = entries[index - 1];
          const gap = gapTo(entry, above, read);
          return (
            <li key={`${entry.rank}-${entry.name}`} className={isMine(entry) ? "place mine" : "place"}>
              <span className="place-rank" aria-label={t(`Rank ${entry.rank}`, `Місце ${entry.rank}`)}>
                {num(entry.rank)}
              </span>
              <span className="place-who">
                <Name entry={entry} alliance={ranking.alliance} />
                {isMine(entry) && <YourMark />}
              </span>
              <span className="place-score">
                <b>{score(entry, ranking, read)}</b>
                {/* Once is enough: the column under the three is headed with the same word. */}
                {index === 0 && entry.value !== null && <span className="place-unit"> {unit.toLocaleLowerCase()}</span>}
              </span>
              {gap && <span className="place-gap">{behind(gap, above)}</span>}
            </li>
          );
        })}
      </ol>
      {entries.length > 3 && (
        <table className={read.bars ? "standings-list with-bars" : "standings-list"}>
          <thead>
            <tr>
              <th className="rank" scope="col">
                <span className="visually-hidden">{t("Rank", "Місце")}</span>#
              </th>
              <th className="name-cell" scope="col">
                {ranking.alliance ? t("Alliance", "Альянс") : t("Player", "Гравець")}
              </th>
              {read.bars && <th className="size" aria-hidden="true" />}
              <th className="num score" scope="col">
                {unit}
              </th>
              {read.gaps && (
                <th className="num gap" scope="col" title={t("How far behind the one above", "На скільки позаду попереднього")}>
                  {t("Behind", "Позаду")}
                </th>
              )}
            </tr>
          </thead>
          <tbody>
            {entries.slice(3).map((entry, index) => {
              const above = entries[index + 2];
              const gap = gapTo(entry, above, read);
              const share = read.bars && entry.value !== null ? Math.max(entry.value, 0) / read.top : 0;
              return (
                <tr key={`${entry.rank}-${entry.name}`} className={isMine(entry) ? "mine" : undefined}>
                  <td className="rank">{num(entry.rank)}</td>
                  <td className="name-cell">
                    <span className="name-line">
                      <Name entry={entry} alliance={ranking.alliance} />
                      {isMine(entry) && <YourMark />}
                    </span>
                  </td>
                  {read.bars && (
                    <td className="size" aria-hidden="true">
                      <i style={{ width: `${share * 100}%` }} />
                    </td>
                  )}
                  <td className="num score">{score(entry, ranking, read)}</td>
                  {read.gaps && <td className={gap && !gap.tied ? "num gap" : "num gap dim"}>{gap ? gap.text : "–"}</td>}
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
      {entries.length < 100 && entries.length > 3 && <p className="standings-end">{t(`There are only ${places} in this ranking.`, `У цьому рейтингу лише ${places}.`)}</p>}
    </section>
  );
}

/** A tag and a name, the tag apart so names line up. */
function Name({ entry, alliance }: { entry: Entry; alliance: boolean }) {
  return (
    <span className="entry-name">
      <span className="entry-tag" aria-hidden={entry.tag ? undefined : true}>
        {entry.tag ? (
          <>
            <span className="visually-hidden">[</span>
            {entry.tag}
            <span className="visually-hidden">] </span>
          </>
        ) : null}
      </span>
      {shownName(entry.name) ? (
        <span className="entry-text" title={entry.name}>
          <PlayerName name={entry.name} />
        </span>
      ) : (
        <span className="entry-text dim">{alliance ? t("alliance name unknown", "назва альянсу невідома") : t("No name", "Без імені")}</span>
      )}
    </span>
  );
}

function YourMark() {
  return <span className="your-mark">{t("you", "ви")}</span>;
}

/** Where the visitor's accounts stand, above the list. Said only when one of them is in it. */
function WhereYouStand({ entries, mine, ranking, read }: { entries: Entry[]; mine: Entry[]; ranking: Ranking; read: Reading }) {
  if (mine.length === 0) return null;
  const best = mine[0];
  const above = entries[entries.indexOf(best) - 1];
  const gap = gapTo(best, above, read);
  const others = mine.length - 1;
  // The names stand in the sentence with their own direction, as <PlayerName> gives it elsewhere.
  const isolated = (entry: Entry): string | null => {
    const name = shownName(entry.name);
    return name && `\u2068${name}\u2069`;
  };
  const who = isolated(best) ?? t("Your account", "Ваш акаунт");
  const value = score(best, ranking, read);
  let first: string;
  if (best.rank === 1) first = t(`${who} leads this ranking with ${value}.`, `${who} очолює цей рейтинг: ${value}.`);
  else if (gap && !gap.tied)
    first = t(
      `${who} is ${ordinal(best.rank)} with ${value}, ${gap.text} behind ${isolated(above) ?? ordinal(above.rank)}.`,
      `${who} на ${num(best.rank)}${HYPHEN}му місці (${value}), відстає від ${isolated(above) ?? `${num(above.rank)}${HYPHEN}го місця`} на ${gap.text}.`,
    );
  else first = t(`${who} is ${ordinal(best.rank)} with ${value}.`, `${who} на ${num(best.rank)}${HYPHEN}му місці (${value}).`);
  return (
    <p className="where-you-stand">
      <span className="your-mark" aria-hidden="true" />
      <span>
        {first}
        {others > 0 &&
          ` ${t(
            others === 1 ? "One more of your accounts is in the list, marked below." : `${others} more of your accounts are in the list, marked below.`,
            others === 1 ? "Ще один ваш акаунт є в списку, його позначено нижче." : `Ще ${plural(others, ["", ""], ["ваш акаунт", "ваші акаунти", "ваших акаунтів"])} є в списку, їх позначено нижче.`,
          )}`}
      </span>
    </p>
  );
}

// The rankings' words for `GameUnavailable`; the bot's own troubles read the same everywhere.
const RANKING_WORDS: GameProblemWords = {
  not_tracked: [
    t("No rankings for this kingdom", "Немає рейтингів цього королівства"),
    t("Jeabslist, where the bot takes them from, does not know the kingdom. Check its number in the server's settings.", "Jeabslist, звідки бот їх бере, не знає такого королівства. Перевірте його номер у налаштуваннях сервера."),
  ],
  empty: [
    t("This ranking is empty right now", "Цей рейтинг зараз порожній"),
    t("Seasonal rankings are empty between seasons. Pick another ranking above.", "Сезонні рейтинги порожні між сезонами. Оберіть інший рейтинг вище."),
  ],
  unavailable: [
    t("The game didn't answer", "Гра не відповіла"),
    t("The bot could not get this ranking from the game right now. Try again in a minute.", "Бот не зміг зараз отримати цей рейтинг із гри. Спробуйте ще раз за хвилину."),
  ],
};
