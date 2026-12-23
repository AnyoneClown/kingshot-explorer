// The game's rankings (the top 100) of the server's kingdom or of all kingdoms, as /leaderboard
// shows them in Discord. Read-only, for every member.
//
// One list, read from the top: the first three large, the rest as rows with a quiet bar
// for the size of each score and how far each is behind the one above. The visitor's own
// accounts (by name, in their kingdom) are marked, and a line above says where they stand.
import { Link, useSearchParams } from "react-router";

import type { GameData, PlayerList, Ranking } from "../types";
import { useApi } from "../api";
import { Empty, Failure, Loading, PlayerName } from "../components/bits";
import { usePhone } from "../components/media";
import { Button } from "../components/ui";
import { compact, num, plural, scoreText, shownName } from "../format";
import { GameStatus, GameUnavailable, type GameProblemWords, useGameData } from "../game";
import { t } from "../i18n";
import { useScope } from "../me";
import "./rankings.css";

type Entry = Ranking["entries"][number];

const DEFAULT_BOARD = "3";
const TOWN_CENTER_BOARD = 5;

/**
 * The rankings' names and their score words in both languages. The API names them in
 * English, as the game does; the event towers and trials keep the game's own names.
 */
const BOARD_WORDS: Record<number, { name?: [string, string]; unit: [string, string] }> = {
  3: { name: ["Personal Power", "Особиста сила"], unit: ["Power", "Сила"] },
  4: { name: ["Kill Count", "Убивства"], unit: ["Kills", "Убивства"] },
  1: { name: ["Alliance Power", "Сила альянсу"], unit: ["Power", "Сила"] },
  2: { name: ["Alliance Kills", "Убивства альянсу"], unit: ["Kills", "Убивства"] },
  5: { name: ["Town Center Level", "Рівень Ратуші"], unit: ["Level", "Рівень"] },
  8: { name: ["Heroes' Total Power", "Сила всіх героїв"], unit: ["All heroes", "Усі герої"] },
  7: { name: ["Hero Power", "Сила героя"], unit: ["Strongest hero", "Найсильніший герой"] },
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
};

const boardName = (type: number, fallback: string): string => {
  const name = BOARD_WORDS[type]?.name;
  return name ? t(name[0], name[1]) : fallback;
};

const unitWord = (type: number, fallback: string): string => {
  const unit = BOARD_WORDS[type]?.unit;
  return unit ? t(unit[0], unit[1]) : fallback.charAt(0).toUpperCase() + fallback.slice(1);
};

/** "1st", "2nd", "3rd", "11th". */
function ordinal(rank: number): string {
  const tens = rank % 100;
  const suffix = tens >= 11 && tens <= 13 ? "th" : ({ 1: "st", 2: "nd", 3: "rd" } as Record<number, string>)[rank % 10] ?? "th";
  return `${num(rank)}${suffix}`;
}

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

export function LeaderboardPage() {
  const scope = useScope();
  const phone = usePhone();
  const [params, setParams] = useSearchParams();
  const board = params.get("board") ?? DEFAULT_BOARD;
  const everywhere = params.get("scope") === "all";
  const query = new URLSearchParams({ board, ...(everywhere ? { scope: "all" } : {}) });
  const { data, error, reload, loading, waitedTooLong } = useGameData<Ranking>(`${scope.api}/leaderboard?${query}`);

  const pick = (changes: Record<string, string | null>) => {
    const next = new URLSearchParams(params);
    for (const [name, value] of Object.entries(changes)) {
      if (value === null) next.delete(name);
      else next.set(name, value);
    }
    setParams(next, { replace: true });
  };

  const boards = data?.boards ?? [];
  const chosen = boards.find((option) => String(option.type) === board);
  // The visitor's own accounts in the server's kingdom: their rows are marked by name. Only
  // on players' rankings of that kingdom, where a name stands for one player.
  const kingdom = data?.kingdom ?? null;
  const ownWanted = !everywhere && kingdom !== null && chosen !== undefined && !chosen.alliance;
  const own = useApi<PlayerList>(ownWanted ? `${scope.api}/players?mine=true&kingdom=${kingdom}&limit=200` : null);
  const ownNames = new Set(ownWanted ? (own.data?.rows ?? []).flatMap((row) => (row.name ? [nameKey(row.name)] : [])) : []);

  return (
    <main className="page rankings-page">
      <div className="page-head">
        <h1>{t("Rankings", "Рейтинги")}</h1>
      </div>
      {error && !data ? (
        <Failure message={error} retry={reload} />
      ) : !data ? (
        <Loading lines={10} />
      ) : (
        <>
          <div className="toolbar rankings-choice">
            <select className="field" aria-label={t("Ranking", "Рейтинг")} value={board} onChange={(event) => pick({ board: event.target.value })}>
              {boards.map((option) => (
                <option key={option.type} value={String(option.type)}>
                  {boardName(option.type, option.name)}
                </option>
              ))}
            </select>
            <select
              className="field"
              aria-label={t("Which kingdoms", "Які королівства")}
              value={everywhere ? "all" : "kingdom"}
              onChange={(event) => pick({ scope: event.target.value === "all" ? "all" : null })}
            >
              {/* As players write it: on a phone the word would push the number out of the box. */}
              <option value="kingdom">{data.kingdom ? (phone ? `#${data.kingdom}` : t(`Kingdom ${data.kingdom}`, `Королівство ${data.kingdom}`)) : t("The server's kingdom", "Королівство сервера")}</option>
              <option value="all">{t("All kingdoms", "Усі королівства")}</option>
            </select>
          </div>
          {!everywhere && !data.kingdom ? (
            <NoKingdomHere onAll={() => pick({ scope: "all" })} />
          ) : (
            <Board data={data} board={Number(board)} everywhere={everywhere} loading={loading} waitedTooLong={waitedTooLong} retry={reload} ownNames={ownNames} ownChecked={ownWanted && own.data !== undefined} />
          )}
        </>
      )}
    </main>
  );
}

/** The ranking itself, or what stands in its place while there is none. */
function Board({
  data,
  board,
  everywhere,
  loading,
  waitedTooLong,
  retry,
  ownNames,
  ownChecked,
}: {
  data: GameData<Ranking>;
  board: number;
  everywhere: boolean;
  loading: boolean;
  waitedTooLong: boolean;
  retry: () => void;
  ownNames: Set<string>;
  ownChecked: boolean;
}) {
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
  const outdated = ranking.board !== board || everywhere !== (ranking.kingdom === null);
  const entries = ranking.entries;
  const read = reading(ranking);
  const unit = unitWord(ranking.board, ranking.unit);
  const mine = ownChecked && !outdated ? entries.filter((entry) => ownNames.has(nameKey(entry.name))) : [];
  const isMine = (entry: Entry) => mine.includes(entry);
  const places = plural(entries.length, ["place", "places"], ["місце", "місця", "місць"]);

  return (
    <>
      <GameStatus data={data} waitedTooLong={waitedTooLong} retry={retry} loading={loading} />
      {entries.length === 0 ? (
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
        <section className={outdated && loading ? "standings stale" : "standings"} aria-busy={outdated && loading} aria-labelledby="ranking-title">
          <h2 id="ranking-title" className="visually-hidden">
            {boardName(ranking.board, ranking.name)}
            {ranking.kingdom ? `, ${t(`kingdom ${ranking.kingdom}`, `королівство ${ranking.kingdom}`)}` : `, ${t("all kingdoms", "усі королівства")}`}
          </h2>
          {ownChecked && !outdated && <WhereYouStand entries={entries} mine={mine} ranking={ranking} read={read} />}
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
          {entries.length < 100 && entries.length > 3 && (
            <p className="standings-end">
              {t(`The game shows only ${places} in this ranking.`, `У цьому рейтингу гра показує лише ${places}.`)}
            </p>
          )}
        </section>
      )}
    </>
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
        <span className="entry-text dim">{alliance ? t("alliance name unknown", "назва альянсу невідома") : t("name unknown", "ім'я невідоме")}</span>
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
  empty: [
    t("This ranking is empty right now", "Цей рейтинг зараз порожній"),
    t("Seasonal rankings are empty between seasons. Pick another ranking above.", "Сезонні рейтинги порожні між сезонами. Оберіть інший рейтинг вище."),
  ],
  unavailable: [
    t("The game didn't answer", "Гра не відповіла"),
    t("The bot could not get this ranking from the game right now. Try again in a minute.", "Бот не зміг зараз отримати цей рейтинг із гри. Спробуйте ще раз за хвилину."),
  ],
};

/** The server has no kingdom: rankings of all kingdoms still work, and managers can set one. */
function NoKingdomHere({ onAll }: { onAll: () => void }) {
  const scope = useScope();
  const manages = scope.role === "owner" || scope.role === "manager";
  return (
    <Empty
      title={t("This server has no kingdom yet", "Для цього сервера ще не вказано королівство")}
      actions={
        <>
          {manages && (
            <Link className="button primary" to={`${scope.base}/settings`}>
              {t("Set the kingdom", "Вказати королівство")}
            </Link>
          )}
          <Button onClick={onAll}>{t("See all kingdoms", "Показати всі королівства")}</Button>
        </>
      }
    >
      {manages
        ? t("The rankings of all kingdoms work without it.", "Рейтинги всіх королівств доступні й без цього.")
        : t("Ask a manager of the server to set it. The rankings of all kingdoms work without it.", "Попросіть менеджера сервера вказати його. Рейтинги всіх королівств доступні й без цього.")}
    </Empty>
  );
}
