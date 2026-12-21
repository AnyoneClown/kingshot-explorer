import { useMemo, useState } from "react";
import { Link, useNavigate, useParams } from "react-router";

import type { UserDetail, UserRow } from "../types";
import { useApi } from "../api";
import { Avatar, CopyId, Empty, Failure, Loading, Named, Tag, When } from "../components/bits";
import { ServerLink } from "../components/domain";
import { Drawer } from "../components/Drawer";
import { type Column, Table } from "../components/Table";
import { date, num, plural } from "../format";
import { t } from "../i18n";
import { usePageTitle } from "../pageTitle";

const COLUMNS: Column<UserRow>[] = [
  {
    key: "name",
    header: t("User", "Користувач"),
    sort: (user) => (user.displayName ?? user.username).toLowerCase(),
    render: (user) => (
      <Named picture={<Avatar src={user.avatar} name={user.displayName ?? user.username} />}>
        <span className="primary">{user.displayName ?? user.username}</span>
        <span className="sub">@{user.username}</span>
      </Named>
    ),
  },
  { key: "id", header: "Discord ID", kind: "dim", render: (user) => <CopyId value={user.id} /> },
  { key: "seen", header: t("Last active", "Був у боті"), sort: (user) => user.lastSeen, render: (user) => <When iso={user.lastSeen} /> },
  { key: "joined", header: t("First seen", "Уперше"), kind: "dim", sort: (user) => user.joinedAt, render: (user) => date(user.joinedAt) },
  { key: "players", header: t("Players added", "Гравців додав"), kind: "num", sort: (user) => user.players, render: (user) => num(user.players) },
  { key: "redemptions", header: t("Redemptions", "Активацій"), kind: "num", sort: (user) => user.redemptions, render: (user) => num(user.redemptions) },
  { key: "translations", header: t("Translations", "Перекладів"), kind: "num", sort: (user) => user.translations, render: (user) => num(user.translations) },
];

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

  return (
    <div className={id ? "layout with-drawer" : "layout"}>
      <main className="page">
        <div className="page-head">
          <div>
            <h1>{t("Users", "Користувачі")}</h1>
            <p>
              {t(
                "Everyone who has used the bot in Discord at least once: a command, a button or a translation.",
                "Усі, хто хоч раз скористався ботом у Discord: командою, кнопкою чи перекладом.",
              )}
            </p>
          </div>
        </div>
        <div className="toolbar">
          <input
            className="field"
            type="search"
            placeholder={t("Name, @handle or ID", "Ім'я, @нік або ID")}
            aria-label={t("Filter users", "Фільтр користувачів")}
            value={filter}
            onChange={(event) => setFilter(event.target.value)}
          />
          <span className="spacer" />
          {data && <span className="count">{plural(rows.length, ["user", "users"], ["користувач", "користувачі", "користувачів"])}</span>}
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
  const { data, error, reload } = useApi<UserDetail>(`/users/${id}`);
  const user = data?.user.id === id ? data.user : undefined;
  usePageTitle(user ? (user.displayName ?? user.username) : null);

  return (
    <Drawer
      title={user ? (user.displayName ?? user.username) : t("User", "Користувач")}
      picture={user && <Avatar src={user.avatar} name={user.displayName ?? user.username} size={44} />}
      subtitle={user && `@${user.username}`}
      onClose={onClose}
    >
      {error && !user ? (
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
                `${num(data.redemptionsOk)} активовано, ${num(data.redemptionsAlready)} вже мали, ${num(data.redemptionsFailed)} не вдалося`,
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
                    <Link to={`/players/${encodeURIComponent(player.playerId)}`}>{player.name ?? player.playerId}</Link>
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
