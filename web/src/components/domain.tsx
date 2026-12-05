// Pieces that know the bot's data: code states, redemption results, reminders.
import { Link } from "react-router";

import type { CodeRow, GuildRow, RedemptionRow, ReminderRow } from "../types";
import { useApi } from "../api";
import { dateTime, errorNote, plural, serverName } from "../format";
import { Tag, When } from "./bits";

export function isExpired(code: CodeRow): boolean {
  return code.expiresAt !== null && new Date(code.expiresAt).getTime() < Date.now();
}

export function CodeStatus({ code }: { code: CodeRow }) {
  if (isExpired(code)) return <Tag tone="quiet">Минув</Tag>;
  if (code.status === "pending") return <Tag tone="warn">Активується</Tag>;
  return <Tag tone="good">Дійсний</Tag>;
}

export function ResultTag({ row }: { row: Pick<RedemptionRow, "success" | "errorCode"> }) {
  if (row.success) return <Tag tone="good">Успішно</Tag>;
  const note = errorNote(row.errorCode);
  return (
    <Tag tone="bad">
      {note ?? "Невдало"}
      {!note && row.errorCode ? `, код ${row.errorCode}` : ""}
    </Tag>
  );
}

export function reminderSchedule(reminder: ReminderRow): string {
  const when = dateTime(reminder.reminderTime);
  if (!reminder.repeatEveryDays) return `${when}, один раз`;
  if (reminder.repeatEveryDays === 1) return `${when}, щодня`;
  if (reminder.repeatEveryDays === 7) return `${when}, щотижня`;
  return `${when}, кожні ${plural(reminder.repeatEveryDays, "день", "дні", "днів")}`;
}

export function ReminderState({ reminder }: { reminder: ReminderRow }) {
  if (!reminder.isActive) return <Tag tone="quiet">Вимкнено</Tag>;
  if (reminder.lastError) return <Tag tone="bad">Помилка</Tag>;
  return <Tag tone="good">Працює</Tag>;
}

/** A short history of redemptions, newest first, for a drawer. */
export function RedemptionHistory({ rows, by }: { rows: RedemptionRow[]; by: "code" | "player" }) {
  return (
    <ul className="mini">
      {rows.map((row) => (
        <li key={row.id}>
          <div className="line">
            {by === "code" ? (
              <Link to={`/codes/${encodeURIComponent(row.code)}`}>{row.code}</Link>
            ) : (
              <Link to={`/players/${encodeURIComponent(row.playerId)}`}>{row.playerName ?? row.playerId}</Link>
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

/** A server by the name the owner knows it by; the id shows on hover. */
export function ServerLink({ id }: { id: string }) {
  const servers = useApi<GuildRow[]>("/servers");
  const server = servers.data?.find((candidate) => candidate.id === id);
  return (
    <Link to={`/servers/${id}`} title={`ID ${id}`}>
      {server ? serverName(server.kingdomId) : id}
    </Link>
  );
}
