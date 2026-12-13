// Pieces that know the bot's data: code states, redemption results, reminders.
import { Link } from "react-router";

import type { CodeRow, GuildRow, Outcome, RedemptionRow, ReminderRow } from "../types";
import { useApi } from "../api";
import { dateTime, errorLabel, errorNote, plural, serverTitle } from "../format";
import { t } from "../i18n";
import { useScope } from "../me";
import { Tag, When } from "./bits";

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
  if (isExpired(code)) return <Tag tone="quiet">{t("Expired", "Минув")}</Tag>;
  if (code.status === "pending") return <Tag tone="warn">{t("Redeeming", "Активується")}</Tag>;
  return <Tag tone="good">{t("Valid", "Дійсний")}</Tag>;
}

/** When a code stops working, as a cell or a fact: its date, "no longer valid", or "not stated" when the game gave none. */
export function expiryText(code: CodeRow): string {
  if (isRejected(code)) return t("No longer valid", "Більше не діє");
  return code.expiresAt ? dateTime(code.expiresAt) : t("not stated", "не вказано");
}

/** One attempt's outcome, or an account's best for a code (LastRedemption). */
export function ResultTag({ row }: { row: { outcome: Outcome; errorCode: string | null } }) {
  if (row.outcome === "ok") return <Tag tone="good">{t("Success", "Успішно")}</Tag>;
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
      {note ?? t("Failed", "Невдало")}
      {!note && row.errorCode ? t(`, code ${row.errorCode}`, `, код ${row.errorCode}`) : ""}
    </Tag>
  );
}

export function reminderSchedule(reminder: ReminderRow): string {
  const when = dateTime(reminder.reminderTime);
  if (!reminder.repeatEveryDays) return `${when}, ${t("once", "один раз")}`;
  if (reminder.repeatEveryDays === 1) return `${when}, ${t("daily", "щодня")}`;
  if (reminder.repeatEveryDays === 7) return `${when}, ${t("weekly", "щотижня")}`;
  return `${when}, ${t("every", "кожні")} ${plural(reminder.repeatEveryDays, ["day", "days"], ["день", "дні", "днів"])}`;
}

export function ReminderState({ reminder }: { reminder: ReminderRow }) {
  if (!reminder.isActive) return <Tag tone="quiet">{t("Off", "Вимкнено")}</Tag>;
  if (reminder.lastError) return <Tag tone="bad">{t("Error", "Помилка")}</Tag>;
  return <Tag tone="good">{t("Running", "Працює")}</Tag>;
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
              <span>{by === "code" ? row.code : (row.playerName ?? row.playerId)}</span>
            ) : by === "code" ? (
              <Link to={`${scope.base}/codes/${encodeURIComponent(row.code)}`}>{row.code}</Link>
            ) : (
              <Link to={`${scope.base}/players/${encodeURIComponent(row.playerId)}`}>{row.playerName ?? row.playerId}</Link>
            )}
            <span className="right">
              <When iso={row.createdAt} />
            </span>
          </div>
          <div className="detail">
            <ResultTag row={row} />
            {row.outcome === "failed" && row.message ? ` ${row.message}` : ""}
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
      {server ? serverTitle(server) : id}
    </Link>
  );
}
