import { useMemo, useState } from "react";
import { Link, useNavigate, useParams } from "react-router";

import type { CodeDetail, CodeRow } from "../types";
import { useApi } from "../api";
import { CopyId, Empty, Failure, Loading, Ratio, When } from "../components/bits";
import { CodeStatus, ServerLink, isExpired } from "../components/domain";
import { Drawer } from "../components/Drawer";
import { type Column, Table } from "../components/Table";
import { channelLabel, dateTime, errorNote, num, percent, plural } from "../format";
import { t } from "../i18n";
import { useIsAdmin } from "../me";

const COLUMNS: Column<CodeRow>[] = [
  { key: "code", header: t("Code", "Код"), sort: (code) => code.code.toLowerCase(), render: (code) => <span className="primary">{code.code}</span> },
  { key: "status", header: t("State", "Стан"), render: (code) => <CodeStatus code={code} /> },
  { key: "found", header: t("Found", "Знайдено"), sort: (code) => code.discoveredAt, render: (code) => <When iso={code.discoveredAt} /> },
  {
    key: "expires",
    header: t("Valid until", "Діє до"),
    kind: "dim",
    sort: (code) => code.expiresAt,
    render: (code) => (code.expiresAt ? dateTime(code.expiresAt) : t("no expiry", "без терміну")),
  },
  { key: "players", header: t("Players", "Гравців"), kind: "num", sort: (code) => code.players, render: (code) => num(code.players) },
  {
    key: "ok",
    header: t("OK / failed", "Успішно / невдало"),
    kind: "num",
    sort: (code) => code.ok,
    render: (code) => (
      <span className="ratio-cell">
        {num(code.ok)} / {num(code.failed)}
        <Ratio ok={code.ok} failed={code.failed} />
      </span>
    ),
  },
];

export function CodesPage() {
  const { id } = useParams();
  const navigate = useNavigate();
  const { data, error, reload } = useApi<CodeRow[]>("/codes");
  const [filter, setFilter] = useState("");
  const [state, setState] = useState("");

  const rows = useMemo(() => {
    const term = filter.trim().toLowerCase();
    return (data ?? []).filter((code) => {
      if (term && !code.code.toLowerCase().includes(term)) return false;
      if (state === "active") return !isExpired(code);
      if (state === "expired") return isExpired(code);
      if (state === "pending") return code.status === "pending" && !isExpired(code);
      return true;
    });
  }, [data, filter, state]);

  return (
    <div className={id ? "layout with-drawer" : "layout"}>
      <main className="page">
        <div className="page-head">
          <div>
            <h1>{t("Gift codes", "Подарункові коди")}</h1>
            <p>
              {t(
                "Codes the bot found itself or got from members, and how many players it redeemed them for.",
                "Коди, які бот знайшов сам або отримав від учасників, і скільком гравцям він їх активував.",
              )}
            </p>
          </div>
        </div>
        <div className="toolbar">
          <input
            className="field"
            type="search"
            placeholder={t("Part of a code", "Частина коду")}
            aria-label={t("Filter codes", "Фільтр кодів")}
            value={filter}
            onChange={(event) => setFilter(event.target.value)}
          />
          <select className="field" aria-label={t("Code state", "Стан коду")} value={state} onChange={(event) => setState(event.target.value)}>
            <option value="">{t("All states", "Усі стани")}</option>
            <option value="active">{t("Valid", "Дійсні")}</option>
            <option value="pending">{t("Redeeming now", "Активуються зараз")}</option>
            <option value="expired">{t("Expired", "Минули")}</option>
          </select>
          <span className="spacer" />
          {data && <span className="count">{plural(rows.length, ["code", "codes"], ["код", "коди", "кодів"])}</span>}
        </div>
        {error && !data ? (
          <Failure message={error} retry={reload} />
        ) : !data ? (
          <Loading />
        ) : rows.length === 0 ? (
          <Empty title={t("No codes found", "Кодів не знайдено")}>{t("Change the search or pick another state.", "Змініть пошук або оберіть інший стан.")}</Empty>
        ) : (
          <Table
            label={t("Gift codes", "Подарункові коди")}
            columns={COLUMNS}
            rows={rows}
            rowKey={(code) => code.code}
            selectedKey={id}
            initialSort={{ key: "found", descending: true }}
            onOpen={(code) => navigate(`/codes/${encodeURIComponent(code.code)}`)}
          />
        )}
      </main>
      {id && <CodeDrawer id={id} onClose={() => navigate("/codes")} />}
    </div>
  );
}

function CodeDrawer({ id, onClose }: { id: string; onClose: () => void }) {
  const { data, error, reload } = useApi<CodeDetail>(`/codes/${encodeURIComponent(id)}`);
  const admin = useIsAdmin();
  const code = data?.code.code === id ? data.code : undefined;
  const total = code ? code.ok + code.failed : 0;

  return (
    <Drawer title={id} subtitle={t("Gift code", "Подарунковий код")} onClose={onClose}>
      {error && !code ? (
        <Failure message={error} retry={reload} />
      ) : !code || !data ? (
        <Loading />
      ) : (
        <>
          <dl className="props">
            <dt>{t("Code", "Код")}</dt>
            <dd>
              <CopyId value={code.code} />
            </dd>
            <dt>{t("State", "Стан")}</dt>
            <dd>
              <CodeStatus code={code} />
            </dd>
            <dt>{t("Found", "Знайдено")}</dt>
            <dd>{dateTime(code.discoveredAt)}</dd>
            <dt>{t("Valid until", "Діє до")}</dt>
            <dd>{code.expiresAt ? dateTime(code.expiresAt) : t("no expiry", "без терміну")}</dd>
            <dt>{t("Auto-redeem", "Автоактивація")}</dt>
            <dd>{code.completedAt ? t(`finished ${dateTime(code.completedAt)}`, `завершена ${dateTime(code.completedAt)}`) : code.status === "pending" ? t("still running", "ще триває") : t("finished", "завершена")}</dd>
            <dt>{t("Result", "Результат")}</dt>
            <dd>
              {t(`${num(code.ok)} successful of ${num(total)} attempts (${percent(code.ok, total)})`, `${num(code.ok)} успішних з ${num(total)} спроб (${percent(code.ok, total)})`)}
              , {plural(code.players, ["player", "players"], ["гравець", "гравці", "гравців"])}.{" "}
              <Link to={`/redemptions?code=${encodeURIComponent(code.code)}`}>{t("Full log", "Увесь журнал")}</Link>
            </dd>
          </dl>

          <h3>{t("Why it failed,", "Чому не вдалося,")} {num(code.failed)}</h3>
          {data.errors.length === 0 ? (
            <p className="count">{t("There were no failed attempts.", "Невдалих спроб не було.")}</p>
          ) : (
            <ul className="mini">
              {data.errors.map((entry) => (
                <li key={entry.errorCode ?? "none"}>
                  <div className="line">
                    <Link to={`/redemptions?code=${encodeURIComponent(code.code)}&result=failed${entry.errorCode ? `&error=${encodeURIComponent(entry.errorCode)}` : ""}`}>
                      {errorNote(entry.errorCode) ?? (entry.errorCode ? t(`Error code ${entry.errorCode}`, `Код помилки ${entry.errorCode}`) : t("No error code", "Без коду помилки"))}
                    </Link>
                    <span className="right">
                      {num(entry.count)}, {percent(entry.count, code.failed)}
                    </span>
                  </div>
                  {entry.sample && <div className="detail">{entry.sample}</div>}
                </li>
              ))}
            </ul>
          )}

          {admin && (
            <>
              <h3>{t("Announcements in Discord,", "Оголошення в Discord,")} {num(data.announcements.length)}</h3>
              {data.announcements.length === 0 ? (
                <p className="count">{t("The bot posted no announcements about this code.", "Бот не публікував оголошень про цей код.")}</p>
              ) : (
                <ul className="mini">
                  {data.announcements.map((entry) => (
                    <li key={entry.channelId}>
                      <div className="line">
                        <span>
                          {entry.channelName ? (
                            <span title={`ID ${entry.channelId}`}>{channelLabel(entry.channelName)}</span>
                          ) : (
                            <>
                              {t("channel", "канал")} <CopyId value={entry.channelId} />
                            </>
                          )}
                          {entry.guildId && (
                            <>
                              {" · "}
                              <ServerLink id={entry.guildId} />
                            </>
                          )}
                        </span>
                        <span className="right">
                          <When iso={entry.createdAt} />
                        </span>
                      </div>
                    </li>
                  ))}
                </ul>
              )}
            </>
          )}
        </>
      )}
    </Drawer>
  );
}
