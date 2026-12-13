import { type ReactNode, useMemo, useState } from "react";
import { Link } from "react-router";

import type { ReminderRow } from "../types";
import { send, useApi } from "../api";
import { Empty, Failure, Loading, Mention, Tag, When } from "../components/bits";
import { ReminderState, ServerLink, reminderSchedule } from "../components/domain";
import { type Column, Table } from "../components/Table";
import { Button, ConfirmDialog } from "../components/ui";
import { channelLabel, messageText, plural } from "../format";
import { t } from "../i18n";
import { useMe } from "../me";

/** A link inside a row that opens: pressing it goes where it says, not to the row's reminder. */
function Own({ children }: { children: ReactNode }) {
  return <span onClick={(event) => event.stopPropagation()}>{children}</span>;
}

// The text comes first: the first column is the row's link, and it names the reminder.
const COLUMNS: Column<ReminderRow>[] = [
  {
    key: "message",
    header: t("Text", "Текст"),
    kind: "wrap",
    render: (reminder) => (
      <>
        <span className="primary">{messageText(reminder.message)}</span>
        {reminder.fromCalendar && (
          <span className="sub">
            <Tag tone="quiet">{t("event ping", "сповіщення про подію")}</Tag>
          </span>
        )}
        {reminder.lastError && <span className="sub">{t("Error:", "Помилка:")} {reminder.lastError}</span>}
      </>
    ),
  },
  { key: "state", header: t("State", "Стан"), render: (reminder) => <ReminderState reminder={reminder} /> },
  { key: "schedule", header: t("Next time", "Наступний раз"), sort: (reminder) => reminder.reminderTime, render: (reminder) => reminderSchedule(reminder) },
  {
    key: "roles",
    header: t("Mentions", "Згадки"),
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
        <span className="sub">
          {reminder.guildId ? (
            <Own>
              <ServerLink id={reminder.guildId} />
            </Own>
          ) : (
            t("no server", "без сервера")
          )}
        </span>
      </>
    ),
  },
  {
    key: "by",
    header: t("Created by", "Хто створив"),
    render: (reminder) =>
      reminder.createdBy ? (
        <Own>
          <Link to={`/users/${reminder.createdBy}`}>{reminder.createdByName ?? reminder.createdBy}</Link>
        </Own>
      ) : (
        <span className="dim">{t("unknown", "невідомо")}</span>
      ),
  },
  { key: "sent", header: t("Last sent", "Надіслано"), kind: "dim", sort: (reminder) => reminder.lastSentAt, render: (reminder) => <When iso={reminder.lastSentAt} /> },
];

export function RemindersPage() {
  const { data, error, reload } = useApi<ReminderRow[]>("/reminders");
  // A reminder is changed on its server's Reminders page; a server the bot has left has none.
  const servers = new Set(useMe().servers.map((server) => server.id));
  // The reminder asked about: cancelling can't be undone from the site, so it asks first.
  const [cancelling, setCancelling] = useState<ReminderRow | null>(null);
  const columns = useMemo<Column<ReminderRow>[]>(
    () => [
      ...COLUMNS,
      {
        key: "action",
        header: t("Action", "Дія"),
        kind: "action",
        render: (reminder) =>
          reminder.isActive ? (
            <Button
              small
              variant="destructive"
              onClick={(event) => {
                // A row that opens would open under the dialog too.
                event.stopPropagation();
                setCancelling(reminder);
              }}
            >
              {t("Cancel", "Скасувати")}
            </Button>
          ) : null,
      },
    ],
    [],
  );

  return (
    <main className="page">
      <div className="page-head">
        <div>
          <h1>{t("Reminders", "Нагадування")}</h1>
          <p>
            {t(
              "The schedule of messages the bot posts in server channels. Times are shown in your time zone; a server's own Reminders page, where a reminder opens to be changed, shows them on that server's clock.",
              "Розклад повідомлень, які бот надсилає в канали серверів. Час показано у вашому часовому поясі; сторінка нагадувань самого сервера, де нагадування відкривається для змін, показує його за годинником сервера.",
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
        <Empty title={t("No reminders", "Нагадувань немає")}>
          {t("Managers create them on a server's Reminders page or with /reminders in Discord.", "Менеджери створюють їх на сторінці нагадувань сервера або командою /reminders у Discord.")}
        </Empty>
      ) : (
        <Table
          label={t("Reminders", "Нагадування")}
          columns={columns}
          rows={data}
          rowKey={(reminder) => reminder.id}
          rowHref={(reminder) => (reminder.guildId && servers.has(reminder.guildId) ? `/s/${reminder.guildId}/reminders/${reminder.id}` : undefined)}
        />
      )}
      <ConfirmDialog
        open={cancelling !== null}
        destructive
        title={t("Cancel this reminder?", "Скасувати це нагадування?")}
        confirmLabel={t("Yes, cancel it", "Так, скасувати")}
        cancelLabel={t("No, keep it", "Ні, залишити")}
        onConfirm={() => (cancelling ? send<ReminderRow>("POST", `/reminders/${cancelling.id}/cancel`).then(reload) : undefined)}
        onClose={() => setCancelling(null)}
      >
        {t(
          "The bot will stop sending this reminder. It can't be restored from the site.",
          "Бот більше не надсилатиме це нагадування. Повернути його з сайту не можна.",
        )}
      </ConfirmDialog>
    </main>
  );
}
