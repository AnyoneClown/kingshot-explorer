import { useMemo, useState } from "react";
import { Link, useNavigate, useParams } from "react-router";

import type { UserDetail, UserRow } from "../types";
import { useApi } from "../api";
import { CopyId, Empty, Failure, Loading, Tag, When } from "../components/bits";
import { ServerLink } from "../components/domain";
import { Drawer } from "../components/Drawer";
import { type Column, Table } from "../components/Table";
import { date, num, plural } from "../format";

const COLUMNS: Column<UserRow>[] = [
  {
    key: "name",
    header: "Користувач",
    sort: (user) => (user.displayName ?? user.username).toLowerCase(),
    render: (user) => (
      <>
        <span className="primary">{user.displayName ?? user.username}</span>
        <span className="sub">@{user.username}</span>
      </>
    ),
  },
  { key: "id", header: "Discord ID", kind: "dim", render: (user) => <CopyId value={user.id} /> },
  { key: "seen", header: "Був у боті", sort: (user) => user.lastSeen, render: (user) => <When iso={user.lastSeen} /> },
  { key: "joined", header: "Уперше", kind: "dim", sort: (user) => user.joinedAt, render: (user) => date(user.joinedAt) },
  { key: "players", header: "Гравців додав", kind: "num", sort: (user) => user.players, render: (user) => num(user.players) },
  { key: "redemptions", header: "Активацій", kind: "num", sort: (user) => user.redemptions, render: (user) => num(user.redemptions) },
  { key: "translations", header: "Перекладів", kind: "num", sort: (user) => user.translations, render: (user) => num(user.translations) },
];

export function UsersPage() {
  const { id } = useParams();
  const navigate = useNavigate();
  const { data, error, reload } = useApi<UserRow[]>("/users");
  const [filter, setFilter] = useState("");

  const rows = useMemo(() => {
    const term = filter.trim().toLowerCase();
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
            <h1>Користувачі</h1>
            <p>Усі, хто хоч раз скористався ботом у Discord: командою, кнопкою чи перекладом.</p>
          </div>
        </div>
        <div className="toolbar">
          <input
            className="field"
            type="search"
            placeholder="Ім'я, @нік або ID"
            aria-label="Фільтр користувачів"
            value={filter}
            onChange={(event) => setFilter(event.target.value)}
          />
          <span className="spacer" />
          {data && <span className="count">{plural(rows.length, "користувач", "користувачі", "користувачів")}</span>}
        </div>
        {error && !data ? (
          <Failure message={error} retry={reload} />
        ) : !data ? (
          <Loading />
        ) : rows.length === 0 ? (
          <Empty title="Нікого не знайдено">Спробуйте іншу частину імені або повний Discord ID.</Empty>
        ) : (
          <Table
            label="Користувачі"
            columns={COLUMNS}
            rows={rows}
            rowKey={(user) => user.id}
            selectedKey={id}
            initialSort={{ key: "seen", descending: true }}
            onOpen={(user) => navigate(`/users/${user.id}`)}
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

  return (
    <Drawer title={user ? (user.displayName ?? user.username) : "Користувач"} subtitle={user && `@${user.username}`} onClose={onClose}>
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
            <dt>Уперше в боті</dt>
            <dd>{date(user.joinedAt)}</dd>
            <dt>Востаннє</dt>
            <dd>
              <When iso={user.lastSeen} />
            </dd>
            <dt>Активації</dt>
            <dd>
              {num(data.redemptionsOk)} успішних, {num(data.redemptionsFailed)} невдалих
            </dd>
            <dt>Сервери</dt>
            <dd>
              {data.guildIds.length === 0 ? (
                "не видно з журналів"
              ) : (
                <span className="tags">
                  {data.guildIds.map((guildId) => (
                    <ServerLink key={guildId} id={guildId} />
                  ))}
                </span>
              )}
            </dd>
          </dl>

          <h3>Додані гравці, {num(data.players.length)}</h3>
          {data.players.length === 0 ? (
            <p className="count">Цей користувач не додавав ігрових акаунтів.</p>
          ) : (
            <ul className="mini">
              {data.players.map((player) => (
                <li key={player.id}>
                  <div className="line">
                    <Link to={`/players/${encodeURIComponent(player.playerId)}`}>{player.name ?? player.playerId}</Link>
                    <span className="right">{player.kingdom ? `королівство ${player.kingdom}` : "королівство невідоме"}</span>
                  </div>
                  <div className="detail">
                    ID {player.playerId} {!player.enabled && <Tag tone="quiet">коди вимкнено</Tag>}
                  </div>
                </li>
              ))}
            </ul>
          )}

          <h3>Останні переклади, {num(user.translations)}</h3>
          {data.translations.length === 0 ? (
            <p className="count">Перекладів у журналі немає.</p>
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
