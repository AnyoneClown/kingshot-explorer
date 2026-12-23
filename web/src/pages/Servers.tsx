import { Link, useNavigate, useParams } from "react-router";

import type { ChannelRow, GuildDetail, GuildRow, LanguageChoice } from "../types";
import { useApi } from "../api";
import { Avatar, CopyId, Empty, Failure, Loading, Named, Tag, When } from "../components/bits";
import { CommandBars } from "../components/charts";
import { ReminderState, reminderSchedule, reminderWords } from "../components/domain";
import { Drawer } from "../components/Drawer";
import { type Column, type Entry, Table } from "../components/Table";
import { channelLabel, date, num, plural, serverName, serverTitle, shortDay, shownName } from "../format";
import { t } from "../i18n";
import { useMe } from "../me";

/**
 * A server's translation languages. The list has only their codes (upper case, so "UK" reads
 * as a code); the drawer has their names from the bot (`named`), as the settings show them.
 */
function Languages({ value, named }: { value: string | null; named?: LanguageChoice[] }) {
  if (value === null) return <span className="dim">{t("not chosen", "не обрано")}</span>;
  if (value === "") return <Tag tone="quiet">{t("off", "вимкнено")}</Tag>;
  return (
    <span className="tags">
      {value.split(",").map((code) => {
        const language = named?.find((entry) => entry.code === code);
        return (
          <span key={code} title={language ? `${language.name} (${code})` : undefined}>
            {language ? `${language.flag} ${language.native}` : code.toUpperCase()}
          </span>
        );
      })}
    </span>
  );
}

/** What else tells the server apart: its kingdom when it has a name, whether settings were saved, whether the bot is still there. */
function serverNote(guild: GuildRow): string {
  const parts = [shownName(guild.name) ? serverName(guild.kingdomId) : guild.id];
  if (!guild.configured) parts.push(t("no settings", "без налаштувань"));
  if (guild.botPresent === false) parts.push(t("bot removed", "бота видалено"));
  return parts.join(", ");
}

const COLUMNS: Column<GuildRow>[] = [
  {
    key: "name",
    header: t("Server", "Сервер"),
    sort: (guild) => serverTitle(guild).toLowerCase(),
    render: (guild) => (
      <Named picture={<Avatar src={guild.icon} name={serverTitle(guild)} square />}>
        <span className="primary">
          <bdi>{serverTitle(guild)}</bdi>
        </span>
        <span className="sub">{serverNote(guild)}</span>
      </Named>
    ),
  },
  {
    key: "members",
    header: t("Members", "Учасників"),
    kind: "num",
    gives: 1,
    sort: (guild) => guild.memberCount,
    render: (guild) => (guild.memberCount === null ? <span className="dim">?</span> : num(guild.memberCount)),
  },
  { key: "languages", header: t("Chat translation", "Переклад чату"), gives: 4, render: (guild) => <Languages value={guild.translationLanguages} /> },
  {
    key: "features",
    header: t("Enabled", "Увімкнено"),
    gives: 3,
    render: (guild) => {
      const on = [
        guild.giftCodeChannelId && t("codes", "коди"),
        guild.calendarChannelId && t("calendar", "календар"),
        guild.useRandomReplies && t("AI replies", "відповіді ШІ"),
        guild.updateNewsEnabled && t("news", "новини"),
      ].filter((entry): entry is string => Boolean(entry));
      return on.length ? on.join(", ") : <span className="dim">{t("nothing", "нічого")}</span>;
    },
  },
  { key: "tz", header: t("Time zone", "Часовий пояс"), kind: "dim", gives: 5, render: (guild) => guild.timeZone ?? "UTC" },
  { key: "roster", header: t("Players", "Гравців"), kind: "num", sort: (guild) => guild.rosterPlayers, render: (guild) => num(guild.rosterPlayers) },
  { key: "reminders", header: t("Reminders", "Нагадувань"), kind: "num", gives: 6, sort: (guild) => guild.reminders, render: (guild) => num(guild.reminders) },
  { key: "uses", header: t("Commands in 30 days", "Команд за 30 днів"), kind: "num", sort: (guild) => guild.uses30d, render: (guild) => num(guild.uses30d) },
  {
    key: "last",
    header: t("Last command", "Остання команда"),
    kind: "dim",
    gives: 2,
    sort: (guild) => guild.lastUsedOn,
    render: (guild) => (guild.lastUsedOn ? shortDay(guild.lastUsedOn) : t("none", "немає")),
  },
];

const entry = (guild: GuildRow): Entry => ({
  picture: <Avatar src={guild.icon} name={serverTitle(guild)} square size={40} />,
  title: <bdi>{serverTitle(guild)}</bdi>,
  sub: serverNote(guild),
  end: (
    <>
      <span>{plural(guild.rosterPlayers, ["player", "players"], ["гравець", "гравці", "гравців"])}</span>
      <span className="sub">{plural(guild.uses30d, ["command", "commands"], ["команда", "команди", "команд"])}</span>
    </>
  ),
});

export function ServersPage() {
  const { id } = useParams();
  const navigate = useNavigate();
  const { data, error, reload } = useApi<GuildRow[]>("/servers");
  const count = data && plural(data.length, ["server", "servers"], ["сервер", "сервери", "серверів"]);

  return (
    <div className={id ? "layout with-drawer" : "layout"}>
      <main className="page">
        <div className="page-head">
          <div>
            <h1>{t("Servers", "Сервери")}</h1>
          </div>
          {count && <span className="count">{count}</span>}
        </div>
        {error && !data ? (
          <Failure message={error} retry={reload} />
        ) : !data ? (
          <Loading />
        ) : data.length === 0 ? (
          <Empty title={t("The bot hasn't been added to any server yet", "Бот ще не доданий на жоден сервер")} />
        ) : (
          <Table
            label={t("Servers", "Сервери")}
            columns={COLUMNS}
            rows={data}
            rowKey={(guild) => guild.id}
            entry={entry}
            count={count}
            selectedKey={id}
            initialSort={{ key: "uses", descending: true }}
            rowHref={(guild) => `/servers/${guild.id}`}
          />
        )}
      </main>
      {id && <ServerDrawer id={id} onClose={() => navigate("/servers")} />}
    </div>
  );
}

function Channel({ id, channels }: { id: string | null; channels: Map<string, ChannelRow> }) {
  if (!id) return <span className="dim">{t("not set", "не задано")}</span>;
  const channel = channels.get(id);
  return channel ? <span title={`ID ${id}`}>{channelLabel(channel.name, channel.kind)}</span> : <CopyId value={id} />;
}

/** The server's channels as Discord lists them: loose ones first, then each category. */
function ChannelList({ channels }: { channels: ChannelRow[] }) {
  const categories = channels.filter((channel) => channel.kind === "category");
  const groups = [
    { id: "", name: null as string | null, members: channels.filter((channel) => channel.kind !== "category" && !channel.categoryId) },
    ...categories.map((category) => ({
      id: category.id,
      name: category.name,
      members: channels.filter((channel) => channel.categoryId === category.id),
    })),
  ].filter((group) => group.members.length > 0);
  return (
    <div className="channels">
      {groups.map((group) => (
        <div key={group.id}>
          {group.name && <div className="channel-group">{group.name}</div>}
          <span className="tags">
            {group.members.map((channel) => (
              <span
                key={channel.id}
                className={["voice", "stage_voice"].includes(channel.kind) ? "dim" : undefined}
                title={`${channel.kind}, ID ${channel.id}`}
              >
                {channelLabel(channel.name, channel.kind)}
              </span>
            ))}
          </span>
        </div>
      ))}
    </div>
  );
}

function ServerDrawer({ id, onClose }: { id: string; onClose: () => void }) {
  const { data, error, missing, reload } = useApi<GuildDetail>(`/servers/${id}`);
  const guild = data?.guild.id === id ? data.guild : undefined;
  const channels = new Map((data?.channels ?? []).map((channel) => [channel.id, channel]));
  // The server's own pages are where its settings and reminders are changed: an owner can
  // open every server the bot is still in.
  const reachable = useMe().servers.some((server) => server.id === id);
  const managerRole = guild?.managerRoleId ? data?.roles.find((role) => role.id === guild.managerRoleId) : undefined;

  return (
    <Drawer
      title={guild ? <bdi>{serverTitle(guild)}</bdi> : t("Server", "Сервер")}
      picture={guild && <Avatar src={guild.icon} name={serverTitle(guild)} size={44} square />}
      subtitle={guild && shownName(guild.name) ? serverName(guild.kingdomId) : undefined}
      onClose={onClose}
    >
      {missing ? (
        <Empty title={t("This server is not on the list", "Цього сервера немає у списку")} />
      ) : error && !guild ? (
        <Failure message={error} retry={reload} />
      ) : !guild || !data ? (
        <Loading />
      ) : (
        <>
          {reachable && (
            <div className="manage-actions">
              <Link className="button small" to={`/s/${id}/settings`}>
                {t("Settings", "Налаштування")}
              </Link>
              <Link className="button small" to={`/s/${id}/reminders`}>
                {t("Reminders", "Нагадування")}
              </Link>
              <Link className="button small" to={`/s/${id}/players`}>
                {t("Players", "Гравці")}
              </Link>
            </div>
          )}
          <dl className="props">
            <dt>Discord ID</dt>
            <dd>
              <CopyId value={guild.id} />
            </dd>
            <dt>{t("Settings", "Налаштування")}</dt>
            <dd>
              {guild.createdAt ? (
                <>
                  {t("since", "з")} {date(guild.createdAt)}, {t("changed", "змінено")} <When iso={guild.updatedAt} />
                </>
              ) : (
                t("never saved; the server is known only from commands", "ще не зберігалися, сервер відомий лише з команд")
              )}
            </dd>
            <dt>{t("Chat translation", "Переклад чату")}</dt>
            <dd>
              <Languages value={guild.translationLanguages} named={data.languages} />
            </dd>
            <dt>{t("Time zone", "Часовий пояс")}</dt>
            <dd>{guild.timeZone ?? "UTC"}</dd>
            <dt>{t("AI replies", "Відповіді ШІ")}</dt>
            <dd>{guild.useRandomReplies ? t("on", "увімкнено") : t("off", "вимкнено")}</dd>
            <dt>{t("Manager role", "Роль менеджера")}</dt>
            <dd>
              {!guild.managerRoleId ? (
                <span className="dim">{t("not set", "не задано")}</span>
              ) : managerRole ? (
                <>
                  @{managerRole.name}
                  <span className="sub">
                    ID <CopyId value={guild.managerRoleId} />
                  </span>
                </>
              ) : (
                <>
                  <CopyId value={guild.managerRoleId} />
                  {data.roles.length > 0 && <span className="sub">{t("not in the server any more", "її вже немає на сервері")}</span>}
                </>
              )}
            </dd>
            <dt>{t("Codes channel", "Канал кодів")}</dt>
            <dd>
              <Channel id={guild.giftCodeChannelId} channels={channels} />
            </dd>
            <dt>{t("Calendar channel", "Канал календаря")}</dt>
            <dd>
              <Channel id={guild.calendarChannelId} channels={channels} />
              {guild.calendarLastPostedOn && <span className="sub">{t("last post", "останній пост")} {shortDay(guild.calendarLastPostedOn)}</span>}
            </dd>
            <dt>{t("Bot news", "Новини бота")}</dt>
            <dd>
              {guild.updateNewsEnabled ? t("on", "увімкнено") : t("off", "вимкнено")}
              {guild.updateNewsChannelId && (
                <span className="sub">
                  {t("channel", "канал")} <Channel id={guild.updateNewsChannelId} channels={channels} />
                </span>
              )}
              {guild.updateNewsLastId && <span className="sub">{t("latest:", "остання:")} {guild.updateNewsLastId}</span>}
            </dd>
            <dt>{t("Players of the kingdom", "Гравців королівства")}</dt>
            <dd>{num(guild.rosterPlayers)}</dd>
            <dt>{t("Translations in the log", "Перекладів у журналі")}</dt>
            <dd>{num(data.translations)}</dd>
          </dl>

          <h3>
            {t("Channels:", "Канали:")} {num(data.channels.filter((channel) => channel.kind !== "category").length)}
          </h3>
          {data.channels.length === 0 ? (
            <p className="count">
              {guild.botPresent === false
                ? t("The bot is no longer on this server.", "Бота більше немає на цьому сервері.")
                : t("The bot hasn't saved this server's channels yet.", "Бот ще не зберіг канали цього сервера.")}
            </p>
          ) : (
            <ChannelList channels={data.channels} />
          )}

          <h3>
            {t("Commands of all time:", "Команди за весь час:")} {num(guild.usesTotal)}
          </h3>
          {data.commands.length === 0 ? (
            <p className="count">{t("No commands were used on this server.", "На цьому сервері командами не користувалися.")}</p>
          ) : (
            <CommandBars commands={data.commands} />
          )}

          <h3>
            {t("Reminders:", "Нагадування:")} {num(data.reminders.length)}
          </h3>
          {data.reminders.length === 0 ? (
            <p className="count">{t("No reminders.", "Нагадувань немає.")}</p>
          ) : (
            <ul className="mini">
              {data.reminders.map((reminder) => (
                <li key={reminder.id}>
                  <div className="line">
                    <span>{reminderSchedule(reminder)}</span>
                    <ReminderState reminder={reminder} />
                  </div>
                  <div className="detail">{reminderWords(reminder)}</div>
                </li>
              ))}
            </ul>
          )}
        </>
      )}
    </Drawer>
  );
}
