// Game data on the site: the kingdom calendar, KvK and the rankings (docs/web.md, "Game data").
// The site never asks the game: the API serves the copy the bot saved and, when it is missing
// or old, asks the bot for a new one (`refreshing`). The page then asks again every few
// seconds, for a minute at most, and shows what it has meanwhile.
import { useCallback, useEffect, useRef } from "react";
import { Link } from "react-router";

import type { GameData } from "./types";
import { useApi, type ApiState } from "./api";
import { Empty } from "./components/bits";
import { Button, Spinner } from "./components/ui";
import { relative } from "./format";
import { t } from "./i18n";
import { useScope } from "./me";

const ASK_AGAIN_MS = 3000;
const GIVE_UP_MS = 60_000;

/** `useApi` for a game page: asks again while the bot is fetching a new copy. */
export function useGameData<Data>(path: string | null): ApiState<GameData<Data>> & { waitedTooLong: boolean } {
  const state = useApi<GameData<Data>>(path);
  const since = useRef<{ path: string | null; at: number }>({ path, at: Date.now() });
  if (since.current.path !== path) since.current = { path, at: Date.now() };
  const refreshing = Boolean(state.data?.refreshing);
  // The minute is counted from when the bot was asked, not from when the page was opened.
  const asked = useRef(refreshing);
  if (refreshing && !asked.current) since.current = { path, at: Date.now() };
  asked.current = refreshing;
  const waitedTooLong = refreshing && Date.now() - since.current.at > GIVE_UP_MS;
  const { reload, loading } = state;

  useEffect(() => {
    if (!refreshing || loading || waitedTooLong) return;
    const timer = window.setTimeout(reload, ASK_AGAIN_MS);
    return () => window.clearTimeout(timer);
  }, [refreshing, loading, waitedTooLong, reload, state.data]);

  // "Try again" waits another minute.
  const retry = useCallback(() => {
    since.current = { path, at: Date.now() };
    reload();
  }, [path, reload]);

  return { ...state, reload: retry, waitedTooLong };
}

/** Why the last try for a new copy came to nothing, in a sentence; null when it did not fail. */
function problemText(data: GameData<unknown>, waitedTooLong: boolean): string | null {
  if (waitedTooLong) return t("The bot hasn't answered: it may be restarting.", "Бот не відповів: можливо, він перезапускається.");
  switch (data.error) {
    case "busy":
      return t("The bot is busy right now.", "Бот зараз зайнятий.");
    case "queue_down":
      return t("The bot can't be asked right now.", "Зараз не вдається звернутися до бота.");
    case "unavailable":
      return t("The game's data service didn't answer.", "Сервіс даних гри не відповів.");
    default:
      return null;
  }
}

/**
 * Under the title: how old the copy is, or that a new one is on its way, or why there is none.
 * A problem is a boxed line with a real button, so it is seen and can be pressed on a phone;
 * `loading` keeps that button busy while the page asks again.
 */
export function GameStatus({ data, waitedTooLong, retry, loading = false }: { data: GameData<unknown>; waitedTooLong: boolean; retry: () => void; loading?: boolean }) {
  if (data.refreshing && !waitedTooLong) {
    return (
      <p className="game-status" role="status">
        <Spinner size={12} /> {data.data ? t("Checking the game for news…", "Перевіряю новини в грі…") : t("The bot is fetching it from the game…", "Бот завантажує це з гри…")}
      </p>
    );
  }
  const text = problemText(data, waitedTooLong);
  if (!text) {
    return data.fetchedAt ? <p className="game-status">{t(`Updated ${relative(data.fetchedAt)}.`, `Оновлено ${relative(data.fetchedAt)}.`)}</p> : null;
  }
  // What is on the page meanwhile, and how old it is: an old copy must not pass for news.
  const shown = !data.data
    ? null
    : data.fetchedAt
      ? t(`Showing the copy saved ${relative(data.fetchedAt)}.`, `Показано копію, збережену ${relative(data.fetchedAt)}.`)
      : t("Showing the last saved copy.", "Показано останню збережену копію.");
  return (
    <div className="game-status warn" role="status">
      <p>
        {text} {shown}
      </p>
      <Button small busy={loading} onClick={retry}>
        {t("Try again", "Спробувати ще раз")}
      </Button>
    </div>
  );
}

/** The server has no kingdom yet: managers set it in the settings. */
export function NoKingdom() {
  const scope = useScope();
  const manages = scope.role === "owner" || scope.role === "manager";
  return (
    <Empty
      title={t("This server has no kingdom yet", "Для цього сервера ще не вказано королівство")}
      actions={
        manages ? (
          <Link className="button primary" to={`${scope.base}/settings`}>
            {t("Set the kingdom", "Вказати королівство")}
          </Link>
        ) : undefined
      }
    >
      {manages
        ? t("The calendar and KvK follow the server's kingdom. Set it in the settings or with /settings in Discord.", "Календар і KvK показують королівство сервера. Вкажіть його в налаштуваннях або командою /settings у Discord.")
        : t("The calendar and KvK follow the server's kingdom. Ask a manager of the server to set it with /settings.", "Календар і KvK показують королівство сервера. Попросіть менеджера сервера вказати його через /settings.")}
    </Empty>
  );
}

/** A title and a sentence for one reason there is nothing to show. */
export type GameProblemCopy = [title: string, text: string];

/** The reasons a page may word for itself; the rest are about the bot and read the same everywhere. */
export type GameProblemWords = Partial<Record<"not_tracked" | "empty" | "unavailable", GameProblemCopy>>;

/**
 * There is no copy yet and none is coming: what went wrong, in words, and one way on. The
 * same block on every game page; a page words its own `not_tracked`, `empty` and
 * `unavailable` (the KvK record, a ranking). Not drawn as a failure: a busy bot, a kingdom
 * kingshot.net does not follow yet or a ranking empty between seasons is nothing broken.
 */
export function GameUnavailable({
  data,
  waitedTooLong = false,
  retry,
  loading = false,
  words = {},
}: {
  data: GameData<unknown>;
  waitedTooLong?: boolean;
  retry: () => void;
  loading?: boolean;
  words?: GameProblemWords;
}) {
  const [title, text]: GameProblemCopy = waitedTooLong
    ? [t("The bot hasn't answered", "Бот не відповів"), t("It may be restarting. Try again in a minute.", "Можливо, він перезапускається. Спробуйте ще раз за хвилину.")]
    : data.error === "busy"
      ? [t("The bot is busy right now", "Бот зараз зайнятий"), t("Too many requests are waiting for it. Try again in a few seconds.", "На нього чекає забагато запитів. Спробуйте ще раз за кілька секунд.")]
      : data.error === "queue_down"
        ? [t("The bot can't be asked right now", "Зараз не вдається звернутися до бота"), t("The site couldn't pass the request on to the bot. Try again in a minute.", "Сайт не зміг передати запит ботові. Спробуйте ще раз за хвилину.")]
        : data.error === "not_tracked"
          ? (words.not_tracked ?? [t("Not followed yet", "Ще не відстежується"), t("kingshot.net does not follow this kingdom yet. It usually starts a few weeks after a kingdom opens.", "kingshot.net ще не стежить за цим королівством. Зазвичай це починається за кілька тижнів після його відкриття.")])
          : data.error === "empty"
            ? (words.empty ?? [t("Nothing here right now", "Тут зараз порожньо"), t("The game has no entries for this right now.", "У грі зараз немає записів для цього.")])
            : (words.unavailable ?? [t("The game didn't answer", "Гра не відповіла"), t("The bot could not get this from the game right now. Try again in a minute.", "Бот не зміг зараз отримати це з гри. Спробуйте ще раз за хвилину.")]);
  return (
    <Empty
      title={title}
      actions={
        <Button busy={loading} onClick={retry}>
          {t("Try again", "Спробувати ще раз")}
        </Button>
      }
    >
      {text}
    </Empty>
  );
}

/** The calendar's words for `GameUnavailable`. */
export function NoGameData({ data, waitedTooLong, retry, loading }: { data: GameData<unknown>; waitedTooLong?: boolean; retry: () => void; loading?: boolean }) {
  return (
    <GameUnavailable
      data={data}
      waitedTooLong={waitedTooLong}
      retry={retry}
      loading={loading}
      words={{
        not_tracked: [
          t("No calendar for this kingdom yet", "Для цього королівства ще немає календаря"),
          t("kingshot.net has no calendar for this kingdom yet. It covers most kingdoms a few weeks after they open.", "kingshot.net ще не має календаря для цього королівства. Зазвичай він з'являється за кілька тижнів після відкриття королівства."),
        ],
      }}
    />
  );
}
