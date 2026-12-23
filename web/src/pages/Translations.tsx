import { useMemo, useState } from "react";
import { Link } from "react-router";

import type { TranslationRow } from "../types";
import { useApi } from "../api";
import { Empty, Failure, Loading, PlayerName } from "../components/bits";
import { type Column, type Entry, Table } from "../components/Table";
import { AS_TYPED } from "../components/ui";
import { channelLabel, dateTime, plural } from "../format";
import { t } from "../i18n";

const TYPES: Record<string, string> = {
  auto: t("chat auto-translation", "автопереклад чату"),
  context_menu: t("message menu", "меню повідомлення"),
  manual: t("manual", "вручну"),
  command: t("command", "команда"),
  reaction: t("reaction", "реакція"),
};

/** How many entries the API gives (api/queries.py: get_translations); older ones are not shown. */
const MOST_SHOWN = 500;

const Who = ({ row }: { row: TranslationRow }) => (
  <Link to={`/users/${row.userId}`}>
    <PlayerName name={row.userName} none={row.userId} />
  </Link>
);

/** Where and how it was asked for: "#general, message menu". */
const source = (row: TranslationRow): string =>
  `${row.channelName ? channelLabel(row.channelName) : (row.channelId ?? t("direct message", "особисте"))}, ${TYPES[row.type] ?? row.type}`;

const COLUMNS: Column<TranslationRow>[] = [
  { key: "when", header: t("When", "Коли"), kind: "dim", sort: (row) => row.createdAt, render: (row) => dateTime(row.createdAt) },
  {
    key: "user",
    header: t("Who and where", "Хто й де"),
    kind: "wrap",
    render: (row) => (
      <>
        <Who row={row} />
        <span className="sub">{source(row)}</span>
      </>
    ),
  },
  {
    key: "languages",
    header: t("Languages", "Мови"),
    // The two texts beside it show the languages themselves.
    gives: 1,
    render: (row) => (
      <span>
        {row.sourceLanguage ?? "?"} → {row.targetLanguage}
      </span>
    ),
  },
  { key: "original", header: t("Original", "Оригінал"), kind: "wrap", render: (row) => row.original },
  { key: "translated", header: t("Translation", "Переклад"), kind: "wrap", render: (row) => row.translated },
];

const entry = (row: TranslationRow): Entry => ({
  title: <Who row={row} />,
  end: <span className="sub">{dateTime(row.createdAt)}</span>,
  sub: `${row.sourceLanguage ?? "?"} → ${row.targetLanguage}, ${source(row)}`,
  foot: (
    <>
      <p>{row.original}</p>
      <p className="dim">{row.translated}</p>
    </>
  ),
});

export function TranslationsPage() {
  const { data, error, reload } = useApi<TranslationRow[]>("/translations");
  const [filter, setFilter] = useState("");

  const rows = useMemo(() => {
    const term = filter.trim().toLowerCase();
    if (!data || !term) return data ?? [];
    return data.filter(
      (row) =>
        row.original.toLowerCase().includes(term) ||
        row.translated.toLowerCase().includes(term) ||
        (row.userName ?? "").toLowerCase().includes(term),
    );
  }, [data, filter]);
  const count = data && plural(rows.length, ["translation", "translations"], ["переклад", "переклади", "перекладів"]);

  return (
    <main className="page">
      <div className="page-head">
        <div>
          <h1>{t("Translations", "Переклади")}</h1>
          {data && data.length >= MOST_SHOWN && <p>{t(`The latest ${MOST_SHOWN}.`, `Останні ${MOST_SHOWN}.`)}</p>}
        </div>
      </div>
      <div className="toolbar">
        <input
          className="field"
          type="search"
          {...AS_TYPED}
          placeholder={t("A word from the text or a name", "Слово з тексту або ім'я")}
          aria-label={t("Filter translations", "Фільтр перекладів")}
          value={filter}
          onChange={(event) => setFilter(event.target.value)}
        />
        <span className="spacer" />
        {count && <span className="count">{count}</span>}
      </div>
      {error && !data ? (
        <Failure message={error} retry={reload} />
      ) : !data ? (
        <Loading />
      ) : rows.length === 0 ? (
        <Empty title={t("No translations found", "Перекладів не знайдено")}>{filter ? t("Try another word.", "Спробуйте інше слово.") : t("The log is empty so far.", "Журнал поки порожній.")}</Empty>
      ) : (
        <Table label={t("Translations", "Переклади")} columns={COLUMNS} rows={rows} rowKey={(row) => row.id} entry={entry} count={count} initialSort={{ key: "when", descending: true }} />
      )}
    </main>
  );
}
