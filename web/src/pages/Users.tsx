import { useMemo, useState } from "react";
import { Link, useNavigate, useParams } from "react-router";

import type { UserDetail, UserRow } from "../types";
import { useApi } from "../api";
import { Avatar, CopyId, Empty, Failure, Loading, Named, PlayerName, Tag, When } from "../components/bits";
import { ServerLink } from "../components/domain";
import { Drawer } from "../components/Drawer";
import { type Column, type Entry, Table } from "../components/Table";
import { AS_TYPED } from "../components/ui";
import { date, num, plural, shownName } from "../format";
import { t } from "../i18n";
import { usePageTitle } from "../pageTitle";

/** Their name in Discord as text: the handle when the name is missing or can't be seen. */
const called = (user: { displayName: string | null; username: string }): string => shownName(user.displayName) ?? user.username;

const COLUMNS: Column<UserRow>[] = [
  {
    key: "name",
    header: t("User", "Користувач"),
    sort: (user) => called(user).toLowerCase(),
    render: (user) => (
      <Named picture={<Avatar src={user.avatar} name={called(user)} />}>
        <span className="primary">
          <PlayerName name={called(user)} />
        </span>
        <span className="sub">@{user.username}</span>
      </Named>
    ),
  },
  { key: "id", header: "Discord ID", kind: "dim", gives: 3, render: (user) => <CopyId value={user.id} /> },
  { key: "seen", header: t("Last active", "Остання дія"), sort: (user) => user.lastSeen, render: (user) => <When iso={user.lastSeen} /> },
  { key: "joined", header: t("First seen", "Уперше"), kind: "dim", gives: 4, sort: (user) => user.joinedAt, render: (user) => date(user.joinedAt) },
  { key: "players", header: t("Players added", "Додано гравців"), kind: "num", sort: (user) => user.players, render: (user) => num(user.players) },
  { key: "redemptions", header: t("Redemptions", "Активацій"), kind: "num", gives: 1, sort: (user) => user.redemptions, render: (user) => num(user.redemptions) },
  { key: "translations", header: t("Translations", "Перекладів"), kind: "num", gives: 2, sort: (user) => user.translations, render: (user) => num(user.translations) },
];

const entry = (user: UserRow): Entry => ({
  picture: <Avatar src={user.avatar} name={called(user)} size={40} />,
  title: <PlayerName name={called(user)} />,
  sub: `@${user.username}`,
  end: (
    <>
      <When iso={user.lastSeen} />
      <span className="sub">{plural(user.players, ["player", "players"], ["гравець", "гравці", "гравців"])}</span>
    </>
  ),
});

export function UsersPage() {
  const { id } = useParams();
  const navigate = useNavigate();
  const { data, error, reload } = useApi<UserRow[]>("/users");
  const [filter, setFilter] = useState("");

  const rows = useMemo(() => {
    // Typed as Discord writes a name: @anna.
    const term = filter.trim().replace(/^@/, "").toLowerCase();
    if (!data || !term) return data ?? [];
    return data.filter(
      (user) =>
        user.username.toLowerCase().includes(term) ||
        (user.displayName ?? "").toLowerCase().includes(term) ||
        user.id.includes(term),
    );
  }, [data, filter]);
  const count = data && plural(rows.length, ["user", "users"], ["користувач", "користувачі", "користувачів"]);

  return (
    <div className={id ? "layout with-drawer" : "layout"}>
      <main className="page">
        <div className="page-head">
          <div>
            <h1>{t("Users", "Користувачі")}</h1>
          </div>
        </div>
        <div className="toolbar">
          <input
            className="field"
            type="search"
            {...AS_TYPED}
            placeholder={t("Name, @handle or ID", "Ім'я, @нік або ID")}
            aria-label={t("Filter users", "Фільтр користувачів")}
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
          <Empty title={t("Nobody found", "Нікого не знайдено")}>{t("Try another part of the name or the full Discord ID.", "Спробуйте іншу частину імені або повний Discord ID.")}</Empty>
        ) : (
          <Table
            label={t("Users", "Користувачі")}
            columns={COLUMNS}
            rows={rows}
            rowKey={(user) => user.id}
            entry={entry}
            count={count}
            selectedKey={id}
            initialSort={{ key: "seen", descending: true }}
            rowHref={(user) => `/users/${user.id}`}
          />
        )}
      </main>
      {id && <UserDrawer id={id} onClose={() => navigate("/users")} />}
    </div>
  );
}

function UserDrawer({ id, onClose }: { id: string; onClose: () => void }) {
  const { data, error, missing, reload } = useApi<UserDetail>(`/users/${id}`);
  const user = data?.user.id === id ? data.user : undefined;
  usePageTitle(user ? called(user) : null);

  return (
    <Drawer
      title={user ? <PlayerName name={called(user)} /> : t("User", "Користувач")}
      picture={user && <Avatar src={user.avatar} name={called(user)} size={44} />}
      subtitle={user && `@${user.username}`}
      onClose={onClose}
    >
      {missing ? (
        <Empty title={t("This user is not on the list", "Цього користувача немає у списку")} />
      ) : error && !user ? (
        <Failure message={error} retry={reload} />
      ) : !user || !data ? (
        <Loading />
      ) : (
        <>
          <dl className="props">
            <dt>Discord ID</dt>
            <dd>
              <CopyId value={user.id} />
            </dd>
            <dt>{t("First seen in the bot", "Уперше в боті")}</dt>
            <dd>{date(user.joinedAt)}</dd>
            <dt>{t("Last seen", "Востаннє")}</dt>
            <dd>
              <When iso={user.lastSeen} />
            </dd>
            <dt>{t("Gift codes", "Подарункові коди")}</dt>
            <dd>
              {/* Codes per account of theirs, each with its best outcome: "already had it" is no failure. */}
              {t(
                `${num(data.redemptionsOk)} redeemed, ${num(data.redemptionsAlready)} already had it, ${num(data.redemptionsFailed)} failed`,
                `Активовано: ${num(data.redemptionsOk)}, вже мали: ${num(data.redemptionsAlready)}, не вдалося: ${num(data.redemptionsFailed)}`,
              )}
              <span className="sub">{t("One result per account and code.", "Один результат на акаунт і код.")}</span>
            </dd>
            <dt>{t("Servers", "Сервери")}</dt>
            <dd>
              {data.guildIds.length === 0 ? (
                t("not visible in the logs", "не видно з журналів")
              ) : (
                <span className="tags">
                  {data.guildIds.map((guildId) => (
                    <ServerLink key={guildId} id={guildId} />
                  ))}
                </span>
              )}
            </dd>
          </dl>

          <h3>{t(`Players added: ${num(data.players.length)}`, `Додані гравці: ${num(data.players.length)}`)}</h3>
          {data.players.length === 0 ? (
            <p className="empty-line">{t("This user hasn't added any game accounts.", "Цей користувач не додавав ігрових акаунтів.")}</p>
          ) : (
            <ul className="mini">
              {data.players.map((player) => (
                <li key={player.id}>
                  <div className="line">
                    <Link to={`/players/${encodeURIComponent(player.playerId)}`}>
                      <PlayerName name={player.name} none={player.playerId} />
                    </Link>
                    <span className="right">{player.kingdom ? t(`kingdom ${player.kingdom}`, `королівство ${player.kingdom}`) : t("kingdom unknown", "королівство невідоме")}</span>
                  </div>
                  <div className="detail">
                    ID {player.playerId} {!player.enabled && <Tag tone="quiet">{t("Codes off", "Коди вимк.")}</Tag>}
                  </div>
                </li>
              ))}
            </ul>
          )}

          <h3>{t(`Latest translations: ${num(user.translations)}`, `Останні переклади: ${num(user.translations)}`)}</h3>
          {data.translations.length === 0 ? (
            <p className="empty-line">{t("No translations in the log.", "Перекладів у журналі немає.")}</p>
          ) : (
            <ul className="mini">
              {data.translations.map((entry) => (
                <li key={entry.id}>
                  <div className="line">
                    <span>
                      {entry.sourceLanguage ?? "?"} → {entry.targetLanguage}
                    </span>
                    <span className="right">
                      <When iso={entry.createdAt} />
                    </span>
                  </div>
                  <p className="quote">{entry.original}</p>
                  <p className="quote">{entry.translated}</p>
                </li>
              ))}
            </ul>
          )}
        </>
      )}
    </Drawer>
  );
}
