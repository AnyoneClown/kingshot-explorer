import { type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router";

import type { BulkResult, GuildRow, MoveResult, PlayerDetail, PlayerList, PlayerRow, ServerOverview } from "../types";
import { ApiError, access, get, notify, send, useAddressText, useApi } from "../api";
import { Avatar, CopyId, Empty, Failure, Loading, Named, Pager, Tag, When, pastTheEnd, stuckAbove } from "../components/bits";
import { RedemptionHistory, ResultTag } from "../components/domain";
import { Drawer } from "../components/Drawer";
import { type Column, Table } from "../components/Table";
import { BulkBar, Button, Checkbox, Modal, SelectField, Spinner, Switch, useToast } from "../components/ui";
import { date, num, plural, townCenter } from "../format";
import { t } from "../i18n";
import { serverLabel, useMe, useRoleCheck, useScope } from "../me";
import { usePageTitle } from "../pageTitle";
import { AddAccounts, CleanupLink, PublicSignupNote } from "./AddAccounts";
import { ImportAlliance } from "./ImportAlliance";
import defaultPortrait from "../assets/default-player.webp";

// After the bot is asked to check a photo (it looks every minute), the open player is read again at these moments.
const PHOTO_RECHECK_SECONDS = [30, 70, 120, 180];

const PAGE = 50;
/** The most accounts one change of several takes (api/schemas.py: MAX_BULK). */
const MOST_AT_ONCE = 500;
/** The longest page the API gives (api/reads.py: page_size), for selecting every match. */
const LONGEST_PAGE = 200;
/** The drawer's "Latest redemptions" holds this many (api/queries.py: get_player_detail). */
const LATEST_SHOWN = 60;

const accounts = (count: number): string => plural(count, ["account", "accounts"], ["акаунт", "акаунти", "акаунтів"]);
const playerName = (player: { name: string | null; playerId: string }): string => player.name ?? `ID ${player.playerId}`;
const failure = (error: unknown): string => (error instanceof Error ? error.message : String(error));

// On a phone the table shows the name, whether codes are on and the last code: what a member
// opens the page for. The rest is for a wide screen; the kingdom moves under the name.
const NAME: Column<PlayerRow> = {
  key: "name",
  header: t("Player", "Гравець"),
  render: (player) => (
    <Named picture={<Avatar src={player.avatar} name={player.name ?? player.playerId} square fallback={defaultPortrait} />}>
      <span className="primary">{player.name ?? t("No name", "Без імені")}</span>
      <span className="sub">ID {player.playerId}</span>
      {player.kingdom && <span className="sub narrow-only">{t(`Kingdom ${player.kingdom}`, `Кор-во ${player.kingdom}`)}</span>}
    </Named>
  ),
};
const KINGDOM: Column<PlayerRow> = {
  key: "kingdom",
  header: t("Kingdom", "Королівство"),
  narrow: "hide",
  render: (player) => player.kingdom ?? <span className="dim">{t("unknown", "невідоме")}</span>,
};
const TOWN_CENTER: Column<PlayerRow> = {
  key: "castle",
  header: t("Town Center", "Ратуша"),
  narrow: "hide",
  render: (player) => (player.castleLevel ? townCenter(player.castleLevel) : <span className="dim">{t("unknown", "невідомо")}</span>),
};

/** Whether codes are on. `paused`: the bot owners have paused the public sign-up's codes, so its accounts get none whatever their switch says. */
function codesColumn(paused: boolean): Column<PlayerRow> {
  return {
    key: "enabled",
    header: t("Codes", "Коди"),
    render: (player) =>
      !player.enabled ? (
        <Tag tone="quiet">{t("Off", "Вимк.")}</Tag>
      ) : paused && player.public ? (
        <span title={t("The bot owners have paused codes for accounts without a server.", "Власники бота призупинили коди для акаунтів без сервера.")}>
          <Tag tone="warn">{t("Paused", "Призупинено")}</Tag>
        </span>
      ) : (
        <Tag tone="good">{t("On", "Увімк.")}</Tag>
      ),
  };
}

/** The last code the bot tried for the account, with its best outcome: did today's code reach it? */
const LAST_CODE: Column<PlayerRow> = {
  key: "last",
  header: t("Last code", "Останній код"),
  render: (player) =>
    player.lastRedemption ? (
      <>
        <ResultTag row={player.lastRedemption} />
        <span className="sub">{player.lastRedemption.code}</span>
      </>
    ) : (
      <span className="dim">{t("none yet", "ще не було")}</span>
    ),
};
// The server tells only managers and owners who added an account; a member is told which are their own.
const ADDED_BY: Column<PlayerRow> = {
  key: "by",
  header: t("Added by", "Хто додав"),
  narrow: "hide",
  render: (player) =>
    player.addedById ? (
      <Named picture={<Avatar src={player.addedByAvatar} name={player.addedByName ?? player.addedById} size={22} />}>
        <span>{player.addedByName ?? player.addedById}</span>
      </Named>
    ) : (
      <span className="dim">{t("unknown", "невідомо")}</span>
    ),
};
const WHOSE: Column<PlayerRow> = {
  key: "whose",
  header: t("Added by", "Хто додав"),
  narrow: "hide",
  render: (player) => (player.mine ? <strong>{t("you", "ви")}</strong> : <span className="dim">{t("another member", "інший учасник")}</span>),
};
const SERVER: Column<PlayerRow> = {
  key: "server",
  header: t("Server", "Сервер"),
  narrow: "hide",
  render: (player) =>
    player.serverId ? (
      (player.serverName ?? player.serverId)
    ) : player.public ? (
      <Tag tone="quiet">{t("public sign-up", "публічна реєстрація")}</Tag>
    ) : (
      <span className="dim">{t("no server", "без сервера")}</span>
    ),
};
/** An entry of the owner's server filter: a server, the accounts of none, or the public sign-up's. */
function serverFilterLabel(value: string, name: string | null): string {
  if (value === "none") return t("No server (added before servers)", "Без сервера (додані до серверів)");
  if (value === "public") return t("Public sign-up", "Публічна реєстрація");
  return name ?? value;
}

const CREATED: Column<PlayerRow> = { key: "created", header: t("Added", "Додано"), kind: "dim", narrow: "hide", render: (player) => date(player.createdAt) };
const UPDATED: Column<PlayerRow> = { key: "updated", header: t("Updated", "Оновлено"), kind: "dim", narrow: "drop", render: (player) => <When iso={player.updatedAt} /> };

/**
 * The gift-code accounts of one server, of every server at once (an owner), or with `mine`
 * the ones the visitor added anywhere. What can be changed follows `canManage` on each row;
 * the server checks again.
 */
export function PlayersPage({ mine = false }: { mine?: boolean }) {
  const { id } = useParams();
  const navigate = useNavigate();
  const me = useMe();
  const scope = useScope();
  const toast = useToast();
  const mode = mine ? "mine" : scope.kind === "server" ? "server" : "all";
  const api = mine ? "/me/players" : `${scope.api}/players`;
  const page = mine ? "/me/players" : `${scope.base}/players`;
  const seesAdders = mode !== "mine" && scope.role !== "member";
  const paused = !me.publicSignup.redeem;

  const columns = useMemo(() => {
    const codes = codesColumn(paused);
    if (mode === "mine") return [NAME, codes, LAST_CODE, KINGDOM, TOWN_CENTER, SERVER, CREATED, UPDATED];
    if (mode === "all") return [NAME, codes, LAST_CODE, KINGDOM, TOWN_CENTER, SERVER, ADDED_BY, CREATED, UPDATED];
    // When an account's profile was last read is for whoever looks after the list, not a member.
    return seesAdders
      ? [NAME, codes, LAST_CODE, KINGDOM, TOWN_CENTER, ADDED_BY, CREATED, UPDATED]
      : [NAME, codes, LAST_CODE, KINGDOM, TOWN_CENTER, WHOSE, CREATED];
  }, [mode, seesAdders, paused]);

  const [params, setParams] = useSearchParams();

  const kingdom = params.get("kingdom") ?? "";
  const state = params.get("state") ?? "";
  const sort = params.get("sort") ?? "created";
  const onlyMine = mode === "server" && params.get("mine") === "true";
  const ofServer = mode === "all" ? (params.get("server") ?? "") : "";
  const offset = Number(params.get("offset") ?? 0) || 0;
  // In a server: to its list. In "My accounts": without a server, through the public sign-up.
  const canAdd = mode === "server" || (mode === "mine" && (me.isOwner || me.publicSignup.open));
  // A member of a server adds to their server: its managers see the account, and its codes don't
  // wait for every server's accounts. Without a server is the second choice, while it is open.
  // On "My accounts" the scope is the server the member opened last.
  const toServer = mode === "mine" && !me.isOwner && scope.kind === "server" && scope.server ? scope.server : null;
  const adding = canAdd && params.get("add") === "1";
  const [addRunning, setAddRunning] = useState(false);
  // Putting a whole alliance on the list is for the server's managers (and the bot owners).
  const canImport = mode === "server" && scope.role !== "member";
  const importing = canImport && params.get("import") === "1";
  const [importRunning, setImportRunning] = useState(false);

  // Changing a filter starts again from the first page. The next page of results is a step of
  // its own (Back returns to the page before); a filter or a dialog replaces the address.
  const change = (name: string, value: string) => {
    const next = new URLSearchParams(params);
    if (value) next.set(name, value);
    else next.delete(name);
    if (name !== "offset") next.delete("offset");
    setParams(next, { replace: name !== "offset" });
  };

  const [text, setText] = useAddressText(params.get("q") ?? "", (term) => change("q", term));

  const turnPage = (value: number) => change("offset", value ? String(value) : "");
  // The pager is under the table: the next page starts from its top, not from the pager.
  // This runs after the page has moved, as the router puts back the place the last entry
  // was scrolled to (the same list keeps one position), which would be the pager again.
  const top = useRef<HTMLDivElement>(null);
  const shownOffset = useRef(offset);
  useEffect(() => {
    if (shownOffset.current === offset) return;
    shownOffset.current = offset;
    const toolbar = top.current;
    if (toolbar && toolbar.getBoundingClientRect().top < stuckAbove(toolbar)) toolbar.scrollIntoView({ block: "start" });
  }, [offset]);

  const clearFilters = () => {
    const next = new URLSearchParams(params);
    for (const name of ["q", "kingdom", "state", "mine", "server", "offset"]) next.delete(name);
    setText("");
    setParams(next, { replace: true });
  };

  const query = new URLSearchParams({ limit: String(PAGE), offset: String(offset), sort });
  if (params.get("q")) query.set("q", params.get("q")!);
  if (kingdom) query.set("kingdom", kingdom);
  if (state) query.set("state", state);
  if (onlyMine) query.set("mine", "true");
  if (ofServer) query.set("server", ofServer);
  const { data, error, loading, reload } = useApi<PlayerList>(`${api}?${query}`);
  // The last accounts of the last page were removed: show the page that is last now.
  const lastPage = loading ? null : pastTheEnd(data, offset, PAGE);
  useEffect(() => {
    if (lastPage === null) return;
    const next = new URLSearchParams(params);
    if (lastPage) next.set("offset", String(lastPage));
    else next.delete("offset");
    setParams(next, { replace: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [lastPage]);
  // The limits and how much of them is used, where accounts are added.
  const overview = useApi<ServerOverview>(mode === "server" ? `${scope.api}/overview` : null);
  useRoleCheck(overview.data?.server.role);
  // The list says it too, at every request: a role taken away shows on the next page or search.
  useRoleCheck(mode === "server" ? data?.server?.role : undefined);

  // What stays in the address when a row opens or closes: the filters, not the dialog.
  const kept = new URLSearchParams(params);
  kept.delete("add");
  kept.delete("import");
  const search = kept.toString() ? `?${kept}` : "";
  const filtered = Boolean(params.get("q") || kingdom || state || onlyMine || ofServer);
  // A member may add here unless members can't add at all on this bot (the dialog says why).
  const mayAddHere = scope.role !== "member" || (overview.data?.limits.maxOwned ?? 1) > 0;

  const refresh = () => {
    reload();
    overview.reload();
  };

  // --- several accounts at once ------------------------------------------------------------
  const [picked, setPicked] = useState<Set<string>>(new Set());
  // Every row seen, by ID: what the picked ones are (public, kingdom) when they span pages.
  const known = useRef(new Map<string, PlayerRow>());
  useEffect(() => {
    for (const row of data?.rows ?? []) known.current.set(row.playerId, row);
  }, [data]);
  const pickedRows = (): PlayerRow[] => [...picked].map((playerId) => known.current.get(playerId)).filter((row): row is PlayerRow => row !== undefined);
  const [working, setWorking] = useState<string>();
  const [removing, setRemoving] = useState(false);
  const [moving, setMoving] = useState(false);
  const canMove = me.isOwner && mode !== "mine";
  const picking = Boolean(data?.rows.some((row) => row.canManage));
  // "Select all found" counts on the total, which is right only when every row found can be
  // changed. A member on a server's list sees the other members' accounts too but can change
  // only their own, so there it would promise more than it picks and never go away.
  const everyRowManageable = mode === "mine" || scope.role !== "member";

  const tooMany = (): boolean => {
    if (picked.size <= MOST_AT_ONCE) return false;
    toast.bad(t(`One change takes up to ${MOST_AT_ONCE} accounts. Select fewer.`, `За одну зміну можна обробити до ${MOST_AT_ONCE} акаунтів. Виберіть менше.`));
    return true;
  };

  const bulk = async (action: "enable" | "disable" | "remove") => {
    const pausedOnes = paused && action === "enable" ? pickedRows().filter((row) => row.public).length : 0;
    const result = await send<BulkResult>("POST", `${api}/bulk`, { action, playerIds: [...picked] });
    const changed = result.changed.length;
    const left = [
      result.refused.length > 0 &&
        t(
          `${accounts(result.refused.length)} added by someone else stayed as before.`,
          plural(
            result.refused.length,
            ["", ""],
            ["акаунт, який додав хтось інший, лишився без змін.", "акаунти, які додав хтось інший, лишилися без змін.", "акаунтів, які додав хтось інший, лишилися без змін."],
          ),
        ),
      result.notFound.length > 0 &&
        t(`${accounts(result.notFound.length)} no longer on this list.`, `${accounts(result.notFound.length)} уже немає в цьому списку.`),
    ]
      .filter(Boolean)
      .join(" ");
    if (changed === 0) {
      toast.bad(`${t("Nothing was changed.", "Нічого не змінено.")} ${left}`.trim());
    } else {
      const done =
        action === "remove"
          ? t(`Removed ${accounts(changed)} from the list.`, `Вилучено зі списку: ${accounts(changed)}.`)
          : action === "enable"
            ? pausedOnes > 0
              ? t(
                  `Codes switched on for ${accounts(changed)}. ${accounts(pausedOnes)} without a server get none for now: the bot owners have paused codes for them.`,
                  `Коди увімкнено: ${accounts(changed)}. ${accounts(pausedOnes)} без сервера поки не отримують нічого: власники бота призупинили для них коди.`,
                )
              : t(
                  `Codes switched on for ${accounts(changed)}. The bot is redeeming the active codes for them.`,
                  `Коди увімкнено: ${accounts(changed)}. Бот уже активує для них чинні коди.`,
                )
            : t(`Codes switched off for ${accounts(changed)}.`, `Коди вимкнено: ${accounts(changed)}.`);
      toast.good(`${done} ${left}`.trim());
    }
    setPicked(new Set());
    refresh();
    // How many the visitor may still add, and whether they can still sign in, may have changed.
    if (action === "remove" && mode === "mine") access.doubt();
  };

  // Ticking the header box ticks the page; this goes on through every page of the search.
  const selectAll = async () => {
    if (!data) return;
    setWorking("all");
    try {
      const next = new Set(picked);
      const ask = new URLSearchParams(query);
      ask.set("limit", String(LONGEST_PAGE));
      for (let at = 0; at < data.total && next.size < MOST_AT_ONCE; at += LONGEST_PAGE) {
        ask.set("offset", String(at));
        const page = await get<PlayerList>(`${api}?${ask}`);
        for (const row of page.rows) {
          known.current.set(row.playerId, row);
          if (row.canManage && next.size < MOST_AT_ONCE) next.add(row.playerId);
        }
        if (page.rows.length < LONGEST_PAGE) break;
      }
      setPicked(next);
      if (next.size >= MOST_AT_ONCE && data.total > MOST_AT_ONCE) {
        toast.info(
          t(
            `Selected the first ${MOST_AT_ONCE}: one change takes up to ${MOST_AT_ONCE} accounts.`,
            `Вибрано перші ${MOST_AT_ONCE}: за одну зміну можна обробити до ${MOST_AT_ONCE} акаунтів.`,
          ),
        );
      }
    } catch (problem: unknown) {
      toast.bad(failure(problem));
    } finally {
      setWorking(undefined);
    }
  };

  const switchPicked = (action: "enable" | "disable") => {
    if (tooMany()) return;
    setWorking(action);
    bulk(action)
      .catch((problem: unknown) => toast.bad(failure(problem)))
      .finally(() => setWorking(undefined));
  };

  // Whether the removed ones could be added back: one added without a server can't while the
  // bot owners keep that sign-up closed, and someone in no server who removes their last
  // account can't even sign in again.
  const removal = (() => {
    const rows = removing ? pickedRows() : [];
    const publicOnes = rows.filter((row) => row.public).length;
    const noWayBack = publicOnes > 0 && !me.isOwner && !me.publicSignup.open;
    return { publicOnes, noWayBack, lastOnes: noWayBack && me.servers.length === 0 && me.publicSignup.owned <= picked.size };
  })();

  const head =
    mode === "mine" && me.servers.length === 0 && !me.isOwner
      ? {
          title: t("Every KingShot gift code, redeemed for you", "Кожен подарунковий код KingShot активується за вас"),
          text: t(
            "Add your Governor ID and the bot redeems every new gift code for your account as soon as it appears, the way it does for the players of its Discord servers. You don't have to join any server. You can switch the codes off or remove the account here at any time.",
            "Додайте свій ID правителя, і бот активуватиме для вашого акаунта кожен новий подарунковий код, щойно той з'явиться, так само як для гравців своїх Discord-серверів. Приєднуватися до сервера не потрібно. Вимкнути коди або вилучити акаунт можна тут будь-коли.",
          ),
        }
      : mode === "mine" && toServer
      ? {
          title: t("My accounts", "Мої акаунти"),
          text: t(
            `Every KingShot account you added to the bot's gift-code list, in any server. You can switch codes off or on, or remove accounts here, one at a time or several at once. Add new ones to ${serverLabel(toServer)}: its managers see them, and they get codes with its other accounts.`,
            `Усі акаунти KingShot, які ви додали до списку подарункових кодів бота, на будь-якому сервері. Тут можна вимкнути чи ввімкнути коди або вилучити акаунти, по одному чи кілька одразу. Нові додавайте на ${serverLabel(toServer)}: їх бачать менеджери сервера, і коди вони отримують разом з іншими його акаунтами.`,
          ),
        }
      : mode === "mine"
      ? {
          title: t("My accounts", "Мої акаунти"),
          text: canAdd
            ? t(
                "Every KingShot account you added to the bot's gift-code list, in a server or without one. You can switch codes off or on, or remove accounts here, one at a time or several at once. An account added here belongs to no server; to put one on a server's list, add it from that server's players.",
                "Усі акаунти KingShot, які ви додали до списку подарункових кодів бота, на сервері чи без нього. Тут можна вимкнути чи ввімкнути коди або вилучити акаунти, по одному чи кілька одразу. Акаунт, доданий тут, не належить жодному серверу; щоб додати його до списку сервера, додайте його зі сторінки гравців цього сервера.",
              )
            : t(
                "Every KingShot account you added to the bot's gift-code list, in any server. You can switch codes off or on, or remove accounts here, one at a time or several at once. To add an account, open the players of a server.",
                "Усі акаунти KingShot, які ви додали до списку подарункових кодів бота, на будь-якому сервері. Тут можна вимкнути чи ввімкнути коди або вилучити акаунти, по одному чи кілька одразу. Щоб додати акаунт, відкрийте гравців сервера.",
              ),
        }
      : mode === "all"
        ? {
            title: t("Players", "Гравці"),
            text: t(
              "Every KingShot account on the gift-code list, in all servers and in none. The bot redeems codes for those who have it switched on.",
              "Усі акаунти KingShot у списку подарункових кодів: на всіх серверах і без сервера. Бот активує коди для тих, у кого це увімкнено.",
            ),
          }
        : {
            title: t("Players", "Гравці"),
            text: t(
              "KingShot accounts added in this server. The bot redeems every new gift code for those who have it switched on.",
              "Акаунти KingShot, додані на цьому сервері. Бот активує кожен новий подарунковий код для тих, у кого це увімкнено.",
            ),
          };

  return (
    <div className={id ? "layout with-drawer" : "layout"}>
      <main className="page">
        <div className="page-head">
          <div>
            <h1>{head.title}</h1>
            <p>{head.text}</p>
          </div>
          {toServer ? (
            <div className="page-actions">
              {canAdd && (
                <Button aria-busy={addRunning || undefined} onClick={() => change("add", "1")}>
                  {addRunning && <Spinner />}
                  {addRunning ? t("Adding…", "Додаю…") : t("Add without a server", "Додати без сервера")}
                </Button>
              )}
              <Link
                className="button primary"
                to={`${scope.base}/players?add=1`}
                title={t(`Add to ${serverLabel(toServer)}`, `Додати на ${serverLabel(toServer)}`)}
              >
                <span className="button-label">
                  {t(`Add to ${serverLabel(toServer)}`, `Додати на ${serverLabel(toServer)}`)}
                </span>
              </Link>
            </div>
          ) : (
            canAdd && (
              <div className="page-actions">
                {canImport && (
                  <Button aria-busy={importRunning || undefined} onClick={() => change("import", "1")}>
                    {importRunning && <Spinner />}
                    {importRunning ? t("Importing…", "Імпортую…") : t("Import an alliance", "Імпортувати альянс")}
                  </Button>
                )}
                <Button variant="primary" aria-busy={addRunning || undefined} onClick={() => change("add", "1")}>
                  {addRunning && <Spinner />}
                  {addRunning ? t("Adding…", "Додаю…") : t("Add accounts", "Додати акаунти")}
                </Button>
              </div>
            )
          )}
        </div>
        {mode === "server" && overview.data && <LimitsNote overview={overview.data} />}
        {mode === "mine" && <PublicSignupNote />}
        <div className="toolbar" ref={top}>
          <input
            className="field"
            type="search"
            placeholder={seesAdders ? t("Name, Governor ID or who added", "Ім'я, ID правителя або хто додав") : t("Name or Governor ID", "Ім'я або ID правителя")}
            aria-label={t("Search players", "Пошук гравців")}
            value={text}
            onChange={(event) => setText(event.target.value)}
          />
          {mode === "all" && (
            <select className="field" aria-label={t("Server", "Сервер")} value={ofServer} onChange={(event) => change("server", event.target.value)}>
              <option value="">{t("All servers", "Усі сервери")}</option>
              {data?.servers.map((entry) => (
                <option key={entry.id ?? "none"} value={entry.id ?? "none"}>
                  {serverFilterLabel(entry.id ?? "none", entry.name)} ({num(entry.players)})
                </option>
              ))}
              {/* The filter in the address stays visible when no account matches it any more. */}
              {ofServer && data && !data.servers.some((entry) => (entry.id ?? "none") === ofServer) && (
                <option value={ofServer}>
                  {serverFilterLabel(ofServer, me.servers.find((server) => server.id === ofServer)?.name ?? null)} (0)
                </option>
              )}
            </select>
          )}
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
            <option value="on">{t("Codes on", "Коди увімк.")}</option>
            <option value="off">{t("Codes off", "Коди вимк.")}</option>
          </select>
          <select className="field" aria-label={t("Order", "Порядок")} value={sort} onChange={(event) => change("sort", event.target.value)}>
            <option value="created">{t("Newest first", "Спершу нові")}</option>
            <option value="updated">{t("Recently updated", "Нещодавно оновлені")}</option>
            <option value="name">{t("By name", "За іменем")}</option>
            <option value="kingdom">{t("By kingdom", "За королівством")}</option>
            <option value="castle">{t("Lowest Town Center first", "Найнижча Ратуша першою")}</option>
          </select>
          {mode === "server" && <Checkbox label={t("Only mine", "Лише мої")} checked={onlyMine} onChange={(on) => change("mine", on ? "true" : "")} />}
          <span className="spacer" />
          {data && <span className="count">{plural(data.total, ["player", "players"], ["гравець", "гравці", "гравців"])}</span>}
        </div>
        {error && !data ? (
          <Failure message={error} retry={reload} />
        ) : !data || lastPage !== null ? (
          <Loading lines={10} />
        ) : data.rows.length === 0 ? (
          onlyMine && !params.get("q") && !kingdom && !state ? (
            // "Added by you: 0" on the overview leads here: the next step, not "clear the filters".
            <Empty
              title={t("You haven't added an account in this server", "Ви ще не додали акаунт на цьому сервері")}
              actions={
                <>
                  <Button onClick={() => change("mine", "")}>{t("Show every account", "Показати всі акаунти")}</Button>
                  {mayAddHere && (
                    <Button variant="primary" onClick={() => change("add", "1")}>
                      {t("Add my account", "Додати мій акаунт")}
                    </Button>
                  )}
                </>
              }
            >
              {mayAddHere
                ? t(
                    "Add your KingShot account by its Governor ID and the bot will redeem every new gift code for it.",
                    "Додайте свій акаунт KingShot за ID правителя, і бот активуватиме для нього кожен новий подарунковий код.",
                  )
                : t(
                    "On this bot members can't add accounts themselves. Ask a manager of the server to add yours.",
                    "На цьому боті учасники не можуть самі додавати акаунти. Попросіть менеджера сервера додати ваш.",
                  )}
            </Empty>
          ) : filtered ? (
            <Empty title={t("No players found", "Гравців не знайдено")} actions={<Button onClick={clearFilters}>{t("Clear the filters", "Зняти фільтри")}</Button>}>
              {t("Change the search or clear the filters.", "Змініть пошук або зніміть фільтри.")}
            </Empty>
          ) : mode === "server" ? (
            <Empty
              title={t("No accounts on this server's list yet", "У списку цього сервера ще немає акаунтів")}
              actions={
                mayAddHere && (
                  <Button variant="primary" onClick={() => change("add", "1")}>
                    {t("Add accounts", "Додати акаунти")}
                  </Button>
                )
              }
            >
              {t(
                "Add a KingShot account by its Governor ID and the bot will redeem every new gift code for it.",
                "Додайте акаунт KingShot за ID правителя, і бот активуватиме для нього кожен новий подарунковий код.",
              )}
            </Empty>
          ) : mode === "mine" && toServer ? (
            <Empty
              title={t("You haven't added an account yet", "Ви ще не додали жодного акаунта")}
              actions={
                <Link
                  className="button primary"
                  to={`${scope.base}/players?add=1`}
                  title={t(`Add to ${serverLabel(toServer)}`, `Додати на ${serverLabel(toServer)}`)}
                >
                  <span className="button-label">
                    {t(`Add to ${serverLabel(toServer)}`, `Додати на ${serverLabel(toServer)}`)}
                  </span>
                </Link>
              }
            >
              {t(
                `Add your KingShot account by its Governor ID in ${serverLabel(toServer)}, and the bot will redeem every new gift code for it.`,
                `Додайте свій акаунт KingShot за ID правителя на ${serverLabel(toServer)}, і бот активуватиме для нього кожен новий подарунковий код.`,
              )}
            </Empty>
          ) : mode === "mine" ? (
            <Empty
              title={t("You haven't added an account yet", "Ви ще не додали жодного акаунта")}
              actions={
                canAdd ? (
                  <Button variant="primary" onClick={() => change("add", "1")}>
                    {t("Add my account", "Додати мій акаунт")}
                  </Button>
                ) : scope.kind === "server" ? (
                  <Link className="button primary" to={`${scope.base}/players?add=1`}>
                    {t("Add accounts", "Додати акаунти")}
                  </Link>
                ) : undefined
              }
            >
              {canAdd
                ? t(
                    "Add a KingShot account by its Governor ID and the bot will redeem every new gift code for it.",
                    "Додайте акаунт KingShot за ID правителя, і бот активуватиме для нього кожен новий подарунковий код.",
                  )
                : t(
                    "An account is added in a server: open a server's players and add it by its Governor ID.",
                    "Акаунт додають на сервері: відкрийте гравців сервера і додайте його за ID правителя.",
                  )}
            </Empty>
          ) : (
            <Empty title={t("The list is empty", "Список порожній")}>{t("Nobody has added an account yet.", "Ще ніхто не додав жодного акаунта.")}</Empty>
          )
        ) : (
          <>
            <Table
              label={head.title}
              columns={columns}
              rows={data.rows}
              rowKey={(player) => player.playerId}
              selectedKey={id}
              stale={loading}
              rowHref={(player) => `${page}/${encodeURIComponent(player.playerId)}${search}`}
              picked={picking ? picked : undefined}
              onPick={picking ? setPicked : undefined}
              pickLabel={playerName}
              canPick={(player) => player.canManage}
            />
            <BulkBar
              count={picking ? picked.size : 0}
              label={plural(picked.size, ["account selected", "accounts selected"], ["акаунт вибрано", "акаунти вибрано", "акаунтів вибрано"])}
              onClear={() => setPicked(new Set())}
            >
              {everyRowManageable &&
                data.total > data.rows.length &&
                picked.size < Math.min(data.total, MOST_AT_ONCE) &&
                data.rows.every((row) => !row.canManage || picked.has(row.playerId)) && (
                <Button small busy={working === "all"} disabled={Boolean(working)} onClick={selectAll}>
                  {data.total > MOST_AT_ONCE
                    ? t(`Select the first ${MOST_AT_ONCE}`, `Вибрати перші ${MOST_AT_ONCE}`)
                    : t(`Select all ${num(data.total)} found`, `Вибрати всі знайдені: ${num(data.total)}`)}
                </Button>
              )}
              <Button small busy={working === "enable"} disabled={Boolean(working)} onClick={() => switchPicked("enable")}>
                {t("Switch codes on", "Увімкнути коди")}
              </Button>
              <Button small busy={working === "disable"} disabled={Boolean(working)} onClick={() => switchPicked("disable")}>
                {t("Switch codes off", "Вимкнути коди")}
              </Button>
              {canMove && (
                <Button small disabled={Boolean(working)} onClick={() => !tooMany() && setMoving(true)}>
                  {t("Move to a server", "Перенести на сервер")}
                </Button>
              )}
              <Button small variant="destructive" disabled={Boolean(working)} onClick={() => !tooMany() && setRemoving(true)}>
                {t("Remove", "Вилучити")}
              </Button>
            </BulkBar>
            <Pager total={data.total} offset={offset} limit={PAGE} onChange={turnPage} />
          </>
        )}
      </main>
      {id && (
        <PlayerDrawer
          id={id}
          api={api}
          mode={mode}
          onClose={() => navigate(`${page}${search}`)}
          onChanged={refresh}
        />
      )}

      {mode === "server" && (
        <AddAccounts api={scope.api} open={adding} onOpen={() => change("add", "1")} onClose={() => change("add", "")} overview={overview.data} onChanged={refresh} onRunning={setAddRunning} />
      )}
      {mode === "mine" && canAdd && (
        <AddAccounts
          api="/me"
          publicSignup={me.publicSignup}
          open={adding}
          onOpen={() => change("add", "1")}
          onClose={() => change("add", "")}
          overview={undefined}
          onChanged={() => {
            refresh();
            // How many the visitor may still add changed: ask who they are again.
            access.doubt();
          }}
          onRunning={setAddRunning}
        />
      )}

      {canImport && (
        <ImportAlliance api={scope.api} open={importing} onOpen={() => change("import", "1")} onClose={() => change("import", "")} onChanged={refresh} onRunning={setImportRunning} />
      )}

      <RemoveDialog
        open={removing}
        title={t(`Remove ${accounts(picked.size)} from the list?`, `Вилучити зі списку: ${accounts(picked.size)}?`)}
        onConfirm={() => bulk("remove")}
        alternative={removal.noWayBack ? { label: t("Switch codes off instead", "Натомість вимкнути коди"), run: () => bulk("disable") } : undefined}
        onClose={() => setRemoving(false)}
      >
        {removal.noWayBack
          ? t(
              `The bot will stop redeeming codes for them. ${accounts(removal.publicOnes)} of them were added without a server, and the bot owners have closed that sign-up for now: they can't be added back until it opens again. To stop the codes for now, switch them off instead.`,
              `Бот перестане активувати для них коди. ${accounts(removal.publicOnes)} з них додано без сервера, а власники бота поки закрили таку реєстрацію: додати їх знову не вийде, доки її не відкриють. Щоб поки зупинити коди, краще вимкніть їх.`,
            )
          : t(
              "The bot will stop redeeming codes for them. They can be added again later by their Governor IDs.",
              "Бот перестане активувати для них коди. Пізніше їх можна додати знову за ID правителя.",
            )}
        {removal.lastOnes &&
          ` ${t(
            "These are all your accounts: without one, you can't sign in to this site again while the sign-up is closed.",
            "Це всі ваші акаунти: без жодного ви не зможете знову ввійти на сайт, поки реєстрацію закрито.",
          )}`}
      </RemoveDialog>

      {canMove && (
        <MoveAccounts
          open={moving}
          ids={picked}
          players={moving ? pickedRows() : []}
          onClose={() => setMoving(false)}
          onMoved={() => {
            setPicked(new Set());
            refresh();
          }}
        />
      )}
    </div>
  );
}

/** How much of the two limits is used: the visitor's own (a member's) and the server's. */
function LimitsNote({ overview }: { overview: ServerOverview }) {
  const scope = useScope();
  const { totals, limits } = overview;
  const lines: string[] = [];
  if (scope.role === "member") {
    lines.push(
      limits.maxOwned === 0
        ? t("Members can't add accounts themselves on this bot: ask a manager of the server.", "На цьому боті учасники не можуть самі додавати акаунти: зверніться до менеджера сервера.")
        : t(
            `You have added ${num(totals.myOwned)} of the ${num(limits.maxOwned)} accounts a member may add, counted over all servers.`,
            `Ви додали ${num(totals.myOwned)} з ${num(limits.maxOwned)} акаунтів, дозволених учаснику, разом на всіх серверах.`,
          ),
    );
  }
  const listFull = limits.serverLimit !== null && totals.limitUsed >= limits.serverLimit;
  if (limits.serverLimit !== null) {
    lines.push(
      t(
        `This server's list holds ${num(totals.limitUsed)} of ${num(limits.serverLimit)} accounts.`,
        `У списку цього сервера ${num(totals.limitUsed)} з ${num(limits.serverLimit)} акаунтів.`,
      ),
    );
    // What over the limit does (services/player_registry_service.py: cap_per_server): the
    // accounts members added last wait for room, and nobody adds more.
    if (totals.limitUsed > limits.serverLimit) {
      lines.push(
        t(
          `Over the limit, the bot redeems codes only for the first ${num(limits.serverLimit)} switched-on accounts, by when they were added: the newest wait without codes, and nobody can add more, until accounts are removed.`,
          `Понад ліміт бот активує коди лише для перших ${num(limits.serverLimit)} увімкнених акаунтів за часом додавання: найновіші чекають без кодів, і ніхто не може додати більше, доки акаунти не вилучать.`,
        ),
      );
    } else if (listFull) {
      lines.push(t("Nobody can add more until accounts are removed.", "Ніхто не може додати більше, доки акаунти не вилучать."));
    }
    if (scope.role === "owner") lines.push(t("Accounts added by the bot owners don't count.", "Акаунти, додані власниками бота, не рахуються."));
  }
  if (lines.length === 0) return null;
  const full = (scope.role === "member" && limits.maxOwned > 0 && totals.myOwned >= limits.maxOwned) || listFull;
  return (
    <p className={full ? "limits full" : "limits"}>
      {lines.join(" ")}
      {listFull && scope.role !== "member" && (
        <>
          {" "}
          <CleanupLink />
        </>
      )}
    </p>
  );
}


interface MoveProps {
  open: boolean;
  ids: ReadonlySet<string>;
  /** The accounts being moved, as far as the page knows them: to warn about another kingdom. */
  players: PlayerRow[];
  onClose: () => void;
  onMoved: () => void;
}

/** For an owner: give the ticked accounts to a server, or to none. */
function MoveAccounts({ open, ids, players, onClose, onMoved }: MoveProps) {
  const me = useMe();
  const toast = useToast();
  const [target, setTarget] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  // The servers' kingdoms, so the owner sees which server is which kingdom before moving.
  const guilds = useApi<GuildRow[]>(open ? "/servers" : null);
  const kingdomOf = (serverId: string): number | null => guilds.data?.find((guild) => guild.id === serverId)?.kingdomId ?? null;
  const targetKingdom = target && target !== "none" ? kingdomOf(target) : null;
  const elsewhere = targetKingdom === null ? 0 : players.filter((player) => player.kingdom !== null && Number(player.kingdom) !== targetKingdom).length;

  useEffect(() => {
    if (open) setError(undefined);
  }, [open]);

  const move = () => {
    setBusy(true);
    setError(undefined);
    send<MoveResult>("POST", "/players/move", { playerIds: [...ids], serverId: target === "none" ? null : target })
      .then((result) => {
        const moved = result.moved.length;
        const gone = result.notFound.length > 0 ? t(` ${accounts(result.notFound.length)} no longer on the list.`, ` ${accounts(result.notFound.length)} уже немає у списку.`) : "";
        if (moved === 0) toast.info(t("Nothing to move: they are already there.", "Переносити нічого: вони вже там.") + gone);
        else toast.good(t(`Moved ${accounts(moved)}.`, `Перенесено: ${accounts(moved)}.`) + gone);
        onMoved();
        onClose();
      })
      .catch((problem: unknown) => {
        if (problem instanceof ApiError && problem.status === 409) {
          const room = problem.room ?? 0;
          setError(
            t(
              `That server's list has room for ${accounts(room)} more added by members. Nothing was moved: select fewer, or raise the server's limit.`,
              `У списку цього сервера є місце ще на ${plural(room, ["", ""], ["акаунт, доданий учасником", "акаунти, додані учасниками", "акаунтів, доданих учасниками"])}. Нічого не перенесено: виберіть менше або збільште ліміт сервера.`,
            ),
          );
        } else if (problem instanceof ApiError && problem.status === 404) {
          setError(t("The bot is not in that server any more. Nothing was moved.", "Бота вже немає на цьому сервері. Нічого не перенесено."));
        } else {
          setError(failure(problem));
        }
      })
      .finally(() => setBusy(false));
  };

  return (
    <Modal
      open={open}
      title={t(`Move ${accounts(ids.size)}`, `Перенести: ${accounts(ids.size)}`)}
      onClose={() => !busy && onClose()}
      footer={
        <>
          {error && (
            <span className="modal-error" role="alert">
              {error}
            </span>
          )}
          <Button disabled={busy} onClick={onClose}>
            {t("Cancel", "Скасувати")}
          </Button>
          <Button variant="primary" busy={busy} disabled={!target} onClick={move}>
            {t("Move", "Перенести")}
          </Button>
        </>
      }
    >
      <div className="form">
        <SelectField
          label={t("Where to", "Куди")}
          hint={t(
            "The accounts will be seen and managed by the people of that server. Those that get codes will have the active ones redeemed.",
            "Акаунти бачитимуть і ними керуватимуть люди цього сервера. Для тих, що отримують коди, бот активує чинні.",
          )}
          value={target}
          onChange={(event) => setTarget(event.target.value)}
          data-autofocus=""
        >
          <option value="" disabled>
            {t("Choose a server", "Оберіть сервер")}
          </option>
          {me.servers.map((server) => {
            const kingdom = kingdomOf(server.id);
            return (
              <option key={server.id} value={server.id}>
                {serverLabel(server)}
                {kingdom !== null ? ` · ${t(`kingdom ${kingdom}`, `королівство ${kingdom}`)}` : ""}
              </option>
            );
          })}
          <option value="none">{t("No server", "Без сервера")}</option>
        </SelectField>
        {target === "none" && (
          <p className="form-notice">
            {t(
              "Accounts added through the public sign-up return to it; the others join the old accounts without a server. Only the bot owners and whoever added them see these.",
              "Акаунти з публічної реєстрації повернуться до неї; інші стануть старими акаунтами без сервера. Їх бачать лише власники бота і той, хто додав.",
            )}
          </p>
        )}
        {elsewhere > 0 && (
          <p className="form-notice warn">
            {t(
              `${accounts(elsewhere)} of these play in another kingdom than this server's ${targetKingdom}.`,
              `${accounts(elsewhere)} з цих грають не в королівстві цього сервера (${targetKingdom}).`,
            )}
          </p>
        )}
      </div>
    </Modal>
  );
}

interface DrawerProps {
  id: string;
  /** Start of the accounts' API addresses for this list. */
  api: string;
  mode: "server" | "all" | "mine";
  onClose: () => void;
  onChanged: () => void;
}

function PlayerDrawer({ id, api, mode, onClose, onChanged }: DrawerProps) {
  const me = useMe();
  const scope = useScope();
  const toast = useToast();
  const address = `${api}/${encodeURIComponent(id)}`;
  const { data, error, reload } = useApi<PlayerDetail>(address);
  const player = data?.player.playerId === id ? data.player : undefined;
  const [saving, setSaving] = useState(false);
  const [removing, setRemoving] = useState(false);
  const [moving, setMoving] = useState(false);
  usePageTitle(player ? playerName(player) : null);
  // The bot owners have paused the codes of every account without a server: its own switch waits.
  const paused = Boolean(player?.public) && !me.publicSignup.redeem;
  // Removed while the sign-up without a server is closed, it can't come back (docs/web.md).
  const noWayBack = Boolean(player?.public) && !me.isOwner && !me.publicSignup.open;

  // The bot checks the player's in-game photo within a minute or two (at most once a day per
  // player); the player is read again meanwhile, so a new photo shows without a reload.
  useEffect(() => {
    let gone = false;
    const timers: number[] = [];
    notify<{ queued: boolean }>(`/players/${encodeURIComponent(id)}/photo-check`).then((answer) => {
      if (gone || !answer?.queued) return;
      for (const seconds of PHOTO_RECHECK_SECONDS) timers.push(window.setTimeout(reload, seconds * 1000));
    });
    return () => {
      gone = true;
      timers.forEach((timer) => window.clearTimeout(timer));
    };
  }, [id, reload]);

  // A new photo is shown in the list behind the drawer too.
  const shownPhoto = useRef<{ id: string; avatar: string | null } | null>(null);
  const photo = player?.avatar;
  useEffect(() => {
    if (photo === undefined) return;
    const before = shownPhoto.current;
    shownPhoto.current = { id, avatar: photo };
    if (before?.id === id && before.avatar !== photo) onChanged();
  }, [id, photo, onChanged]);

  const flip = (enabled: boolean): Promise<void> => {
    setSaving(true);
    return send<PlayerRow>("PATCH", address, { enabled })
      .then((changed) => {
        toast.good(
          !enabled
            ? t(`Codes are off for ${playerName(changed)}.`, `Коди вимкнено для ${playerName(changed)}.`)
            : paused
              ? t(
                  `Codes are on for ${playerName(changed)}, but the bot owners have paused codes for accounts without a server: it gets them once that is back on.`,
                  `Коди для ${playerName(changed)} увімкнено, але власники бота призупинили коди для акаунтів без сервера: він отримає їх, щойно це ввімкнуть.`,
                )
              : t(`Codes are on for ${playerName(changed)}. The bot is redeeming the active ones now.`, `Коди увімкнено для ${playerName(changed)}. Бот уже активує чинні.`),
        );
        reload();
        onChanged();
      })
      .catch((problem: unknown) => {
        toast.bad(failure(problem));
        reload();
      })
      .finally(() => setSaving(false));
  };

  // Where this account's full log can be read: its server if the visitor can open it, else an owner's log of everything.
  const logBase =
    mode === "server"
      ? scope.base
      : mode === "all"
        ? ""
        : player?.serverId && me.servers.some((server) => server.id === player.serverId)
          ? `/s/${player.serverId}`
          : me.isOwner
            ? ""
            : null;

  return (
    <Drawer
      title={player ? (player.name ?? t("No name", "Без імені")) : t("Player", "Гравець")}
      picture={player && <Avatar src={player.avatar} name={player.name ?? player.playerId} size={44} square fallback={defaultPortrait} />}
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
            <dt>{t("Governor ID", "ID правителя")}</dt>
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
            <dt>{t("Town Center", "Ратуша")}</dt>
            <dd>{player.castleLevel ? townCenter(player.castleLevel) : t("unknown", "невідомо")}</dd>
            {mode !== "server" && (
              <>
                <dt>{t("Server", "Сервер")}</dt>
                <dd>
                  {!player.serverId && player.public ? (
                    <>
                      <Tag tone="quiet">{t("public sign-up", "публічна реєстрація")}</Tag>
                      <span className="sub">
                        {t(
                          "Belongs to no server: its codes come after every server's accounts.",
                          "Не належить жодному серверу: коди для нього йдуть після акаунтів усіх серверів.",
                        )}
                      </span>
                    </>
                  ) : !player.serverId ? (
                    <>
                      {t("no server", "без сервера")}
                      <span className="sub">{t("Added before accounts belonged to servers.", "Додано до того, як акаунти стали належати серверам.")}</span>
                    </>
                  ) : me.servers.some((server) => server.id === player.serverId) ? (
                    <Link to={`/s/${player.serverId}/players`}>{player.serverName ?? player.serverId}</Link>
                  ) : (
                    (player.serverName ?? player.serverId)
                  )}
                </dd>
              </>
            )}
            <dt>{t("Added by", "Хто додав")}</dt>
            <dd>
              {player.mine ? (
                t("you", "ви")
              ) : player.addedById ? (
                me.isOwner ? (
                  <Link to={`/users/${player.addedById}`}>{player.addedByName ?? player.addedById}</Link>
                ) : (
                  (player.addedByName ?? player.addedById)
                )
              ) : (
                t("another member", "інший учасник")
              )}
            </dd>
            <dt>{t("Added", "Додано")}</dt>
            <dd>{date(player.createdAt)}</dd>
            {player.canManage && (
              <>
                <dt>{t("Updated", "Оновлено")}</dt>
                <dd>
                  <When iso={player.updatedAt} />
                </dd>
              </>
            )}
            <dt>{t("Gift codes", "Подарункові коди")}</dt>
            <dd>
              {/* Codes, each once with its best outcome: "already had it" has the reward, so it is no failure. */}
              {t(
                `${num(data.ok)} redeemed, ${num(data.already)} already had it, ${num(data.failed)} failed.`,
                `Активовано: ${num(data.ok)}, вже мав: ${num(data.already)}, не вдалося: ${num(data.failed)}.`,
              )}{" "}
              {logBase !== null && <Link to={`${logBase}/redemptions?player=${encodeURIComponent(player.playerId)}`}>{t("Full log", "Увесь журнал")}</Link>}
            </dd>
          </dl>

          {player.canManage ? (
            <div className="manage">
              <Switch
                label={t("Redeem gift codes for this account", "Активувати подарункові коди для цього акаунта")}
                hint={
                  player.enabled && paused
                    ? t(
                        "On, but paused: the bot owners have paused codes for accounts without a server. It gets codes again once that is back on.",
                        "Увімкнено, але призупинено: власники бота призупинили коди для акаунтів без сервера. Він знову отримуватиме коди, щойно це ввімкнуть.",
                      )
                    : player.enabled
                      ? t("On: the bot redeems every new code for it.", "Увімкнено: бот активує для нього кожен новий код.")
                      : t("Off: the bot skips it until you switch it back on.", "Вимкнено: бот пропускає його, доки ви не ввімкнете знову.")
                }
                checked={player.enabled}
                busy={saving}
                onChange={flip}
              />
              <div className="manage-actions">
                {me.isOwner && (
                  <Button small onClick={() => setMoving(true)}>
                    {t("Move to a server", "Перенести на сервер")}
                  </Button>
                )}
                <Button variant="destructive" small onClick={() => setRemoving(true)}>
                  {t("Remove from the list", "Вилучити зі списку")}
                </Button>
              </div>
            </div>
          ) : (
            <p className="manage-note">
              {player.enabled && paused
                ? t(
                    "Codes are paused: the bot owners have paused codes for accounts without a server.",
                    "Коди призупинено: власники бота призупинили коди для акаунтів без сервера.",
                  )
                : player.enabled
                ? t("The bot redeems codes for this account. Whoever added it, or a manager of the server, can switch that off.", "Бот активує коди для цього акаунта. Вимкнути це може той, хто його додав, або менеджер сервера.")
                : t("Codes are switched off for this account. Whoever added it, or a manager of the server, can switch them on.", "Коди для цього акаунта вимкнено. Увімкнути їх може той, хто його додав, або менеджер сервера.")}
            </p>
          )}

          <h3>{t("Latest redemptions", "Останні активації")}</h3>
          {data.redemptions.length === 0 ? (
            <p className="empty-line">
              {t(
                "The bot hasn't redeemed any code for this player yet.",
                "Для цього гравця бот ще не активував жодного коду.",
              )}
            </p>
          ) : (
            <>
              <RedemptionHistory rows={data.redemptions} by="code" />
              {data.redemptions.length >= LATEST_SHOWN && (
                <p className="count">{t(`Showing the latest ${LATEST_SHOWN}.`, `Показано останні ${LATEST_SHOWN}.`)}</p>
              )}
            </>
          )}

          <RemoveDialog
            open={removing}
            title={t(`Remove ${playerName(player)} from the list?`, `Вилучити ${playerName(player)} зі списку?`)}
            onConfirm={() =>
              send("DELETE", address).then(() => {
                toast.good(t(`${playerName(player)} is removed from the list.`, `${playerName(player)} вилучено зі списку.`));
                // How many the visitor may still add, and whether they can still sign in, may have changed.
                if (player.mine) access.doubt();
                onChanged();
                onClose();
              })
            }
            alternative={
              noWayBack && player.enabled ? { label: t("Switch codes off instead", "Натомість вимкнути коди"), run: () => flip(false) } : undefined
            }
            onClose={() => setRemoving(false)}
          >
            {noWayBack
              ? t(
                  "The bot will stop redeeming codes for this account. It was added without a server, and the bot owners have closed that sign-up for now: it can't be added back until it opens again. To stop the codes for now, switch them off instead.",
                  "Бот перестане активувати коди для цього акаунта. Його додано без сервера, а власники бота поки закрили таку реєстрацію: додати його знову не вийде, доки її не відкриють. Щоб поки зупинити коди, краще вимкніть їх.",
                )
              : t(
                  "The bot will stop redeeming codes for this account. It can be added again later by its Governor ID.",
                  "Бот перестане активувати коди для цього акаунта. Пізніше його можна додати знову за ID правителя.",
                )}
            {noWayBack &&
              me.servers.length === 0 &&
              me.publicSignup.owned <= 1 &&
              ` ${t(
                "It is your only account: without it, you can't sign in to this site again while the sign-up is closed.",
                "Це ваш єдиний акаунт: без нього ви не зможете знову ввійти на сайт, поки реєстрацію закрито.",
              )}`}
          </RemoveDialog>

          {me.isOwner && (
            <MoveAccounts
              open={moving}
              ids={new Set([player.playerId])}
              players={[player]}
              onClose={() => setMoving(false)}
              onMoved={() => {
                reload();
                onChanged();
              }}
            />
          )}
        </>
      )}
    </Drawer>
  );
}

interface RemoveProps {
  open: boolean;
  title: string;
  children: ReactNode;
  /** Removes. While the promise runs the dialog stays open and busy; a rejection is shown in it. */
  onConfirm: () => Promise<unknown>;
  /** A milder way to the same end, offered beside Remove: switching the codes off. */
  alternative?: { label: string; run: () => Promise<unknown> | void };
  onClose: () => void;
}

/**
 * Asks before removing accounts. Like ConfirmDialog, with room for the milder choice when a
 * removal can't be undone (an account without a server while that sign-up is closed).
 */
function RemoveDialog({ open, title, children, onConfirm, alternative, onClose }: RemoveProps) {
  const [busy, setBusy] = useState<"remove" | "other">();
  const [error, setError] = useState<string>();

  useEffect(() => {
    if (open) setError(undefined);
  }, [open]);

  const run = (which: "remove" | "other", action: () => Promise<unknown> | void) => {
    setBusy(which);
    setError(undefined);
    Promise.resolve()
      .then(action)
      .then(onClose)
      .catch((problem: unknown) => setError(failure(problem)))
      .finally(() => setBusy(undefined));
  };

  return (
    <Modal
      open={open}
      title={title}
      onClose={() => !busy && onClose()}
      footer={
        <>
          {error && (
            <span className="modal-error" role="alert">
              {error}
            </span>
          )}
          <Button disabled={Boolean(busy)} onClick={onClose} data-autofocus={alternative ? undefined : ""}>
            {t("Cancel", "Скасувати")}
          </Button>
          {alternative && (
            <Button busy={busy === "other"} disabled={Boolean(busy)} onClick={() => run("other", alternative.run)} data-autofocus="">
              {alternative.label}
            </Button>
          )}
          <Button variant="destructive" busy={busy === "remove"} disabled={Boolean(busy)} onClick={() => run("remove", onConfirm)}>
            {t("Remove", "Вилучити")}
          </Button>
        </>
      }
    >
      <p>{children}</p>
    </Modal>
  );
}
