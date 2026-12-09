// Game data on the site: the kingdom calendar, KvK and the rankings (docs/web.md, "Game data").
// The site never asks the game: the API serves the copy the bot saved and, when it is missing
// or old, asks the bot for a new one (`refreshing`). The page then asks again every few
// seconds, for a minute at most, and shows what it has meanwhile.
import { useEffect, useRef } from "react";
import { Link } from "react-router";

import type { GameData } from "./types";
import { useApi, type ApiState } from "./api";
import { Empty } from "./components/bits";
import { Spinner } from "./components/ui";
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
  const waitedTooLong = refreshing && Date.now() - since.current.at > GIVE_UP_MS;
  const { reload, loading } = state;

  useEffect(() => {
    if (!refreshing || loading || waitedTooLong) return;
    const timer = window.setTimeout(reload, ASK_AGAIN_MS);
    return () => window.clearTimeout(timer);
  }, [refreshing, loading, waitedTooLong, reload, state.data]);

  return { ...state, waitedTooLong };
}

/** Under the title: how old the copy is, or that a new one is on its way, or why there is none. */
export function GameStatus({ data, waitedTooLong, retry }: { data: GameData<unknown>; waitedTooLong: boolean; retry: () => void }) {
  let text: string;
  if (data.refreshing && !waitedTooLong) {
    return (
      <p className="game-status" role="status">
        <Spinner size={12} /> {data.data ? t("Checking the game for news…", "Перевіряю новини в грі…") : t("The bot is fetching it from the game…", "Бот завантажує це з гри…")}
      </p>
    );
  }
  if (waitedTooLong) {
    text = t("The bot hasn't answered: it may be restarting.", "Бот не відповів: можливо, він перезапускається.");
  } else if (data.error === "busy") {
    text = t("The bot is busy with your other requests.", "Бот зайнятий іншими вашими запитами.");
  } else if (data.error === "unavailable") {
    text = t("The game's data service didn't answer.", "Сервіс даних гри не відповів.");
  } else if (data.fetchedAt) {
    return <p className="game-status">{t(`Updated ${relative(data.fetchedAt)}.`, `Оновлено ${relative(data.fetchedAt)}.`)}</p>;
  } else {
    return null;
  }
  return (
    <p className="game-status warn">
      {text} {data.data ? t("This is the last copy.", "Це остання збережена копія.") : null}{" "}
      <button type="button" className="link-button" onClick={retry}>
        {t("Try again", "Спробувати ще раз")}
      </button>
    </p>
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

/** There is no copy yet and none is coming: what went wrong, in words. */
export function NoGameData({ data, retry }: { data: GameData<unknown>; retry: () => void }) {
  const text =
    data.error === "not_tracked"
      ? t("kingshot.net has no calendar for this kingdom yet. It covers most kingdoms a few weeks after they open.", "kingshot.net ще не має календаря для цього королівства. Зазвичай він з'являється за кілька тижнів після відкриття королівства.")
      : data.error === "empty"
        ? t("This ranking has no entries right now. Seasonal rankings are empty between seasons.", "У цьому рейтингу зараз немає записів. Сезонні рейтинги порожні між сезонами.")
        : t("The bot could not get this from the game right now. Try again in a minute.", "Бот не зміг зараз отримати це з гри. Спробуйте ще раз за хвилину.");
  return (
    <Empty
      title={t("Nothing to show yet", "Поки нічого показати")}
      actions={
        <button type="button" className="button" onClick={retry}>
          {t("Try again", "Спробувати ще раз")}
        </button>
      }
    >
      {text}
    </Empty>
  );
}
