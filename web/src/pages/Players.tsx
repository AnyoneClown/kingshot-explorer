import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router";

import type { BulkResult, MoveResult, PlayerDetail, PlayerList, PlayerRow, ServerOverview } from "../types";
import { ApiError, access, notify, send, useApi, useDebounced } from "../api";
import { Avatar, CopyId, Empty, Failure, Loading, Named, Pager, Tag, When } from "../components/bits";
import { RedemptionHistory } from "../components/domain";
import { Drawer } from "../components/Drawer";
import { type Column, Table } from "../components/Table";
import { BulkBar, Button, Checkbox, ConfirmDialog, Modal, SelectField, Spinner, Switch, useToast } from "../components/ui";
import { date, num, plural } from "../format";
import { t } from "../i18n";
import { serverLabel, useMe, useRoleCheck, useScope } from "../me";
import { AddAccounts, PublicSignupNote } from "./AddAccounts";
import { ImportAlliance } from "./ImportAlliance";
import defaultPortrait from "../assets/default-player.webp";

// After the bot is asked to check a photo (it looks every minute), the open player is read again at these moments.
const PHOTO_RECHECK_SECONDS = [30, 70, 120, 180];

const PAGE = 50;
/** The most accounts one change of several takes (api/schemas.py: MAX_BULK). */
const MOST_AT_ONCE = 500;

const accounts = (count: number): string => plural(count, ["account", "accounts"], ["акаунт", "акаунти", "акаунтів"]);
const playerName = (player: { name: string | null; playerId: string }): string => player.name ?? `ID ${player.playerId}`;
const failure = (error: unknown): string => (error instanceof Error ? error.message : String(error));

const NAME: Column<PlayerRow> = {
  key: "name",
  header: t("Player", "Гравець"),
  render: (player) => (
    <Named picture={<Avatar src={player.avatar} name={player.name ?? player.playerId} square fallback={defaultPortrait} />}>
      <span className="primary">{player.name ?? t("No name", "Без імені")}</span>
      <span className="sub">ID {player.playerId}</span>
    </Named>
  ),
};
const KINGDOM: Column<PlayerRow> = { key: "kingdom", header: t("Kingdom", "Королівство"), render: (player) => player.kingdom ?? <span className="dim">{t("unknown", "невідоме")}</span> };
const CASTLE: Column<PlayerRow> = { key: "castle", header: t("Castle", "Замок"), render: (player) => player.castleLevel ?? <span className="dim">{t("unknown", "невідомо")}</span> };
const CODES: Column<PlayerRow> = {
  key: "enabled",
  header: t("Codes", "Коди"),
  render: (player) => (player.enabled ? <Tag tone="good">{t("On", "Отримує")}</Tag> : <Tag tone="quiet">{t("Off", "Вимкнено")}</Tag>),
};
// The server tells only managers and owners who added an account; a member is told which are their own.
const ADDED_BY: Column<PlayerRow> = {
  key: "by",
  header: t("Added by", "Хто додав"),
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
  render: (player) => (player.mine ? <strong>{t("you", "ви")}</strong> : <span className="dim">{t("another member", "інший учасник")}</span>),
};
const SERVER: Column<PlayerRow> = {
  key: "server",
  header: t("Server", "Сервер"),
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

const CREATED: Column<PlayerRow> = { key: "created", header: t("Added", "Додано"), kind: "dim", render: (player) => date(player.createdAt) };
const UPDATED: Column<PlayerRow> = { key: "updated", header: t("Updated", "Оновлено"), kind: "dim", render: (player) => <When iso={player.updatedAt} /> };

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

  const columns = useMemo(() => {
    if (mode === "mine") return [NAME, KINGDOM, CASTLE, CODES, SERVER, CREATED, UPDATED];
    if (mode === "all") return [NAME, KINGDOM, CASTLE, CODES, SERVER, ADDED_BY, CREATED, UPDATED];
    return [NAME, KINGDOM, CASTLE, CODES, seesAdders ? ADDED_BY : WHOSE, CREATED, UPDATED];
  }, [mode, seesAdders]);

  const [params, setParams] = useSearchParams();
  const [text, setText] = useState(params.get("q") ?? "");
  const term = useDebounced(text.trim());

  const kingdom = params.get("kingdom") ?? "";
  const state = params.get("state") ?? "";
  const sort = params.get("sort") ?? "created";
  const onlyMine = mode === "server" && params.get("mine") === "true";
  const ofServer = mode === "all" ? (params.get("server") ?? "") : "";
  const offset = Number(params.get("offset") ?? 0) || 0;
  // In a server: to its list. In "My accounts": without a server, through the public sign-up.
  const canAdd = mode === "server" || (mode === "mine" && (me.isOwner || me.publicSignup.open));
  const adding = canAdd && params.get("add") === "1";
  const [addRunning, setAddRunning] = useState(false);
  // Putting a whole alliance on the list is for the server's managers (and the bot's owners).
  const canImport = mode === "server" && scope.role !== "member";
  const importing = canImport && params.get("import") === "1";
  const [importRunning, setImportRunning] = useState(false);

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
  if (onlyMine) query.set("mine", "true");
  if (ofServer) query.set("server", ofServer);
  const { data, error, loading, reload } = useApi<PlayerList>(`${api}?${query}`);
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

  const refresh = () => {
    reload();
    overview.reload();
  };

  // --- several accounts at once ------------------------------------------------------------
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [working, setWorking] = useState<string>();
  const [removing, setRemoving] = useState(false);
  const [moving, setMoving] = useState(false);
  const canMove = me.isOwner && mode !== "mine";
  const picking = Boolean(data?.rows.some((row) => row.canManage));

  const tooMany = (): boolean => {
    if (picked.size <= MOST_AT_ONCE) return false;
    toast.bad(t(`One change takes up to ${MOST_AT_ONCE} accounts. Select fewer.`, `За одну зміну можна обробити до ${MOST_AT_ONCE} акаунтів. Виберіть менше.`));
    return true;
  };

  const bulk = async (action: "enable" | "disable" | "remove") => {
    const result = await send<BulkResult>("POST", `${api}/bulk`, { action, playerIds: [...picked] });
    const changed = result.changed.length;
    const left = [
      result.refused.length > 0 &&
        t(
          `${accounts(result.refused.length)} added by someone else stayed as before.`,
          `${accounts(result.refused.length)}, які додав хтось інший, лишилися без змін.`,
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
            ? t(
                `Codes switched on for ${accounts(changed)}. The bot is redeeming the active codes for them.`,
                `Коди увімкнено: ${accounts(changed)}. Бот уже активує для них чинні коди.`,
              )
            : t(`Codes switched off for ${accounts(changed)}.`, `Коди вимкнено: ${accounts(changed)}.`);
      toast.good(`${done} ${left}`.trim());
    }
    setPicked(new Set());
    refresh();
  };

  const switchPicked = (action: "enable" | "disable") => {
    if (tooMany()) return;
    setWorking(action);
    bulk(action)
      .catch((problem: unknown) => toast.bad(failure(problem)))
      .finally(() => setWorking(undefined));
  };

  const head =
    mode === "mine" && me.servers.length === 0 && !me.isOwner
      ? {
          title: t("Every KingShot gift code, redeemed for you", "Кожен подарунковий код KingShot активується за вас"),
          text: t(
            "Add your Governor ID and the bot redeems every new gift code for your account as soon as it appears, the way it does for the players of its Discord servers. You don't have to join any server. You can switch the codes off or remove the account here at any time.",
            "Додайте свій ID правителя, і бот активуватиме для вашого акаунта кожен новий подарунковий код, щойно той з'явиться, так само як для гравців своїх Discord-серверів. Приєднуватися до сервера не потрібно. Вимкнути коди або вилучити акаунт можна тут будь-коли.",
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
          {canAdd && (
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
          )}
        </div>
        {mode === "server" && overview.data && <LimitsNote overview={overview.data} />}
        {mode === "mine" && <PublicSignupNote />}
        <div className="toolbar">
          <input
            className="field"
            type="search"
            placeholder={seesAdders ? t("Name, player ID or who added", "Ім'я, ID гравця або хто додав") : t("Name or player ID", "Ім'я або ID гравця")}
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
            <option value="on">{t("Codes on", "Отримують коди")}</option>
            <option value="off">{t("Codes off", "Коди вимкнено")}</option>
          </select>
          <select className="field" aria-label={t("Order", "Порядок")} value={sort} onChange={(event) => change("sort", event.target.value)}>
            <option value="created">{t("Newest first", "Спершу нові")}</option>
            <option value="updated">{t("Recently updated", "Нещодавно оновлені")}</option>
            <option value="name">{t("By name", "За іменем")}</option>
            <option value="kingdom">{t("By kingdom", "За королівством")}</option>
          </select>
          {mode === "server" && <Checkbox label={t("Only mine", "Лише мої")} checked={onlyMine} onChange={(on) => change("mine", on ? "true" : "")} />}
          <span className="spacer" />
          {data && <span className="count">{plural(data.total, ["player", "players"], ["гравець", "гравці", "гравців"])}</span>}
        </div>
        {error && !data ? (
          <Failure message={error} retry={reload} />
        ) : !data ? (
          <Loading lines={10} />
        ) : data.rows.length === 0 ? (
          filtered ? (
            <Empty title={t("No players found", "Гравців не знайдено")}>{t("Change the search or clear the filters.", "Змініть пошук або зніміть фільтри.")}</Empty>
          ) : mode === "server" ? (
            <Empty
              title={t("No accounts on this server's list yet", "У списку цього сервера ще немає акаунтів")}
              actions={
                <Button variant="primary" onClick={() => change("add", "1")}>
                  {t("Add accounts", "Додати акаунти")}
                </Button>
              }
            >
              {t(
                "Add a KingShot account by its player ID and the bot will redeem every new gift code for it.",
                "Додайте акаунт KingShot за ID гравця, і бот активуватиме для нього кожен новий подарунковий код.",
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
                    "An account is added in a server: open a server's players and add it by its player ID.",
                    "Акаунт додають на сервері: відкрийте гравців сервера і додайте його за ID гравця.",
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
              onOpen={(player) => navigate(`${page}/${encodeURIComponent(player.playerId)}${search}`)}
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
            <Pager total={data.total} offset={offset} limit={PAGE} onChange={(value) => change("offset", value ? String(value) : "")} />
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

      <ConfirmDialog
        open={removing}
        destructive
        title={t(`Remove ${accounts(picked.size)} from the list?`, `Вилучити зі списку: ${accounts(picked.size)}?`)}
        confirmLabel={t("Remove", "Вилучити")}
        onConfirm={() => bulk("remove")}
        onClose={() => setRemoving(false)}
      >
        {t(
          "The bot will stop redeeming codes for them. They can be added again later by their player IDs.",
          "Бот перестане активувати для них коди. Пізніше їх можна додати знову за ID гравця.",
        )}
      </ConfirmDialog>

      {canMove && (
        <MoveAccounts
          open={moving}
          ids={picked}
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
  if (limits.serverLimit !== null) {
    lines.push(
      t(
        `This server's list holds ${num(totals.limitUsed)} of ${num(limits.serverLimit)} accounts.`,
        `У списку цього сервера ${num(totals.limitUsed)} з ${num(limits.serverLimit)} акаунтів.`,
      ),
    );
    if (scope.role === "owner") lines.push(t("Accounts added by the bot's owners don't count.", "Акаунти, додані власниками бота, не рахуються."));
  }
  if (lines.length === 0) return null;
  const full =
    (scope.role === "member" && limits.maxOwned > 0 && totals.myOwned >= limits.maxOwned) ||
    (limits.serverLimit !== null && totals.limitUsed >= limits.serverLimit);
  return <p className={full ? "limits full" : "limits"}>{lines.join(" ")}</p>;
}

/** For an owner: give the ticked accounts to a server, or to none. */
function MoveAccounts({ open, ids, onClose, onMoved }: { open: boolean; ids: ReadonlySet<string>; onClose: () => void; onMoved: () => void }) {
  const me = useMe();
  const toast = useToast();
  const [target, setTarget] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();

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
              `У списку цього сервера є місце ще на ${accounts(room)}, доданих учасниками. Нічого не перенесено: виберіть менше або збільште ліміт сервера.`,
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
          {me.servers.map((server) => (
            <option key={server.id} value={server.id}>
              {serverLabel(server)}
            </option>
          ))}
          <option value="none">{t("No server (only owners and whoever added them see these)", "Без сервера (їх бачать лише власники і той, хто додав)")}</option>
        </SelectField>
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

  const flip = (enabled: boolean) => {
    setSaving(true);
    send<PlayerRow>("PATCH", address, { enabled })
      .then((changed) => {
        toast.good(
          enabled
            ? t(`Codes are on for ${playerName(changed)}. The bot is redeeming the active ones now.`, `Коди увімкнено для ${playerName(changed)}. Бот уже активує чинні.`)
            : t(`Codes are off for ${playerName(changed)}.`, `Коди вимкнено для ${playerName(changed)}.`),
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
            {mode !== "server" && (
              <>
                <dt>{t("Server", "Сервер")}</dt>
                <dd>
                  {!player.serverId ? (
                    <span title={t("Added before accounts belonged to servers", "Додано до того, як акаунти стали належати серверам")}>{t("no server", "без сервера")}</span>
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
            <dt>{t("Redemptions", "Активації")}</dt>
            <dd>
              {t(`${num(data.ok)} successful, ${num(data.failed)} failed.`, `${num(data.ok)} успішних, ${num(data.failed)} невдалих.`)}{" "}
              {logBase !== null && <Link to={`${logBase}/redemptions?player=${encodeURIComponent(player.playerId)}`}>{t("Full log", "Увесь журнал")}</Link>}
            </dd>
          </dl>

          {player.canManage ? (
            <div className="manage">
              <Switch
                label={t("Redeem gift codes for this account", "Активувати подарункові коди для цього акаунта")}
                hint={
                  player.enabled
                    ? t("On: the bot redeems every new code for it.", "Увімкнено: бот активує для нього кожен новий код.")
                    : t("Off: the bot skips it until you switch it back on.", "Вимкнено: бот пропускає його, доки ви не ввімкнете знову.")
                }
                checked={player.enabled}
                busy={saving}
                onChange={flip}
              />
              <Button variant="destructive" small onClick={() => setRemoving(true)}>
                {t("Remove from the list", "Вилучити зі списку")}
              </Button>
            </div>
          ) : (
            <p className="manage-note">
              {player.enabled
                ? t("The bot redeems codes for this account. Whoever added it, or a manager of the server, can switch that off.", "Бот активує коди для цього акаунта. Вимкнути це може той, хто його додав, або менеджер сервера.")
                : t("Codes are switched off for this account. Whoever added it, or a manager of the server, can switch them on.", "Коди для цього акаунта вимкнено. Увімкнути їх може той, хто його додав, або менеджер сервера.")}
            </p>
          )}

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

          <ConfirmDialog
            open={removing}
            destructive
            title={t(`Remove ${playerName(player)} from the list?`, `Вилучити ${playerName(player)} зі списку?`)}
            confirmLabel={t("Remove", "Вилучити")}
            onConfirm={() =>
              send("DELETE", address).then(() => {
                toast.good(t(`${playerName(player)} is removed from the list.`, `${playerName(player)} вилучено зі списку.`));
                onChanged();
                onClose();
              })
            }
            onClose={() => setRemoving(false)}
          >
            {t(
              "The bot will stop redeeming codes for this account. It can be added again later by its player ID.",
              "Бот перестане активувати коди для цього акаунта. Пізніше його можна додати знову за ID гравця.",
            )}
          </ConfirmDialog>
        </>
      )}
    </Drawer>
  );
}
