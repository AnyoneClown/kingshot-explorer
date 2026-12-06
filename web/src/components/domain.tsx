// Pieces that know the bot's data: code states, redemption results, reminders.
import { Link } from "react-router";

import type { CodeRow, GuildRow, RedemptionRow, ReminderRow } from "../types";
import { useApi } from "../api";
import { dateTime, errorNote, plural, serverTitle } from "../format";
import { t } from "../i18n";
import { useScope } from "../me";
import { Tag, When } from "./bits";

export function isExpired(code: CodeRow): boolean {
  return code.expiresAt !== null && new Date(code.expiresAt).getTime() < Date.now();
}

export function CodeStatus({ code }: { code: CodeRow }) {
  if (isExpired(code)) return <Tag tone="quiet">{t("Expired", "Минув")}</Tag>;
  if (code.status === "pending") return <Tag tone="warn">{t("Redeeming", "Активується")}</Tag>;
  return <Tag tone="good">{t("Valid", "Дійсний")}</Tag>;
}

export function ResultTag({ row }: { row: Pick<RedemptionRow, "success" | "errorCode"> }) {
  if (row.success) return <Tag tone="good">{t("Success", "Успішно")}</Tag>;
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
            {!row.success && row.message ? ` ${row.message}` : ""}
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
