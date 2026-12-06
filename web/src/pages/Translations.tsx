import { useMemo, useState } from "react";
import { Link } from "react-router";

import type { TranslationRow } from "../types";
import { useApi } from "../api";
import { Empty, Failure, Loading, Tag } from "../components/bits";
import { type Column, Table } from "../components/Table";
import { channelLabel, dateTime, plural } from "../format";
import { t } from "../i18n";

const TYPES: Record<string, string> = {
  auto: t("chat auto-translation", "автопереклад чату"),
  context_menu: t("message menu", "меню повідомлення"),
  manual: t("manual", "вручну"),
  command: t("command", "команда"),
  reaction: t("reaction", "реакція"),
};

const COLUMNS: Column<TranslationRow>[] = [
  { key: "when", header: t("When", "Коли"), kind: "dim", sort: (row) => row.createdAt, render: (row) => dateTime(row.createdAt) },
  { key: "user", header: t("Who", "Хто"), render: (row) => <Link to={`/users/${row.userId}`}>{row.userName ?? row.userId}</Link> },
  {
    key: "languages",
    header: t("Languages", "Мови"),
    render: (row) => (
      <Tag>
        {row.sourceLanguage ?? "?"} → {row.targetLanguage}
      </Tag>
    ),
  },
  { key: "type", header: t("How", "Як"), kind: "dim", sort: (row) => row.type, render: (row) => TYPES[row.type] ?? row.type },
  {
    key: "channel",
    header: t("Channel", "Канал"),
    kind: "dim",
    render: (row) =>
      row.channelName ? <span title={`ID ${row.channelId}`}>{channelLabel(row.channelName)}</span> : (row.channelId ?? t("direct message", "особисте")),
  },
  { key: "original", header: t("Original", "Оригінал"), kind: "wrap", render: (row) => row.original },
  { key: "translated", header: t("Translation", "Переклад"), kind: "wrap", render: (row) => row.translated },
];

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

  return (
    <main className="page">
      <div className="page-head">
        <div>
          <h1>{t("Translations", "Переклади")}</h1>
          <p>
            {t(
              "The bot's translation log: the latest 500 entries. The bot removes old entries itself.",
              "Журнал перекладів бота: останні 500 записів. Старі записи бот видаляє сам.",
            )}
          </p>
        </div>
      </div>
      <div className="toolbar">
        <input
          className="field"
          type="search"
          placeholder={t("A word from the text or a name", "Слово з тексту або ім'я")}
          aria-label={t("Filter translations", "Фільтр перекладів")}
          value={filter}
          onChange={(event) => setFilter(event.target.value)}
        />
        <span className="spacer" />
        {data && <span className="count">{plural(rows.length, ["translation", "translations"], ["переклад", "переклади", "перекладів"])}</span>}
      </div>
      {error && !data ? (
        <Failure message={error} retry={reload} />
      ) : !data ? (
        <Loading />
      ) : rows.length === 0 ? (
        <Empty title={t("No translations found", "Перекладів не знайдено")}>{filter ? t("Try another word.", "Спробуйте інше слово.") : t("The log is empty so far.", "Журнал поки порожній.")}</Empty>
      ) : (
        <Table label={t("Translations", "Переклади")} columns={COLUMNS} rows={rows} rowKey={(row) => row.id} initialSort={{ key: "when", descending: true }} />
      )}
    </main>
  );
}
