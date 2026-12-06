import { useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router";

import type { PlayerDetail, PlayerList, PlayerRow } from "../types";
import { notify, send, useApi, useDebounced } from "../api";
import { Avatar, CopyId, Empty, Failure, Loading, Named, Pager, Tag, When } from "../components/bits";
import { RedemptionHistory } from "../components/domain";
import { Drawer } from "../components/Drawer";
import { type Column, Table } from "../components/Table";
import { date, num, plural } from "../format";
import { t } from "../i18n";
import { useIsAdmin } from "../me";

const PAGE = 50;

const COLUMNS: Column<PlayerRow>[] = [
  {
    key: "name",
    header: t("Player", "Гравець"),
    render: (player) => (
      <Named picture={<Avatar src={player.avatar} name={player.name ?? player.playerId} square />}>
        <span className="primary">{player.name ?? t("No name", "Без імені")}</span>
        <span className="sub">ID {player.playerId}</span>
      </Named>
    ),
  },
  { key: "kingdom", header: t("Kingdom", "Королівство"), render: (player) => player.kingdom ?? <span className="dim">{t("unknown", "невідоме")}</span> },
  { key: "castle", header: t("Castle", "Замок"), render: (player) => player.castleLevel ?? <span className="dim">{t("unknown", "невідомо")}</span> },
  {
    key: "enabled",
    header: t("Codes", "Коди"),
    render: (player) => (player.enabled ? <Tag tone="good">{t("On", "Отримує")}</Tag> : <Tag tone="quiet">{t("Off", "Вимкнено")}</Tag>),
  },
  // Only an admin is told who added a player; a user's table has no such column.
  { key: "by", header: t("Added by", "Хто додав"), render: (player) => player.addedByName ?? player.addedById },
  { key: "created", header: t("Added", "Додано"), kind: "dim", render: (player) => date(player.createdAt) },
  { key: "updated", header: t("Updated", "Оновлено"), kind: "dim", render: (player) => <When iso={player.updatedAt} /> },
];

export function PlayersPage() {
  const { id } = useParams();
  const navigate = useNavigate();
  const admin = useIsAdmin();
  const columns = useMemo(() => (admin ? COLUMNS : COLUMNS.filter((column) => column.key !== "by")), [admin]);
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
            <h1>{t("Players", "Гравці")}</h1>
            <p>
              {t(
                "KingShot game accounts on the shared gift-code list. The bot redeems codes for those who have it switched on.",
                "Ігрові акаунти KingShot у спільному списку подарункових кодів. Бот активує коди для тих, у кого це увімкнено.",
              )}
            </p>
          </div>
        </div>
        <div className="toolbar">
          <input
            className="field"
            type="search"
            placeholder={admin ? t("Name, player ID or who added", "Ім'я, ID гравця або хто додав") : t("Name or player ID", "Ім'я або ID гравця")}
            aria-label={t("Search players", "Пошук гравців")}
            value={text}
            onChange={(event) => setText(event.target.value)}
          />
          <select className="field" aria-label={t("Kingdom", "Королівство")} value={kingdom} onChange={(event) => change("kingdom", event.target.value)}>
            <option value="">{t("All kingdoms", "Усі королівства")}</option>
            {data?.kingdoms.map((entry) => (
              <option key={entry.kingdom} value={entry.kingdom}>
                {entry.kingdom} ({num(entry.players)})
              </option>
            ))}
          </select>
          <select className="field" aria-label={t("Codes state", "Стан кодів")} value={state} onChange={(event) => change("state", event.target.value)}>
            <option value="">{t("Any state", "Будь-який стан")}</option>
            <option value="on">{t("Codes on", "Отримують коди")}</option>
            <option value="off">{t("Codes off", "Коди вимкнено")}</option>
          </select>
          <select className="field" aria-label={t("Order", "Порядок")} value={sort} onChange={(event) => change("sort", event.target.value)}>
            <option value="created">{t("Newest first", "Спершу нові")}</option>
            <option value="updated">{t("Recently updated", "Нещодавно оновлені")}</option>
            <option value="name">{t("By name", "За іменем")}</option>
            <option value="kingdom">{t("By kingdom", "За королівством")}</option>
          </select>
          <span className="spacer" />
          {data && <span className="count">{plural(data.total, ["player", "players"], ["гравець", "гравці", "гравців"])}</span>}
        </div>
        {error && !data ? (
          <Failure message={error} retry={reload} />
        ) : !data ? (
          <Loading lines={10} />
        ) : data.rows.length === 0 ? (
          <Empty title={t("No players found", "Гравців не знайдено")}>{t("Change the search or clear the filters.", "Змініть пошук або зніміть фільтри.")}</Empty>
        ) : (
          <>
            <Table
              label={t("Players", "Гравці")}
              columns={columns}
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
      {id && <PlayerDrawer id={id} onClose={() => navigate(back)} onChanged={reload} />}
    </div>
  );
}

function PlayerDrawer({ id, onClose, onChanged }: { id: string; onClose: () => void; onChanged: () => void }) {
  const { data, error, reload } = useApi<PlayerDetail>(`/players/${encodeURIComponent(id)}`);
  const player = data?.player.playerId === id ? data.player : undefined;
  const admin = useIsAdmin();

  // The bot checks the player's in-game photo within minutes (at most once a day per player).
  useEffect(() => {
    notify(`/players/${encodeURIComponent(id)}/photo-check`);
  }, [id]);

  return (
    <Drawer
      title={player ? (player.name ?? t("No name", "Без імені")) : t("Player", "Гравець")}
      picture={player && <Avatar src={player.avatar} name={player.name ?? player.playerId} size={44} square />}
      subtitle={`ID ${id}`}
      onClose={onClose}
    >
      {error && !player ? (
        <Failure message={error} retry={reload} />
      ) : !player || !data ? (
        <Loading />
      ) : (
        <>
          <dl className="props">
            <dt>{t("Player ID", "ID гравця")}</dt>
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
            <dt>{t("Kingdom", "Королівство")}</dt>
            <dd>{player.kingdom ?? t("unknown", "невідоме")}</dd>
            <dt>{t("Castle", "Замок")}</dt>
            <dd>{player.castleLevel ?? t("unknown", "невідомо")}</dd>
            <dt>{t("Codes", "Коди")}</dt>
            <dd>
              {player.enabled ? <Tag tone="good">{t("On", "Отримує")}</Tag> : <Tag tone="quiet">{t("Off", "Вимкнено")}</Tag>}
              {admin && (
                <CodesSwitch
                  player={player}
                  onChanged={() => {
                    reload();
                    onChanged();
                  }}
                />
              )}
            </dd>
            {player.addedById && (
              <>
                <dt>{t("Added by", "Хто додав")}</dt>
                <dd>
                  <Link to={`/users/${player.addedById}`}>{player.addedByName ?? player.addedById}</Link>
                </dd>
              </>
            )}
            <dt>{t("Added", "Додано")}</dt>
            <dd>{date(player.createdAt)}</dd>
            <dt>{t("Redemptions", "Активації")}</dt>
            <dd>
              {t(`${num(data.ok)} successful, ${num(data.failed)} failed.`, `${num(data.ok)} успішних, ${num(data.failed)} невдалих.`)}{" "}
              <Link to={`/redemptions?player=${encodeURIComponent(player.playerId)}`}>{t("Full log", "Увесь журнал")}</Link>
            </dd>
          </dl>
          <h3>{t("Latest redemptions", "Останні активації")}</h3>
          {data.redemptions.length === 0 ? (
            <p className="count">
              {t(
                "The bot hasn't redeemed any code for this player yet.",
                "Для цього гравця бот ще не активував жодного коду.",
              )}
            </p>
          ) : (
            <RedemptionHistory rows={data.redemptions} by="code" />
          )}
        </>
      )}
    </Drawer>
  );
}

/** For an admin: whether the bot redeems new codes for this player. It can be switched back. */
function CodesSwitch({ player, onChanged }: { player: PlayerRow; onChanged: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();

  const flip = () => {
    setBusy(true);
    setError(undefined);
    send<PlayerRow>("PATCH", `/players/${encodeURIComponent(player.playerId)}`, { enabled: !player.enabled })
      .then(onChanged)
      .catch((failure: unknown) => setError(failure instanceof Error ? failure.message : String(failure)))
      .finally(() => setBusy(false));
  };

  return (
    <div className="action">
      <button type="button" className="button" disabled={busy} onClick={flip}>
        {busy ? t("Saving…", "Зберігаю…") : player.enabled ? t("Switch codes off", "Вимкнути коди") : t("Switch codes on", "Увімкнути коди")}
      </button>
      <span className={error ? "action-note bad" : "action-note"} role={error ? "alert" : undefined}>
        {error ??
          (player.enabled
            ? t("The bot will stop redeeming new codes for this player.", "Бот перестане активувати для гравця нові коди.")
            : t("The bot will redeem new codes for this player again.", "Бот знову активуватиме для гравця нові коди."))}
      </span>
    </div>
  );
}
