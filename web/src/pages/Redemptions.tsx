import { useEffect, useMemo, useRef } from "react";
import { Link, useSearchParams } from "react-router";

import type { CodeRow, RedemptionList, RedemptionRow } from "../types";
import { useAddressText, useApi } from "../api";
import { Empty, Failure, Loading, Pager, pastTheEnd, stuckAbove } from "../components/bits";
import { ResultTag } from "../components/domain";
import { type Column, Table } from "../components/Table";
import { Button } from "../components/ui";
import { dateTime, errorLabel, num, plural, relative, visitorZone, zoneLabel } from "../format";
import { t } from "../i18n";
import { useScope } from "../me";

const PAGE = 100;

/** What the game said, or a muted "none". */
const answer = (row: RedemptionRow) => row.message ?? <span className="dim">{t("none", "немає")}</span>;

/**
 * `base` is the start of the page addresses of what is shown: "" or "/s/<server id>".
 * The player names the row, so it comes first and stays in view on a phone; then the
 * result, with the game's answer under it where its own column is hidden. The code is
 * left out on a phone when the log is filtered by one code: it is the same on every row.
 */
const columnsFor = (base: string, oneCode: boolean): Column<RedemptionRow>[] => [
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
  {
    key: "result",
    header: t("Result", "Результат"),
    render: (row) => (
      <>
        <ResultTag row={row} />
        {row.message && <span className="sub narrow-only">{row.message}</span>}
      </>
    ),
  },
  {
    key: "when",
    header: t("When", "Коли"),
    render: (row) => (
      <>
        <time dateTime={row.createdAt}>{relative(row.createdAt)}</time>
        <span className="sub">{dateTime(row.createdAt)}</span>
      </>
    ),
  },
  {
    key: "code",
    header: t("Code", "Код"),
    narrow: oneCode ? "hide" : undefined,
    render: (row) => <Link to={`${base}/codes/${encodeURIComponent(row.code)}`}>{row.code}</Link>,
  },
  { key: "message", header: t("Game's answer", "Відповідь гри"), kind: "wrap", narrow: "hide", render: answer },
];

const RESULTS: Record<string, string> = {
  ok: t("successful", "успішні"),
  already: t("already had it", "вже мали"),
  failed: t("failed", "невдалі"),
};

export function RedemptionsPage() {
  const scope = useScope();
  const [params, setParams] = useSearchParams();
  // The codes the bot knows, to pick from while typing: the list the Codes page loads too.
  const known = useApi<CodeRow[]>(`${scope.api}/codes`);

  const result = params.get("result") ?? "";
  // A failure reason only narrows failures: with "successful" or "already had it" it is left out.
  const reasonApplies = result !== "ok" && result !== "already";
  const errorCode = reasonApplies ? (params.get("error") ?? "") : "";
  const mine = params.get("mine") === "1" || params.get("mine") === "true";
  const offset = Number(params.get("offset") ?? 0) || 0;
  const codeFilter = params.get("code") ?? "";
  const playerFilter = params.get("player") ?? "";

  const change = (changes: Record<string, string>) => {
    const next = new URLSearchParams(params);
    for (const [name, value] of Object.entries(changes)) {
      if (value) next.set(name, value);
      else next.delete(name);
    }
    if (!("offset" in changes)) next.delete("offset");
    // Another page of results is a step Back returns from; a changed filter replaces this one.
    setParams(next, { replace: !("offset" in changes) });
  };

  const [code, setCode] = useAddressText(codeFilter, (value) => change({ code: value }));
  const [player, setPlayer] = useAddressText(playerFilter, (value) => change({ player: value }));

  const query = new URLSearchParams({ limit: String(PAGE), offset: String(offset) });
  if (codeFilter) query.set("code", codeFilter);
  if (playerFilter) query.set("player", playerFilter);
  if (result) query.set("result", result);
  if (errorCode) query.set("error", errorCode);
  if (mine) query.set("mine", "true");
  const { data, error, loading, reload } = useApi<RedemptionList>(`${scope.api}/redemptions?${query}`);
  // The log got shorter than this page (a filter opened from a link): show the last one.
  const lastPage = loading ? null : pastTheEnd(data, offset, PAGE);
  useEffect(() => {
    if (lastPage === null) return;
    const next = new URLSearchParams(params);
    if (lastPage) next.set("offset", String(lastPage));
    else next.delete("offset");
    setParams(next, { replace: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [lastPage]);
  const filtered = Boolean(codeFilter || playerFilter || result || errorCode || mine);
  // One code matched: the code column says the same on every row, so a phone does without it.
  const oneCode = Boolean(codeFilter) && data?.codes.length === 1;
  const columns = useMemo(() => columnsFor(scope.base, oneCode), [scope.base, oneCode]);

  // The pager moves to another page of results: bring the top of the list into view.
  const top = useRef<HTMLDivElement>(null);
  const shownOffset = useRef(offset);
  useEffect(() => {
    if (shownOffset.current === offset) return;
    shownOffset.current = offset;
    const list = top.current;
    if (list && list.getBoundingClientRect().top < stuckAbove(list)) list.scrollIntoView({ block: "start" });
  }, [offset]);

  const clear = () => {
    setCode("");
    setPlayer("");
    setParams({}, { replace: true });
  };

  // The active filters in words, for the empty state.
  const named = [
    codeFilter && t(`code “${codeFilter}”`, `код «${codeFilter}»`),
    playerFilter && t(`player “${playerFilter}”`, `гравець «${playerFilter}»`),
    result && RESULTS[result] && t(`result: ${RESULTS[result]}`, `результат: ${RESULTS[result]}`),
    errorCode && t(`reason: ${errorLabel(errorCode)}`, `причина: ${errorLabel(errorCode)}`),
    mine && t("only your accounts", "лише ваші акаунти"),
  ].filter(Boolean);

  // What a typed code stands for when it is not one code as typed: every code containing it.
  const matched = codeFilter && data && !(data.codes.length === 1 && data.codes[0] === codeFilter) ? data.codes : [];

  return (
    <main className="page">
      <div className="page-head">
        <div>
          <h1>{t("Redemptions", "Активації")}</h1>
          <p>
            {scope.kind === "server"
              ? t(
                  "Every attempt by the bot to redeem a code for an account of this server, newest first. Filter by code, player, result or failure reason.",
                  "Кожна спроба бота активувати код для акаунта цього сервера, від найновішої. Фільтруйте за кодом, гравцем, результатом або причиною відмови.",
                )
              : t(
                  "Every attempt by the bot to redeem a code for an account, newest first. Filter by code, player, result or failure reason.",
                  "Кожна спроба бота активувати код для акаунта, від найновішої. Фільтруйте за кодом, гравцем, результатом або причиною відмови.",
                )}{" "}
            {t(`Times are on your clock (${zoneLabel(visitorZone())}).`, `Час — за вашим годинником (${zoneLabel(visitorZone())}).`)}
          </p>
        </div>
      </div>
      <div className="toolbar">
        <input
          className="field"
          type="search"
          list="redemption-codes"
          placeholder={t("Code or part of it", "Код або його частина")}
          aria-label={t("Code", "Код")}
          value={code}
          onChange={(event) => setCode(event.target.value)}
        />
        <datalist id="redemption-codes">
          {known.data?.slice(0, 200).map((entry) => (
            <option key={entry.code} value={entry.code} />
          ))}
        </datalist>
        <input
          className="field"
          type="search"
          placeholder={t("Governor ID or name", "ID правителя або ім'я")}
          aria-label={t("Player", "Гравець")}
          value={player}
          onChange={(event) => setPlayer(event.target.value)}
        />
        <select
          className="field"
          aria-label={t("Result", "Результат")}
          value={result}
          onChange={(event) => {
            const value = event.target.value;
            change({ result: value, ...(value === "ok" || value === "already" ? { error: "" } : {}) });
          }}
        >
          <option value="">{t("Any result", "Будь-який результат")}</option>
          <option value="ok">{t("Successful", "Успішні")}</option>
          <option value="already">{t("Already had it", "Вже мали")}</option>
          <option value="failed">{t("Failed", "Невдалі")}</option>
        </select>
        <select
          className="field"
          aria-label={t("Failure reason", "Причина відмови")}
          value={errorCode}
          disabled={!reasonApplies}
          title={reasonApplies ? undefined : t("Only failures have a reason.", "Причину мають лише невдалі.")}
          onChange={(event) => change({ error: event.target.value })}
        >
          <option value="">{t("Any reason", "Будь-яка причина")}</option>
          {data?.errorCodes.map((entry) => (
            <option key={entry.errorCode} value={entry.errorCode}>
              {errorLabel(entry.errorCode)} ({num(entry.count)})
            </option>
          ))}
        </select>
        {filtered && (
          <button type="button" className="link-button" onClick={clear}>
            {t("Clear filters", "Скинути фільтри")}
          </button>
        )}
        <span className="spacer" />
        {data && <span className="count">{plural(data.total, ["entry", "entries"], ["запис", "записи", "записів"])}</span>}
      </div>
      {(mine || matched.length > 0) && (
        <p className="form-hint">
          {mine && (
            <>
              {t("Showing only your accounts.", "Показано лише ваші акаунти.")}{" "}
              <button type="button" className="link-button" onClick={() => change({ mine: "" })}>
                {t("Show everyone's", "Показати всіх")}
              </button>
              {matched.length > 0 && " "}
            </>
          )}
          {matched.length > 0 &&
            t(
              `“${codeFilter}” matches ${matched.length === 1 ? "the code" : `${num(matched.length)} codes`}: ${matched.slice(0, 6).join(", ")}${matched.length > 6 ? "…" : ""}.`,
              `Під «${codeFilter}» ${matched.length === 1 ? "підходить код" : `підходять коди (${num(matched.length)})`}: ${matched.slice(0, 6).join(", ")}${matched.length > 6 ? "…" : ""}.`,
            )}
        </p>
      )}
      {error && !data ? (
        <Failure message={error} retry={reload} />
      ) : !data || lastPage !== null ? (
        <Loading lines={10} />
      ) : data.rows.length === 0 ? (
        <Empty
          title={t("No entries", "Записів немає")}
          actions={filtered ? <Button onClick={clear}>{t("Clear filters", "Скинути фільтри")}</Button> : undefined}
        >
          {named.length
            ? t(`Nothing in the log matches these filters: ${named.join(", ")}.`, `У журналі немає записів за цими фільтрами: ${named.join(", ")}.`)
            : t("The bot has not redeemed any code here yet.", "Бот тут ще не активував жодного коду.")}
        </Empty>
      ) : (
        <div className="list-top" ref={top}>
          <Table label={t("Redemptions", "Активації")} columns={columns} rows={data.rows} rowKey={(row) => row.id} stale={loading} />
          <Pager total={data.total} offset={offset} limit={PAGE} onChange={(value) => change({ offset: value ? String(value) : "" })} />
        </div>
      )}
    </main>
  );
}
