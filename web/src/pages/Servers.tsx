import { useNavigate, useParams } from "react-router";

import type { GuildDetail, GuildRow } from "../types";
import { useApi } from "../api";
import { CopyId, Empty, Failure, Loading, Tag, When } from "../components/bits";
import { CommandBars } from "../components/charts";
import { ReminderState, reminderSchedule } from "../components/domain";
import { Drawer } from "../components/Drawer";
import { type Column, Table } from "../components/Table";
import { date, num, plural, serverName, shortDay } from "../format";
import { t } from "../i18n";

function Languages({ value }: { value: string | null }) {
  if (value === null) return <span className="dim">{t("not chosen", "не обрано")}</span>;
  if (value === "") return <Tag tone="quiet">{t("off", "вимкнено")}</Tag>;
  return (
    <span className="tags">
      {value.split(",").map((code) => (
        <Tag key={code}>{code}</Tag>
      ))}
    </span>
  );
}

const COLUMNS: Column<GuildRow>[] = [
  {
    key: "name",
    header: t("Server", "Сервер"),
    sort: (guild) => guild.kingdomId,
    render: (guild) => (
      <>
        <span className="primary">{serverName(guild.kingdomId)}</span>
        <span className="sub">{guild.configured ? guild.id : t(`${guild.id}, no settings`, `${guild.id}, без налаштувань`)}</span>
      </>
    ),
  },
  { key: "languages", header: t("Chat translation", "Переклад чату"), render: (guild) => <Languages value={guild.translationLanguages} /> },
  {
    key: "features",
    header: t("Enabled", "Увімкнено"),
    render: (guild) => {
      const on = [
        guild.giftCodeChannelId && t("codes", "коди"),
        guild.calendarChannelId && t("calendar", "календар"),
        guild.useRandomReplies && t("AI replies", "AI-відповіді"),
        guild.updateNewsEnabled && t("news", "новини"),
      ].filter((entry): entry is string => Boolean(entry));
      return on.length ? on.join(", ") : <span className="dim">{t("nothing", "нічого")}</span>;
    },
  },
  { key: "tz", header: t("Time zone", "Часовий пояс"), kind: "dim", render: (guild) => guild.timeZone ?? "UTC" },
  { key: "roster", header: t("Players", "Гравців"), kind: "num", sort: (guild) => guild.rosterPlayers, render: (guild) => num(guild.rosterPlayers) },
  { key: "reminders", header: t("Reminders", "Нагадувань"), kind: "num", sort: (guild) => guild.reminders, render: (guild) => num(guild.reminders) },
  { key: "uses", header: t("Commands in 30 days", "Команд за 30 днів"), kind: "num", sort: (guild) => guild.uses30d, render: (guild) => num(guild.uses30d) },
  {
    key: "last",
    header: t("Last command", "Остання команда"),
    kind: "dim",
    sort: (guild) => guild.lastUsedOn,
    render: (guild) => (guild.lastUsedOn ? shortDay(guild.lastUsedOn) : t("none", "немає")),
  },
];

export function ServersPage() {
  const { id } = useParams();
  const navigate = useNavigate();
  const { data, error, reload } = useApi<GuildRow[]>("/servers");

  return (
    <div className={id ? "layout with-drawer" : "layout"}>
      <main className="page">
        <div className="page-head">
          <div>
            <h1>{t("Servers", "Сервери")}</h1>
            <p>
              {t(
                "Discord servers where the bot runs. The database keeps no server names, so a server is shown by the kingdom chosen in /settings and by its ID.",
                "Discord-сервери, де працює бот. База не зберігає назв серверів, тому їх видно за королівством, обраним у /settings, та за ID.",
              )}
            </p>
          </div>
          {data && <span className="count">{plural(data.length, ["server", "servers"], ["сервер", "сервери", "серверів"])}</span>}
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
            selectedKey={id}
            initialSort={{ key: "uses", descending: true }}
            onOpen={(guild) => navigate(`/servers/${guild.id}`)}
          />
        )}
      </main>
      {id && <ServerDrawer id={id} onClose={() => navigate("/servers")} />}
    </div>
  );
}

function Channel({ id }: { id: string | null }) {
  return id ? <CopyId value={id} /> : <span className="dim">{t("not set", "не задано")}</span>;
}

function ServerDrawer({ id, onClose }: { id: string; onClose: () => void }) {
  const { data, error, reload } = useApi<GuildDetail>(`/servers/${id}`);
  const guild = data?.guild.id === id ? data.guild : undefined;

  return (
    <Drawer title={guild ? serverName(guild.kingdomId) : t("Server", "Сервер")} subtitle={`ID ${id}`} onClose={onClose}>
      {error && !guild ? (
        <Failure message={error} retry={reload} />
      ) : !guild || !data ? (
        <Loading />
      ) : (
        <>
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
              <Languages value={guild.translationLanguages} />
            </dd>
            <dt>{t("Time zone", "Часовий пояс")}</dt>
            <dd>{guild.timeZone ?? "UTC"}</dd>
            <dt>{t("AI replies", "AI-відповіді")}</dt>
            <dd>{guild.useRandomReplies ? t("on", "увімкнено") : t("off", "вимкнено")}</dd>
            <dt>{t("Manager role", "Роль менеджера")}</dt>
            <dd>
              <Channel id={guild.managerRoleId} />
            </dd>
            <dt>{t("Codes channel", "Канал кодів")}</dt>
            <dd>
              <Channel id={guild.giftCodeChannelId} />
            </dd>
            <dt>{t("Calendar channel", "Канал календаря")}</dt>
            <dd>
              <Channel id={guild.calendarChannelId} />
              {guild.calendarLastPostedOn && <span className="sub">{t("last post", "останній пост")} {shortDay(guild.calendarLastPostedOn)}</span>}
            </dd>
            <dt>{t("Bot news", "Новини бота")}</dt>
            <dd>
              {guild.updateNewsEnabled ? t("on", "увімкнено") : t("off", "вимкнено")}
              {guild.updateNewsChannelId && (
                <span className="sub">
                  {t("channel", "канал")} <CopyId value={guild.updateNewsChannelId} />
                </span>
              )}
              {guild.updateNewsLastId && <span className="sub">{t("latest:", "остання:")} {guild.updateNewsLastId}</span>}
            </dd>
            <dt>{t("Players of the kingdom", "Гравців королівства")}</dt>
            <dd>{num(guild.rosterPlayers)}</dd>
            <dt>{t("Translations in the log", "Перекладів у журналі")}</dt>
            <dd>{num(data.translations)}</dd>
          </dl>

          <h3>{t("Commands, all time,", "Команди за весь час,")} {num(guild.usesTotal)}</h3>
          {data.commands.length === 0 ? (
            <p className="count">{t("No commands were used on this server.", "На цьому сервері командами не користувалися.")}</p>
          ) : (
            <CommandBars commands={data.commands} />
          )}

          <h3>{t("Reminders,", "Нагадування,")} {num(data.reminders.length)}</h3>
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
                  <div className="detail">{reminder.message}</div>
                </li>
              ))}
            </ul>
          )}
        </>
      )}
    </Drawer>
  );
}
