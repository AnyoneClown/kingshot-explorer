import { useMemo, useState } from "react";
import { Link } from "react-router";

import type { TranslationRow } from "../types";
import { useApi } from "../api";
import { Empty, Failure, Loading, Tag } from "../components/bits";
import { type Column, Table } from "../components/Table";
import { dateTime, plural } from "../format";

const TYPES: Record<string, string> = {
  auto: "автопереклад чату",
  context_menu: "меню повідомлення",
  manual: "вручну",
  command: "команда",
  reaction: "реакція",
};

const COLUMNS: Column<TranslationRow>[] = [
  { key: "when", header: "Коли", kind: "dim", sort: (row) => row.createdAt, render: (row) => dateTime(row.createdAt) },
  { key: "user", header: "Хто", render: (row) => <Link to={`/users/${row.userId}`}>{row.userName ?? row.userId}</Link> },
  {
    key: "languages",
    header: "Мови",
    render: (row) => (
      <Tag>
        {row.sourceLanguage ?? "?"} → {row.targetLanguage}
      </Tag>
    ),
  },
  { key: "type", header: "Як", kind: "dim", sort: (row) => row.type, render: (row) => TYPES[row.type] ?? row.type },
  { key: "original", header: "Оригінал", kind: "wrap", render: (row) => row.original },
  { key: "translated", header: "Переклад", kind: "wrap", render: (row) => row.translated },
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
          <h1>Переклади</h1>
          <p>Журнал перекладів бота: останні 500 записів. Старі записи бот видаляє сам.</p>
        </div>
      </div>
      <div className="toolbar">
        <input
          className="field"
          type="search"
          placeholder="Слово з тексту або ім'я"
          aria-label="Фільтр перекладів"
          value={filter}
          onChange={(event) => setFilter(event.target.value)}
        />
        <span className="spacer" />
        {data && <span className="count">{plural(rows.length, "переклад", "переклади", "перекладів")}</span>}
      </div>
      {error && !data ? (
        <Failure message={error} retry={reload} />
      ) : !data ? (
        <Loading />
      ) : rows.length === 0 ? (
        <Empty title="Перекладів не знайдено">{filter ? "Спробуйте інше слово." : "Журнал поки порожній."}</Empty>
      ) : (
        <Table label="Переклади" columns={COLUMNS} rows={rows} rowKey={(row) => row.id} initialSort={{ key: "when", descending: true }} />
      )}
    </main>
  );
}
