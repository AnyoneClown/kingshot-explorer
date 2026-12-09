// The game's rankings (the top 100) of the server's kingdom or of all kingdoms, as /leaderboard
// shows them in Discord. Read-only, for every member.
import { useSearchParams } from "react-router";

import type { Ranking } from "../types";
import { Failure, Loading } from "../components/bits";
import { ValueBars } from "../components/charts";
import { type Column, Table } from "../components/Table";
import { num } from "../format";
import { GameStatus, NoGameData, NoKingdom, useGameData } from "../game";
import { t } from "../i18n";
import { useScope } from "../me";

type Entry = Ranking["entries"][number];

const DEFAULT_BOARD = "3";

export function LeaderboardPage() {
  const scope = useScope();
  const [params, setParams] = useSearchParams();
  const board = params.get("board") ?? DEFAULT_BOARD;
  const everywhere = params.get("scope") === "all";
  const query = new URLSearchParams({ board, ...(everywhere ? { scope: "all" } : {}) });
  const { data, error, reload, waitedTooLong } = useGameData<Ranking>(`${scope.api}/leaderboard?${query}`);
  const ranking = data?.data;

  const pick = (changes: Record<string, string | null>) => {
    const next = new URLSearchParams(params);
    for (const [name, value] of Object.entries(changes)) {
      if (value === null) next.delete(name);
      else next.set(name, value);
    }
    setParams(next, { replace: true });
  };

  const columns: Column<Entry>[] = [
    { key: "rank", header: "#", kind: "num", sort: (entry) => entry.rank, render: (entry) => num(entry.rank) },
    {
      key: "name",
      header: ranking?.alliance ? t("Alliance", "Альянс") : t("Player", "Гравець"),
      sort: (entry) => entry.name.toLocaleLowerCase(),
      render: (entry) => (
        <>
          <span className="primary">{entry.tag ? `[${entry.tag}] ` : ""}{entry.name || t("name unknown", "ім'я невідоме")}</span>
        </>
      ),
    },
    { key: "value", header: ranking?.unit ?? "", kind: "num", sort: (entry) => entry.value, render: (entry) => entry.text },
  ];

  return (
    <main className="page">
      <div className="page-head">
        <div>
          <h1>{t("Rankings", "Рейтинги")}</h1>
          <p>
            {t(
              "The game's rankings, the top 100, as /leaderboard shows them in Discord.",
              "Рейтинги гри, перша сотня, як їх показує /leaderboard у Discord.",
            )}
          </p>
        </div>
      </div>
      {error && !data ? (
        <Failure message={error} retry={reload} />
      ) : !data ? (
        <Loading lines={10} />
      ) : (
        <>
          <div className="toolbar">
            <select className="field" aria-label={t("Ranking", "Рейтинг")} value={board} onChange={(event) => pick({ board: event.target.value })}>
              {(data.boards ?? []).map((option) => (
                <option key={option.type} value={String(option.type)}>
                  {option.name}
                </option>
              ))}
            </select>
            <select className="field" aria-label={t("Which kingdoms", "Які королівства")} value={everywhere ? "all" : "kingdom"} onChange={(event) => pick({ scope: event.target.value === "all" ? "all" : null })}>
              <option value="kingdom">{data.kingdom ? t(`Kingdom ${data.kingdom}`, `Королівство ${data.kingdom}`) : t("The server's kingdom", "Королівство сервера")}</option>
              <option value="all">{t("All kingdoms", "Усі королівства")}</option>
            </select>
            <span className="spacer" />
            {ranking && <span className="count">{num(ranking.entries.length)}</span>}
          </div>
          {!everywhere && !data.kingdom ? (
            <NoKingdom />
          ) : (
            <>
              <GameStatus data={data} waitedTooLong={waitedTooLong} retry={reload} />
              {!ranking ? (
                data.refreshing && !waitedTooLong ? <Loading lines={10} /> : <NoGameData data={data} retry={reload} />
              ) : ranking.entries.length === 0 ? (
                <NoGameData data={{ ...data, error: "empty" }} retry={reload} />
              ) : (
                <>
                  {!ranking.alliance || ranking.entries.some((entry) => entry.value !== null) ? (
                    <section className="section panel">
                      <h2>{t("The top ten", "Перша десятка")}</h2>
                      <ValueBars
                        rows={ranking.entries.slice(0, 10).map((entry) => ({
                          key: String(entry.rank),
                          label: `${entry.rank}. ${entry.tag ? `[${entry.tag}] ` : ""}${entry.name || "–"}`,
                          value: entry.value ?? 0,
                          text: entry.text,
                        }))}
                      />
                    </section>
                  ) : null}
                  <section className="section">
                    <Table label={ranking.name} columns={columns} rows={ranking.entries} rowKey={(entry) => `${entry.rank}-${entry.name}`} initialSort={{ key: "rank", descending: false }} />
                  </section>
                </>
              )}
            </>
          )}
        </>
      )}
    </main>
  );
}
