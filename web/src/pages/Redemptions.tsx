import { useEffect, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router";

import type { RedemptionList, RedemptionRow } from "../types";
import { useApi, useDebounced } from "../api";
import { Empty, Failure, Loading, Pager } from "../components/bits";
import { ResultTag } from "../components/domain";
import { type Column, Table } from "../components/Table";
import { dateTime, errorNote, num, plural } from "../format";
import { t } from "../i18n";
import { useScope } from "../me";

const PAGE = 100;

/** `base` is the start of the page addresses of what is shown: "" or "/s/<server id>". */
const columnsFor = (base: string): Column<RedemptionRow>[] => [
  { key: "when", header: t("When", "Коли"), kind: "dim", render: (row) => dateTime(row.createdAt) },
  { key: "code", header: t("Code", "Код"), render: (row) => <Link to={`${base}/codes/${encodeURIComponent(row.code)}`}>{row.code}</Link> },
  {
    key: "player",
    header: t("Player", "Гравець"),
    render: (row) => (
      <>
        <Link className="primary" to={`${base}/players/${encodeURIComponent(row.playerId)}`}>
          {row.playerName ?? row.playerId}
        </Link>
        {row.playerName && <span className="sub">ID {row.playerId}</span>}
      </>
    ),
  },
  { key: "result", header: t("Result", "Результат"), render: (row) => <ResultTag row={row} /> },
  { key: "message", header: t("Game's answer", "Відповідь гри"), kind: "wrap", render: (row) => row.message ?? <span className="dim">{t("none", "немає")}</span> },
];

export function RedemptionsPage() {
  const scope = useScope();
  const columns = useMemo(() => columnsFor(scope.base), [scope.base]);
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
  const { data, error, loading, reload } = useApi<RedemptionList>(`${scope.api}/redemptions?${query}`);
  const filtered = Boolean(params.get("code") || params.get("player") || result || errorCode);

  return (
    <main className="page">
      <div className="page-head">
        <div>
          <h1>{t("Redemptions", "Активації")}</h1>
          <p>
            {scope.kind === "server"
              ? t(
                  "Every attempt by the bot to redeem a code for a player of this server, newest first. Filter by code, player or failure reason.",
                  "Кожна спроба бота активувати код для гравця цього сервера, від найновішої. Фільтруйте за кодом, гравцем або причиною відмови.",
                )
              : t(
                  "Every attempt by the bot to redeem a code for a player, newest first. Filter by code, player or failure reason.",
                  "Кожна спроба бота активувати код для гравця, від найновішої. Фільтруйте за кодом, гравцем або причиною відмови.",
                )}
          </p>
        </div>
      </div>
      <div className="toolbar">
        <input
          className="field"
          type="search"
          placeholder={t("Full code", "Код повністю")}
          aria-label={t("Code", "Код")}
          value={code}
          onChange={(event) => setCode(event.target.value)}
        />
        <input
          className="field"
          type="search"
          placeholder={t("Player ID or name", "ID або ім'я гравця")}
          aria-label={t("Player", "Гравець")}
          value={player}
          onChange={(event) => setPlayer(event.target.value)}
        />
        <select className="field" aria-label={t("Result", "Результат")} value={result} onChange={(event) => change("result", event.target.value)}>
          <option value="">{t("Any result", "Будь-який результат")}</option>
          <option value="ok">{t("Successful", "Успішні")}</option>
          <option value="failed">{t("Failed", "Невдалі")}</option>
        </select>
        <select className="field" aria-label={t("Failure reason", "Причина відмови")} value={errorCode} onChange={(event) => change("error", event.target.value)}>
          <option value="">{t("Any reason", "Будь-яка причина")}</option>
          {data?.errorCodes.map((entry) => (
            <option key={entry.errorCode} value={entry.errorCode}>
              {errorNote(entry.errorCode) ?? t(`code ${entry.errorCode}`, `код ${entry.errorCode}`)} ({num(entry.count)})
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
            {t("Clear filters", "Скинути фільтри")}
          </button>
        )}
        <span className="spacer" />
        {data && <span className="count">{plural(data.total, ["entry", "entries"], ["запис", "записи", "записів"])}</span>}
      </div>
      {error && !data ? (
        <Failure message={error} retry={reload} />
      ) : !data ? (
        <Loading lines={10} />
      ) : data.rows.length === 0 ? (
        <Empty title={t("No entries", "Записів немає")}>{t("The bot redeemed nothing that matches these filters.", "За такими фільтрами бот нічого не активував.")}</Empty>
      ) : (
        <>
          <Table label={t("Redemptions", "Активації")} columns={columns} rows={data.rows} rowKey={(row) => row.id} stale={loading} />
          <Pager total={data.total} offset={offset} limit={PAGE} onChange={(value) => change("offset", value ? String(value) : "")} />
        </>
      )}
    </main>
  );
}
