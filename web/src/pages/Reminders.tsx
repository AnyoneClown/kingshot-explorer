import { type ReactNode, useMemo, useState } from "react";
import { Link } from "react-router";

import type { ReminderRow } from "../types";
import { send, useApi } from "../api";
import { Empty, Failure, Loading, Mention, PlayerName, When } from "../components/bits";
import { ReminderState, ReminderWords, ServerLink, reminderSchedule, reminderWords } from "../components/domain";
import { type Column, type Entry, Table } from "../components/Table";
import { Button, ConfirmDialog } from "../components/ui";
import { EventArtStack } from "../eventArt";
import { channelLabel, plural } from "../format";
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
    render: (reminder) => <ReminderWords reminder={reminder} />,
  },
  { key: "state", header: t("State", "Стан"), render: (reminder) => <ReminderState reminder={reminder} /> },
  { key: "schedule", header: t("When", "Коли"), sort: (reminder) => reminder.reminderTime, render: (reminder) => reminderSchedule(reminder) },
  {
    key: "roles",
    header: t("Mentions", "Згадки"),
    gives: 2,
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
    gives: 1,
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
    gives: 3,
    render: (reminder) =>
      reminder.createdBy ? (
        <Own>
          <Link to={`/users/${reminder.createdBy}`}>
            <PlayerName name={reminder.createdByName} none={reminder.createdBy} />
          </Link>
        </Own>
      ) : (
        <span className="dim">{t("unknown", "невідомо")}</span>
      ),
  },
  { key: "sent", header: t("Last sent", "Надіслано"), kind: "dim", gives: 4, sort: (reminder) => reminder.lastSentAt, render: (reminder) => <When iso={reminder.lastSentAt} /> },
];

export function RemindersPage() {
  const { data, error, reload } = useApi<ReminderRow[]>("/reminders");
  const count = data && plural(data.length, ["reminder", "reminders"], ["нагадування", "нагадування", "нагадувань"]);
  // A reminder is changed on its server's Reminders page; a server the bot has left has none.
  const servers = new Set(useMe().servers.map((server) => server.id));
  // The reminder asked about: cancelling can't be undone from the site, so it asks first.
  const [cancelling, setCancelling] = useState<ReminderRow | null>(null);
  const { columns, entry } = useMemo(() => {
    const cancel = (reminder: ReminderRow) =>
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
      ) : null;
    const action: Column<ReminderRow> = { key: "action", header: t("Action", "Дія"), kind: "action", render: cancel };
    return {
      columns: [...COLUMNS, action],
      entry: (reminder: ReminderRow): Entry => ({
        picture: reminder.events.length > 0 && <EventArtStack events={reminder.events} most={1} small={false} />,
        title: <span className="clamp">{reminderWords(reminder)}</span>,
        sub: reminderSchedule(reminder),
        end: <ReminderState reminder={reminder} />,
        foot: (
          <>
            {reminder.lastError && (
              <p className="bad-text">
                {t("Error:", "Помилка:")} {reminder.lastError}
              </p>
            )}
            <div className="entry-split">
              <span className="dim">
                {reminder.channelName ? channelLabel(reminder.channelName) : `${t("channel", "канал")} ${reminder.channelId}`}
                {reminder.guildId && (
                  <>
                    , <ServerLink id={reminder.guildId} />
                  </>
                )}
              </span>
              {cancel(reminder)}
            </div>
          </>
        ),
      }),
    };
  }, []);

  return (
    <main className="page">
      <div className="page-head">
        <div>
          <h1>{t("Reminders", "Нагадування")}</h1>
          {/* A server's own Reminders page is on that server's clock. */}
          <p>{t("Times are on your clock.", "Час за вашим годинником.")}</p>
        </div>
        {count && <span className="count">{count}</span>}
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
          entry={entry}
          count={count}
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
