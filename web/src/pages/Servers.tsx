import { useNavigate, useParams } from "react-router";

import type { GuildDetail, GuildRow } from "../types";
import { useApi } from "../api";
import { CopyId, Empty, Failure, Loading, Tag, When } from "../components/bits";
import { CommandBars } from "../components/charts";
import { ReminderState, reminderSchedule } from "../components/domain";
import { Drawer } from "../components/Drawer";
import { type Column, Table } from "../components/Table";
import { date, num, plural, serverName, shortDay } from "../format";

function Languages({ value }: { value: string | null }) {
  if (value === null) return <span className="dim">не обрано</span>;
  if (value === "") return <Tag tone="quiet">вимкнено</Tag>;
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
    header: "Сервер",
    sort: (guild) => guild.kingdomId,
    render: (guild) => (
      <>
        <span className="primary">{serverName(guild.kingdomId)}</span>
        <span className="sub">{guild.configured ? guild.id : `${guild.id}, без налаштувань`}</span>
      </>
    ),
  },
  { key: "languages", header: "Переклад чату", render: (guild) => <Languages value={guild.translationLanguages} /> },
  {
    key: "features",
    header: "Увімкнено",
    render: (guild) => {
      const on = [
        guild.giftCodeChannelId && "коди",
        guild.calendarChannelId && "календар",
        guild.useRandomReplies && "AI-відповіді",
        guild.updateNewsEnabled && "новини",
      ].filter((entry): entry is string => Boolean(entry));
      return on.length ? on.join(", ") : <span className="dim">нічого</span>;
    },
  },
  { key: "tz", header: "Часовий пояс", kind: "dim", render: (guild) => guild.timeZone ?? "UTC" },
  { key: "roster", header: "Гравців", kind: "num", sort: (guild) => guild.rosterPlayers, render: (guild) => num(guild.rosterPlayers) },
  { key: "reminders", header: "Нагадувань", kind: "num", sort: (guild) => guild.reminders, render: (guild) => num(guild.reminders) },
  { key: "uses", header: "Команд за 30 днів", kind: "num", sort: (guild) => guild.uses30d, render: (guild) => num(guild.uses30d) },
  {
    key: "last",
    header: "Остання команда",
    kind: "dim",
    sort: (guild) => guild.lastUsedOn,
    render: (guild) => (guild.lastUsedOn ? shortDay(guild.lastUsedOn) : "немає"),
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
            <h1>Сервери</h1>
            <p>
              Discord-сервери, де працює бот. База не зберігає назв серверів, тому їх видно за королівством,
              обраним у /settings, та за ID.
            </p>
          </div>
          {data && <span className="count">{plural(data.length, "сервер", "сервери", "серверів")}</span>}
        </div>
        {error && !data ? (
          <Failure message={error} retry={reload} />
        ) : !data ? (
          <Loading />
        ) : data.length === 0 ? (
          <Empty title="Бот ще не доданий на жоден сервер" />
        ) : (
          <Table
            label="Сервери"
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
  return id ? <CopyId value={id} /> : <span className="dim">не задано</span>;
}

function ServerDrawer({ id, onClose }: { id: string; onClose: () => void }) {
  const { data, error, reload } = useApi<GuildDetail>(`/servers/${id}`);
  const guild = data?.guild.id === id ? data.guild : undefined;

  return (
    <Drawer title={guild ? serverName(guild.kingdomId) : "Сервер"} subtitle={`ID ${id}`} onClose={onClose}>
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
            <dt>Налаштування</dt>
            <dd>
              {guild.createdAt ? (
                <>
                  з {date(guild.createdAt)}, змінено <When iso={guild.updatedAt} />
                </>
              ) : (
                "ще не зберігалися, сервер відомий лише з команд"
              )}
            </dd>
            <dt>Переклад чату</dt>
            <dd>
              <Languages value={guild.translationLanguages} />
            </dd>
            <dt>Часовий пояс</dt>
            <dd>{guild.timeZone ?? "UTC"}</dd>
            <dt>AI-відповіді</dt>
            <dd>{guild.useRandomReplies ? "увімкнено" : "вимкнено"}</dd>
            <dt>Роль менеджера</dt>
            <dd>
              <Channel id={guild.managerRoleId} />
            </dd>
            <dt>Канал кодів</dt>
            <dd>
              <Channel id={guild.giftCodeChannelId} />
            </dd>
            <dt>Канал календаря</dt>
            <dd>
              <Channel id={guild.calendarChannelId} />
              {guild.calendarLastPostedOn && <span className="sub">останній пост {shortDay(guild.calendarLastPostedOn)}</span>}
            </dd>
            <dt>Новини бота</dt>
            <dd>
              {guild.updateNewsEnabled ? "увімкнено" : "вимкнено"}
              {guild.updateNewsChannelId && (
                <span className="sub">
                  канал <CopyId value={guild.updateNewsChannelId} />
                </span>
              )}
              {guild.updateNewsLastId && <span className="sub">остання: {guild.updateNewsLastId}</span>}
            </dd>
            <dt>Гравців королівства</dt>
            <dd>{num(guild.rosterPlayers)}</dd>
            <dt>Перекладів у журналі</dt>
            <dd>{num(data.translations)}</dd>
          </dl>

          <h3>Команди за весь час, {num(guild.usesTotal)}</h3>
          {data.commands.length === 0 ? (
            <p className="count">На цьому сервері командами не користувалися.</p>
          ) : (
            <CommandBars commands={data.commands} />
          )}

          <h3>Нагадування, {num(data.reminders.length)}</h3>
          {data.reminders.length === 0 ? (
            <p className="count">Нагадувань немає.</p>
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
