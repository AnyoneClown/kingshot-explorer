import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router";

import type { RedemptionList, RedemptionRow } from "../types";
import { useApi, useDebounced } from "../api";
import { Empty, Failure, Loading, Pager } from "../components/bits";
import { ResultTag } from "../components/domain";
import { type Column, Table } from "../components/Table";
import { dateTime, errorNote, num, plural } from "../format";

const PAGE = 100;

const COLUMNS: Column<RedemptionRow>[] = [
  { key: "when", header: "Коли", kind: "dim", render: (row) => dateTime(row.createdAt) },
  { key: "code", header: "Код", render: (row) => <Link to={`/codes/${encodeURIComponent(row.code)}`}>{row.code}</Link> },
  {
    key: "player",
    header: "Гравець",
    render: (row) => (
      <>
        <Link className="primary" to={`/players/${encodeURIComponent(row.playerId)}`}>
          {row.playerName ?? row.playerId}
        </Link>
        {row.playerName && <span className="sub">ID {row.playerId}</span>}
      </>
    ),
  },
  { key: "result", header: "Результат", render: (row) => <ResultTag row={row} /> },
  { key: "message", header: "Відповідь гри", kind: "wrap", render: (row) => row.message ?? <span className="dim">немає</span> },
];

export function RedemptionsPage() {
  const [params, setParams] = useSearchParams();
  const [code, setCode] = useState(params.get("code") ?? "");
  const [player, setPlayer] = useState(params.get("player") ?? "");
  const settledCode = useDebounced(code.trim());
  const settledPlayer = useDebounced(player.trim());

  const result = params.get("result") ?? "";
  const errorCode = params.get("error") ?? "";
  const offset = Number(params.get("offset") ?? 0) || 0;

  const change = (name: string, value: string) => {
    const next = new URLSearchParams(params);
    if (value) next.set(name, value);
    else next.delete(name);
    if (name !== "offset") next.delete("offset");
    setParams(next, { replace: true });
  };

  useEffect(() => {
    if (settledCode !== (params.get("code") ?? "")) change("code", settledCode);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [settledCode]);
  useEffect(() => {
    if (settledPlayer !== (params.get("player") ?? "")) change("player", settledPlayer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [settledPlayer]);

  const query = new URLSearchParams({ limit: String(PAGE), offset: String(offset) });
  for (const name of ["code", "player", "result", "error"]) {
    const value = params.get(name);
    if (value) query.set(name, value);
  }
  const { data, error, loading, reload } = useApi<RedemptionList>(`/redemptions?${query}`);
  const filtered = Boolean(params.get("code") || params.get("player") || result || errorCode);

  return (
    <main className="page">
      <div className="page-head">
        <div>
          <h1>Активації</h1>
          <p>Кожна спроба бота активувати код для гравця, від найновішої. Фільтруйте за кодом, гравцем або причиною відмови.</p>
        </div>
      </div>
      <div className="toolbar">
        <input
          className="field"
          type="search"
          placeholder="Код повністю"
          aria-label="Код"
          value={code}
          onChange={(event) => setCode(event.target.value)}
        />
        <input
          className="field"
          type="search"
          placeholder="ID або ім'я гравця"
          aria-label="Гравець"
          value={player}
          onChange={(event) => setPlayer(event.target.value)}
        />
        <select className="field" aria-label="Результат" value={result} onChange={(event) => change("result", event.target.value)}>
          <option value="">Будь-який результат</option>
          <option value="ok">Успішні</option>
          <option value="failed">Невдалі</option>
        </select>
        <select className="field" aria-label="Причина відмови" value={errorCode} onChange={(event) => change("error", event.target.value)}>
          <option value="">Будь-яка причина</option>
          {data?.errorCodes.map((entry) => (
            <option key={entry.errorCode} value={entry.errorCode}>
              {errorNote(entry.errorCode) ?? `код ${entry.errorCode}`} ({num(entry.count)})
            </option>
          ))}
        </select>
        {filtered && (
          <button
            type="button"
            className="link-button"
            onClick={() => {
              setCode("");
              setPlayer("");
              setParams({}, { replace: true });
            }}
          >
            Скинути фільтри
          </button>
        )}
        <span className="spacer" />
        {data && <span className="count">{plural(data.total, "запис", "записи", "записів")}</span>}
      </div>
      {error && !data ? (
        <Failure message={error} retry={reload} />
      ) : !data ? (
        <Loading lines={10} />
      ) : data.rows.length === 0 ? (
        <Empty title="Записів немає">За такими фільтрами бот нічого не активував.</Empty>
      ) : (
        <>
          <Table label="Активації" columns={COLUMNS} rows={data.rows} rowKey={(row) => row.id} stale={loading} />
          <Pager total={data.total} offset={offset} limit={PAGE} onChange={(value) => change("offset", value ? String(value) : "")} />
        </>
      )}
    </main>
  );
}
