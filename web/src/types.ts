// Shapes of the API responses. They mirror api/schemas.py: change both together.
// Discord and row ids are strings: they do not fit a JavaScript number.

export type Role = "admin" | "user";

export interface Me {
  id: string;
  name: string;
  role: Role;
}

export interface DayCount {
  day: string; // YYYY-MM-DD, UTC
  ok: number;
  failed: number;
}

export interface CommandUse {
  command: string;
  uses: number;
}

export interface CodeRow {
  code: string;
  discoveredAt: string;
  expiresAt: string | null;
  status: string; // pending | completed
  completedAt: string | null;
  ok: number;
  failed: number;
  players: number;
}

export interface ReminderRow {
  id: string;
  guildId: string | null;
  channelId: string;
  channelName: string | null;
  reminderTime: string;
  roles: string[];
  message: string;
  repeatEveryDays: number | null;
  isActive: boolean;
  createdBy: string | null;
  createdByName: string | null;
  lastSentAt: string | null;
  lastError: string | null;
  createdAt: string;
}

export interface Overview {
  totals: {
    players: number;
    playersEnabled: number;
    codes: number;
    codesActive: number;
    codesPending: number;
    redemptions30d: number;
    redemptionsOk30d: number;
    // Only an admin is told about the bot's users, servers and reminders.
    users: number | null;
    usersActive7d: number | null;
    guilds: number | null;
    remindersActive: number | null;
    remindersFailing: number | null;
    translations: number | null;
  };
  redemptionsByDay: DayCount[];
  commands: CommandUse[];
  recentCodes: CodeRow[];
  failingReminders: ReminderRow[];
  recentUsers: UserRow[];
}

export interface UserRow {
  id: string;
  username: string;
  displayName: string | null;
  avatar: string | null; // the site's own address of the Discord avatar
  joinedAt: string;
  lastSeen: string;
  isActive: boolean;
  players: number;
  translations: number;
  redemptions: number;
}

export interface PlayerRow {
  id: string;
  playerId: string;
  playerUid: string | null;
  name: string | null;
  kingdom: string | null;
  castleLevel: string | null;
  enabled: boolean;
  createdAt: string;
  updatedAt: string;
  // Who added the player: only an admin is told.
  addedById: string | null;
  addedByName: string | null;
  avatar: string | null; // the photo uploaded in the game, served by the site
}

export interface TranslationRow {
  id: string;
  userId: string;
  userName: string | null;
  guildId: string | null;
  channelId: string | null;
  channelName: string | null;
  sourceLanguage: string | null;
  targetLanguage: string;
  original: string;
  translated: string;
  type: string;
  createdAt: string;
}

export interface UserDetail {
  user: UserRow;
  players: PlayerRow[];
  translations: TranslationRow[];
  redemptionsOk: number;
  redemptionsFailed: number;
  guildIds: string[];
}

export interface GuildRow {
  id: string;
  name: string | null; // as Discord names it; null until the bot has saved it
  icon: string | null;
  botPresent: boolean | null; // false once the bot was removed
  memberCount: number | null;
  configured: boolean;
  kingdomId: number | null;
  timeZone: string | null;
  translationLanguages: string | null;
  useRandomReplies: boolean;
  updateNewsEnabled: boolean;
  managerRoleId: string | null;
  giftCodeChannelId: string | null;
  calendarChannelId: string | null;
  calendarLastPostedOn: string | null;
  updateNewsChannelId: string | null;
  updateNewsLastId: string | null;
  createdAt: string | null;
  updatedAt: string | null;
  uses30d: number;
  usesTotal: number;
  lastUsedOn: string | null;
  rosterPlayers: number;
  reminders: number;
}

export interface ChannelRow {
  id: string;
  name: string;
  kind: string; // text, voice, category, news, stage_voice, forum, media
  categoryId: string | null;
  position: number;
}

export interface GuildDetail {
  guild: GuildRow;
  channels: ChannelRow[];
  commands: CommandUse[];
  usageByDay: { day: string; uses: number }[];
  reminders: ReminderRow[];
  translations: number;
}

export interface PlayerList {
  rows: PlayerRow[];
  total: number;
  kingdoms: { kingdom: string; players: number }[];
}

export interface RedemptionRow {
  id: string;
  code: string;
  playerId: string;
  playerName: string | null;
  userId: string | null; // only for an admin
  guildId: string | null;
  success: boolean;
  errorCode: string | null;
  message: string | null;
  createdAt: string;
}

export interface PlayerDetail {
  player: PlayerRow;
  ok: number;
  failed: number;
  redemptions: RedemptionRow[];
}

export interface ErrorBreakdown {
  errorCode: string | null;
  count: number;
  sample: string | null;
}

export interface CodeDetail {
  code: CodeRow;
  errors: ErrorBreakdown[];
  announcements: { channelId: string; channelName: string | null; guildId: string | null; messageId: string; createdAt: string }[];
}

export interface RedemptionList {
  rows: RedemptionRow[];
  total: number;
  errorCodes: { errorCode: string; count: number }[];
}

export interface SearchResults {
  users: { id: string; username: string; displayName: string | null; avatar: string | null }[];
  players: { playerId: string; name: string | null; kingdom: string | null }[];
  codes: { code: string }[];
  guilds: { id: string; kingdomId: number | null; name: string | null }[];
}
