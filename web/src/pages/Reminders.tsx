import { useMemo } from "react";
import { Link } from "react-router";

import type { ReminderRow } from "../types";
import { send, useApi } from "../api";
import { ConfirmButton, Empty, Failure, Loading, Tag, When } from "../components/bits";
import { ReminderState, ServerLink, reminderSchedule } from "../components/domain";
import { type Column, Table } from "../components/Table";
import { plural } from "../format";

const COLUMNS: Column<ReminderRow>[] = [
  { key: "state", header: "Стан", render: (reminder) => <ReminderState reminder={reminder} /> },
  {
    key: "message",
    header: "Текст",
    kind: "wrap",
    render: (reminder) => (
      <>
        <span className="primary">{reminder.message}</span>
        {reminder.lastError && <span className="sub">Помилка: {reminder.lastError}</span>}
      </>
    ),
  },
  { key: "schedule", header: "Наступний раз", sort: (reminder) => reminder.reminderTime, render: (reminder) => reminderSchedule(reminder) },
  {
    key: "roles",
    header: "Кого кличе",
    render: (reminder) =>
      reminder.roles.length ? (
        <span className="tags">
          {reminder.roles.map((role) => (
            <Tag key={role}>@{role}</Tag>
          ))}
        </span>
      ) : (
        <span className="dim">нікого</span>
      ),
  },
  {
    key: "server",
    header: "Сервер",
    kind: "dim",
    render: (reminder) => (reminder.guildId ? <ServerLink id={reminder.guildId} /> : "немає"),
  },
  {
    key: "by",
    header: "Хто створив",
    render: (reminder) =>
      reminder.createdBy ? <Link to={`/users/${reminder.createdBy}`}>{reminder.createdByName ?? reminder.createdBy}</Link> : <span className="dim">невідомо</span>,
  },
  { key: "sent", header: "Надіслано", kind: "dim", sort: (reminder) => reminder.lastSentAt, render: (reminder) => <When iso={reminder.lastSentAt} /> },
];

export function RemindersPage() {
  const { data, error, reload } = useApi<ReminderRow[]>("/reminders");
  const columns = useMemo<Column<ReminderRow>[]>(
    () => [
      ...COLUMNS,
      {
        key: "action",
        header: "Дія",
        render: (reminder) =>
          reminder.isActive ? (
            <ConfirmButton
              label="Скасувати"
              question="Бот більше не надсилатиме це нагадування. Повернути його з сайту не можна."
              confirmLabel="Так, скасувати"
              onConfirm={() => send<ReminderRow>("POST", `/reminders/${reminder.id}/cancel`).then(reload)}
            />
          ) : null,
      },
    ],
    [reload],
  );

  return (
    <main className="page">
      <div className="page-head">
        <div>
          <h1>Нагадування</h1>
          <p>Розклад повідомлень, які бот надсилає в канали серверів. Час показано у вашому часовому поясі.</p>
        </div>
        {data && <span className="count">{plural(data.length, "нагадування", "нагадування", "нагадувань")}</span>}
      </div>
      {error && !data ? (
        <Failure message={error} retry={reload} />
      ) : !data ? (
        <Loading />
      ) : data.length === 0 ? (
        <Empty title="Нагадувань немає">Менеджери серверів створюють їх командою /reminders у Discord.</Empty>
      ) : (
        <Table label="Нагадування" columns={columns} rows={data} rowKey={(reminder) => reminder.id} />
      )}
    </main>
  );
}
