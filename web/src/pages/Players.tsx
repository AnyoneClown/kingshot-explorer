import { useEffect, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router";

import type { PlayerDetail, PlayerList, PlayerRow } from "../types";
import { useApi, useDebounced } from "../api";
import { CopyId, Empty, Failure, Loading, Pager, Tag, When } from "../components/bits";
import { RedemptionHistory } from "../components/domain";
import { Drawer } from "../components/Drawer";
import { type Column, Table } from "../components/Table";
import { date, num, plural } from "../format";

const PAGE = 50;

const COLUMNS: Column<PlayerRow>[] = [
  {
    key: "name",
    header: "Гравець",
    render: (player) => (
      <>
        <span className="primary">{player.name ?? "Без імені"}</span>
        <span className="sub">ID {player.playerId}</span>
      </>
    ),
  },
  { key: "kingdom", header: "Королівство", render: (player) => player.kingdom ?? <span className="dim">невідоме</span> },
  { key: "castle", header: "Замок", render: (player) => player.castleLevel ?? <span className="dim">невідомо</span> },
  {
    key: "enabled",
    header: "Коди",
    render: (player) => (player.enabled ? <Tag tone="good">Отримує</Tag> : <Tag tone="quiet">Вимкнено</Tag>),
  },
  { key: "by", header: "Хто додав", render: (player) => player.addedByName ?? player.addedById },
  { key: "created", header: "Додано", kind: "dim", render: (player) => date(player.createdAt) },
  { key: "updated", header: "Оновлено", kind: "dim", render: (player) => <When iso={player.updatedAt} /> },
];

export function PlayersPage() {
  const { id } = useParams();
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const [text, setText] = useState(params.get("q") ?? "");
  const term = useDebounced(text.trim());

  const kingdom = params.get("kingdom") ?? "";
  const state = params.get("state") ?? "";
  const sort = params.get("sort") ?? "created";
  const offset = Number(params.get("offset") ?? 0) || 0;

  // Changing a filter starts again from the first page.
  const change = (name: string, value: string) => {
    const next = new URLSearchParams(params);
    if (value) next.set(name, value);
    else next.delete(name);
    if (name !== "offset") next.delete("offset");
    setParams(next, { replace: true });
  };

  useEffect(() => {
    if (term !== (params.get("q") ?? "")) change("q", term);
    // Only the settled search text drives this.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [term]);

  const query = new URLSearchParams({ limit: String(PAGE), offset: String(offset), sort });
  if (params.get("q")) query.set("q", params.get("q")!);
  if (kingdom) query.set("kingdom", kingdom);
  if (state) query.set("state", state);
  const { data, error, loading, reload } = useApi<PlayerList>(`/players?${query}`);
  const search = params.toString();
  const back = `/players${search ? `?${search}` : ""}`;

  return (
    <div className={id ? "layout with-drawer" : "layout"}>
      <main className="page">
        <div className="page-head">
          <div>
            <h1>Гравці</h1>
            <p>Ігрові акаунти KingShot у спільному списку подарункових кодів. Бот активує коди для тих, у кого це увімкнено.</p>
          </div>
        </div>
        <div className="toolbar">
          <input
            className="field"
            type="search"
            placeholder="Ім'я, ID гравця або хто додав"
            aria-label="Пошук гравців"
            value={text}
            onChange={(event) => setText(event.target.value)}
          />
          <select className="field" aria-label="Королівство" value={kingdom} onChange={(event) => change("kingdom", event.target.value)}>
            <option value="">Усі королівства</option>
            {data?.kingdoms.map((entry) => (
              <option key={entry.kingdom} value={entry.kingdom}>
                {entry.kingdom} ({num(entry.players)})
              </option>
            ))}
          </select>
          <select className="field" aria-label="Стан кодів" value={state} onChange={(event) => change("state", event.target.value)}>
            <option value="">Будь-який стан</option>
            <option value="on">Отримують коди</option>
            <option value="off">Коди вимкнено</option>
          </select>
          <select className="field" aria-label="Порядок" value={sort} onChange={(event) => change("sort", event.target.value)}>
            <option value="created">Спершу нові</option>
            <option value="updated">Нещодавно оновлені</option>
            <option value="name">За іменем</option>
            <option value="kingdom">За королівством</option>
          </select>
          <span className="spacer" />
          {data && <span className="count">{plural(data.total, "гравець", "гравці", "гравців")}</span>}
        </div>
        {error && !data ? (
          <Failure message={error} retry={reload} />
        ) : !data ? (
          <Loading lines={10} />
        ) : data.rows.length === 0 ? (
          <Empty title="Гравців не знайдено">Змініть пошук або зніміть фільтри.</Empty>
        ) : (
          <>
            <Table
              label="Гравці"
              columns={COLUMNS}
              rows={data.rows}
              rowKey={(player) => player.playerId}
              selectedKey={id}
              stale={loading}
              onOpen={(player) => navigate(`/players/${encodeURIComponent(player.playerId)}${search ? `?${search}` : ""}`)}
            />
            <Pager total={data.total} offset={offset} limit={PAGE} onChange={(value) => change("offset", value ? String(value) : "")} />
          </>
        )}
      </main>
      {id && <PlayerDrawer id={id} onClose={() => navigate(back)} />}
    </div>
  );
}

function PlayerDrawer({ id, onClose }: { id: string; onClose: () => void }) {
  const { data, error, reload } = useApi<PlayerDetail>(`/players/${encodeURIComponent(id)}`);
  const player = data?.player.playerId === id ? data.player : undefined;

  return (
    <Drawer title={player ? (player.name ?? "Без імені") : "Гравець"} subtitle={`ID ${id}`} onClose={onClose}>
      {error && !player ? (
        <Failure message={error} retry={reload} />
      ) : !player || !data ? (
        <Loading />
      ) : (
        <>
          <dl className="props">
            <dt>ID гравця</dt>
            <dd>
              <CopyId value={player.playerId} />
            </dd>
            {player.playerUid && (
              <>
                <dt>UID</dt>
                <dd>
                  <CopyId value={player.playerUid} />
                </dd>
              </>
            )}
            <dt>Королівство</dt>
            <dd>{player.kingdom ?? "невідоме"}</dd>
            <dt>Замок</dt>
            <dd>{player.castleLevel ?? "невідомо"}</dd>
            <dt>Коди</dt>
            <dd>{player.enabled ? <Tag tone="good">Отримує</Tag> : <Tag tone="quiet">Вимкнено</Tag>}</dd>
            <dt>Хто додав</dt>
            <dd>
              <Link to={`/users/${player.addedById}`}>{player.addedByName ?? player.addedById}</Link>
            </dd>
            <dt>Додано</dt>
            <dd>{date(player.createdAt)}</dd>
            <dt>Активації</dt>
            <dd>
              {num(data.ok)} успішних, {num(data.failed)} невдалих.{" "}
              <Link to={`/redemptions?player=${encodeURIComponent(player.playerId)}`}>Увесь журнал</Link>
            </dd>
          </dl>
          <h3>Останні активації</h3>
          {data.redemptions.length === 0 ? (
            <p className="count">Для цього гравця бот ще не активував жодного коду.</p>
          ) : (
            <RedemptionHistory rows={data.redemptions} by="code" />
          )}
        </>
      )}
    </Drawer>
  );
}
