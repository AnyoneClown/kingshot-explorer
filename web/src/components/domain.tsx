// Pieces that know the bot's data: code states, redemption results, reminders.
import { Link } from "react-router";

import type { CodeRow, GuildRow, Outcome, RedemptionRow, ReminderRow } from "../types";
import { useApi } from "../api";
import { dateTime, errorLabel, errorNote, gameAnswer, messageText, plural, serverTitle } from "../format";
import { t } from "../i18n";
import { EventArtStack } from "../eventArt";
import { useScope } from "../me";
import { PlayerName, Tag, When } from "./bits";

/** The game refused the code for everyone (expired, unknown or used up), whatever its expiry date says. */
export const isRejected = (code: Pick<CodeRow, "status">): boolean => code.status === "rejected";

/** Whether the code no longer works: past its expiry date, or refused by the game for everyone. */
export function isExpired(code: CodeRow): boolean {
  return isRejected(code) || (code.expiresAt !== null && new Date(code.expiresAt).getTime() < Date.now());
}

/** A code's state. `reason`: the game's answer that refused it (CodeDetail.rejectedReason), shown on hover. */
export function CodeStatus({ code, reason }: { code: CodeRow; reason?: string | null }) {
  if (isRejected(code))
    return (
      <span title={reason ? errorLabel(reason) : undefined}>
        <Tag tone="quiet">{t("No longer valid", "Більше не діє")}</Tag>
      </span>
    );
  if (isExpired(code)) return <Tag tone="quiet">{t("Expired", "Прострочений")}</Tag>;
  if (code.status === "pending") return <Tag tone="warn">{t("Redeeming", "Активується")}</Tag>;
  return <Tag tone="good">{t("Valid", "Чинний")}</Tag>;
}

/** When a code stops working, as a cell: "not stated" when the game gave no date, nothing for one that stopped already. */
export function expiryText(code: CodeRow): string {
  if (isRejected(code)) return "";
  return code.expiresAt ? dateTime(code.expiresAt) : t("not stated", "не вказано");
}

/** One attempt's outcome, or an account's best for a code (LastRedemption). */
export function ResultTag({ row }: { row: { outcome: Outcome; errorCode: string | null } }) {
  if (row.outcome === "ok") return <Tag tone="good">{t("Redeemed", "Активовано")}</Tag>;
  if (row.outcome === "already") {
    // The player had the code before: they have the reward. Never drawn as a failure.
    return (
      <span className="tag already" title={errorNote(row.errorCode)}>
        {t("Already had it", "Вже мав")}
      </span>
    );
  }
  const note = errorNote(row.errorCode);
  return (
    <Tag tone="bad">
      {note ?? t("Failed", "Не вдалося")}
      {!note && row.errorCode ? t(`, code ${row.errorCode}`, `, код ${row.errorCode}`) : ""}
    </Tag>
  );
}

/** When a reminder comes next and, for one that repeats, how often. */
export function reminderSchedule(reminder: ReminderRow): string {
  const when = dateTime(reminder.reminderTime);
  if (!reminder.repeatEveryDays) return when;
  if (reminder.repeatEveryDays === 1) return `${when}, ${t("daily", "щодня")}`;
  if (reminder.repeatEveryDays === 7) return `${when}, ${t("weekly", "щотижня")}`;
  return `${when}, ${t("every", "кожні")} ${plural(reminder.repeatEveryDays, ["day", "days"], ["день", "дні", "днів"])}`;
}

/**
 * What a reminder is waiting for, or how it ended. One that is over keeps its row: it was sent
 * (a one-time one, whose error is then only a warning), it could not be sent and the bot gave
 * up (event_scheduler_service.py), or someone cancelled it.
 */
export function ReminderState({ reminder }: { reminder: ReminderRow }) {
  if (reminder.isActive) {
    return reminder.lastError ? <Tag tone="bad">{t("Error", "Помилка")}</Tag> : <Tag tone="good">{t("Scheduled", "Заплановано")}</Tag>;
  }
  if (reminder.lastSentAt && !reminder.repeatEveryDays) return <Tag tone="quiet">{t("Sent", "Надіслано")}</Tag>;
  if (reminder.lastError) return <Tag tone="bad">{t("Not sent", "Не надіслано")}</Tag>;
  return <Tag tone="quiet">{t("Cancelled", "Скасовано")}</Tag>;
}

/** What names a reminder in a list: the events an event ping announces, else its own text. */
export const reminderWords = (reminder: ReminderRow): string =>
  reminder.events.length > 0 ? reminder.events.map((event) => event.title).join(", ") : messageText(reminder.message);

/** A reminder in a table's first cell: its events' pictures, what names it, and what is wrong with it. */
export function ReminderWords({ reminder }: { reminder: ReminderRow }) {
  return (
    <span className="reminder-row">
      <EventArtStack events={reminder.events} most={3} />
      <span className="reminder-words">
        <span className="primary clamp">{reminderWords(reminder)}</span>
        {reminder.fromCalendar && <span className="sub">{t("event ping", "сповіщення про подію")}</span>}
        {reminder.lastError && (
          <span className="sub bad-text">
            {t("Error:", "Помилка:")} {reminder.lastError}
          </span>
        )}
      </span>
    </span>
  );
}

/** The game's own words under a failure we have none for (format.ts: gameAnswer). They are in English. */
export function GameAnswer({ attempt }: { attempt: Pick<RedemptionRow, "outcome" | "errorCode" | "message"> }) {
  const words = gameAnswer(attempt);
  return words ? (
    <span className="sub" lang="en">
      {words}
    </span>
  ) : null;
}

/** A short history of redemptions, newest first, for a drawer. */
export function RedemptionHistory({ rows, by }: { rows: RedemptionRow[]; by: "code" | "player" }) {
  // Links stay in the server (or the owner's view of everything) the page is about.
  const scope = useScope();
  return (
    <ul className="mini">
      {rows.map((row) => (
        <li key={row.id}>
          <div className="line">
            {scope.kind === "none" ? (
              <span>{by === "code" ? row.code : <PlayerName name={row.playerName} none={row.playerId} />}</span>
            ) : by === "code" ? (
              <Link to={`${scope.base}/codes/${encodeURIComponent(row.code)}`}>{row.code}</Link>
            ) : (
              <Link to={`${scope.base}/players/${encodeURIComponent(row.playerId)}`}>
                <PlayerName name={row.playerName} none={row.playerId} />
              </Link>
            )}
            <span className="right">
              <When iso={row.createdAt} />
            </span>
          </div>
          <div className="detail">
            <ResultTag row={row} />
            <GameAnswer attempt={row} />
          </div>
        </li>
      ))}
    </ul>
  );
}

/** A server by its Discord name (or kingdom when unnamed); the id shows on hover. For owners' pages only. */
export function ServerLink({ id }: { id: string }) {
  const servers = useApi<GuildRow[]>("/servers");
  const server = servers.data?.find((candidate) => candidate.id === id);
  return (
    <Link to={`/servers/${id}`} title={`ID ${id}`}>
      {server ? <bdi>{serverTitle(server)}</bdi> : id}
    </Link>
  );
}
