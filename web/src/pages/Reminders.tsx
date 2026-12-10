import { useMemo } from "react";
import { Link } from "react-router";

import type { ReminderRow } from "../types";
import { send, useApi } from "../api";
import { ConfirmButton, Empty, Failure, Loading, Mention, When } from "../components/bits";
import { ReminderState, ServerLink, reminderSchedule } from "../components/domain";
import { type Column, Table } from "../components/Table";
import { channelLabel, messageText, plural } from "../format";
import { t } from "../i18n";

const COLUMNS: Column<ReminderRow>[] = [
  { key: "state", header: t("State", "Стан"), render: (reminder) => <ReminderState reminder={reminder} /> },
  {
    key: "message",
    header: t("Text", "Текст"),
    kind: "wrap",
    render: (reminder) => (
      <>
        <span className="primary">{messageText(reminder.message)}</span>
        {reminder.lastError && <span className="sub">{t("Error:", "Помилка:")} {reminder.lastError}</span>}
      </>
    ),
  },
  { key: "schedule", header: t("Next time", "Наступний раз"), sort: (reminder) => reminder.reminderTime, render: (reminder) => reminderSchedule(reminder) },
  {
    key: "roles",
    header: t("Mentions", "Кого кличе"),
    render: (reminder) =>
      reminder.roles.length ? (
        <span className="tags">
          {reminder.roles.map((role) => (
            <Mention key={role} name={role} />
          ))}
        </span>
      ) : (
        <span className="dim">{t("nobody", "нікого")}</span>
      ),
  },
  {
    key: "server",
    header: t("Where", "Де"),
    kind: "dim",
    render: (reminder) => (
      <>
        <span title={`ID ${reminder.channelId}`}>{reminder.channelName ? channelLabel(reminder.channelName) : t("channel", "канал") + ` ${reminder.channelId}`}</span>
        <span className="sub">{reminder.guildId ? <ServerLink id={reminder.guildId} /> : t("no server", "без сервера")}</span>
      </>
    ),
  },
  {
    key: "by",
    header: t("Created by", "Хто створив"),
    render: (reminder) =>
      reminder.createdBy ? <Link to={`/users/${reminder.createdBy}`}>{reminder.createdByName ?? reminder.createdBy}</Link> : <span className="dim">{t("unknown", "невідомо")}</span>,
  },
  { key: "sent", header: t("Last sent", "Надіслано"), kind: "dim", sort: (reminder) => reminder.lastSentAt, render: (reminder) => <When iso={reminder.lastSentAt} /> },
];

export function RemindersPage() {
  const { data, error, reload } = useApi<ReminderRow[]>("/reminders");
  const columns = useMemo<Column<ReminderRow>[]>(
    () => [
      ...COLUMNS,
      {
        key: "action",
        header: t("Action", "Дія"),
        kind: "action",
        render: (reminder) =>
          reminder.isActive ? (
            <ConfirmButton
              label={t("Cancel", "Скасувати")}
              question={t(
                "The bot will stop sending this reminder. It can't be restored from the site.",
                "Бот більше не надсилатиме це нагадування. Повернути його з сайту не можна.",
              )}
              confirmLabel={t("Yes, cancel it", "Так, скасувати")}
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
          <h1>{t("Reminders", "Нагадування")}</h1>
          <p>
            {t(
              "The schedule of messages the bot posts in server channels. Times are shown in your time zone.",
              "Розклад повідомлень, які бот надсилає в канали серверів. Час показано у вашому часовому поясі.",
            )}
          </p>
        </div>
        {data && <span className="count">{plural(data.length, ["reminder", "reminders"], ["нагадування", "нагадування", "нагадувань"])}</span>}
      </div>
      {error && !data ? (
        <Failure message={error} retry={reload} />
      ) : !data ? (
        <Loading />
      ) : data.length === 0 ? (
        <Empty title={t("No reminders", "Нагадувань немає")}>{t("Server managers create them with /reminders in Discord.", "Менеджери серверів створюють їх командою /reminders у Discord.")}</Empty>
      ) : (
        <Table label={t("Reminders", "Нагадування")} columns={columns} rows={data} rowKey={(reminder) => reminder.id} />
      )}
    </main>
  );
}
