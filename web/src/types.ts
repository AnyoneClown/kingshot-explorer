// Shapes of the API responses. They mirror api/schemas.py: change both together.
// Discord and row ids are strings: they do not fit a JavaScript number.

/** Who the visitor is in a server: a bot operator, a manager of the server, or a member of it. */
export type ServerRole = "owner" | "manager" | "member";

/** A server the visitor may open, and as what. */
export interface ServerRef {
  id: string;
  name: string | null;
  icon: string | null; // the site's own address of the server's icon
  role: ServerRole;
}

export interface Limits {
  maxOwned: number; // accounts a member may add, over all servers; 0: members cannot add
  serverLimit: number | null; // accounts the members of one server may add together; null: no limit
}

export interface Me {
  id: string;
  name: string;
  avatar: string | null;
  isOwner: boolean; // a bot operator: every address answers them, in every server
  servers: ServerRef[]; // may be empty
  limits: Limits;
  publicSignup: PublicSignup;
}

/** The public sign-up as it is for the visitor: accounts added without a server (docs/web.md). */
export interface PublicSignup {
  open: boolean; // new accounts may be added without a server
  redeem: boolean; // codes are redeemed for such accounts
  maxAccounts: number; // per person, counted over every account they added anywhere
  minAccountDays: number; // the Discord account's age
  minCastleLevel: number; // the lowest Town Center level of a game account
  owned: number; // accounts the visitor added, anywhere
  accountAllowedFrom: string; // when their Discord account is old enough
  canAdd: boolean; // open, old enough and with room (always for an owner)
}

/** The owners' page of the public sign-up. */
export interface PublicSignupSettings {
  open: boolean;
  redeem: boolean;
  updatedAt: string | null;
  updatedById: string | null;
  updatedByName: string | null;
  maxAccounts: number;
  minAccountDays: number;
  minCastleLevel: number;
  accounts: number; // the public accounts
  enabled: number; // of them switched on
  people: number; // who added them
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
  fromCalendar: boolean; // a ping before a calendar event: cancelled like any, changed under Event pings
  events: { art: string; title: string; category: string }[]; // what such a ping announces; [] otherwise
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
  serverId: string | null; // the server the account belongs to; null: none
  serverName: string | null;
  public: boolean; // added through the public sign-up, and still without a server
  mine: boolean; // the visitor added it
  canManage: boolean; // the visitor may switch and remove it
  // Who added the account: for the server's managers and for owners; null for a member.
  addedById: string | null;
  addedByName: string | null;
  addedByAvatar: string | null;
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
  botCanPost: boolean | null; // null for a category and until the bot has recorded it
}

export interface RoleRow {
  id: string;
  name: string;
  position: number;
  color: number;
  mentionable: boolean;
  managed: boolean; // owned by a bot or an integration
}

export interface GuildDetail {
  guild: GuildRow;
  channels: ChannelRow[];
  roles: RoleRow[];
  members: number; // people in the server the bot knows of, bots left out
  managers: number; // of them, how many manage the bot
  commands: CommandUse[];
  usageByDay: { day: string; uses: number }[];
  reminders: ReminderRow[];
  translations: number;
}

export interface PlayerList {
  rows: PlayerRow[];
  total: number;
  kingdoms: { kingdom: string; players: number }[];
  // Accounts per server (id null: of no server): only in the owner's list of everything.
  servers: { id: string | null; name: string | null; players: number }[]; // id null: no server; "public": the public sign-up
  // Only in a server's list: the server and the visitor's role in it at this request.
  server: ServerRef | null;
}

export interface RedemptionRow {
  id: string;
  code: string;
  playerId: string;
  playerName: string | null;
  userId: string | null; // who asked and where: owners only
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

// --- a server as its people see it ---------------------------------------------------------

export interface ServerOverview {
  server: ServerRef;
  limits: Limits;
  totals: {
    players: number; // accounts of this server
    playersEnabled: number;
    myPlayers: number; // of them, added by the visitor
    myOwned: number; // everything the visitor added anywhere: counts against limits.maxOwned
    limitUsed: number; // accounts members added here: counts against limits.serverLimit
    codes: number;
    codesActive: number;
    codesPending: number;
    redemptions30d: number;
    redemptionsOk30d: number;
  };
  redemptionsByDay: DayCount[];
  recentCodes: CodeRow[];
}

// --- changes -------------------------------------------------------------------------------

/** What became of each Governor ID of a change of several accounts. */
export interface BulkResult {
  changed: string[];
  refused: string[]; // in this server, but someone else's
  notFound: string[];
}

export interface MoveResult {
  moved: string[];
  notFound: string[];
}

/** `result` of a finished `players.add` job: every Governor ID sent is in exactly one list. */
export interface AddPlayersResult {
  added: { playerId: string; name: string | null; kingdom: string | null }[];
  alreadyHere: string[];
  alreadyElsewhere: string[]; // on another list; nothing more is told
  overLimit: string[]; // over the visitor's own limit
  overServerLimit: string[];
  notFound: string[]; // the game knows no such player
  castleTooLow?: string[]; // public sign-up: the Town Center is below minCastleLevel
  minCastleLevel?: number | null;
  unchecked: string[]; // the game's lookup did not answer
  invalid: string[]; // not a number
  ignored: string[]; // more than one request takes
  ownedAfter: number | null; // null for managers and owners
  maxOwned: number | null;
  serverLimit: number | null;
  selfRegistrationOff: boolean; // members cannot add accounts on this bot
  catchingUp: boolean; // the codes active now are being redeemed for the new accounts
}

/** Work the bot does for the site: asked for with a POST, then read until it is done or failed. */
export interface JobView<Result = Record<string, unknown>> {
  id: string;
  kind: string;
  status: "pending" | "running" | "done" | "failed";
  progress: JobProgress | null; // while a long job runs (alliances.import); null otherwise
  result: Result | null;
  error: string | null; // when failed: a short code from the documented list
  message: string | null; // when failed: the same in an English sentence
  createdAt: string;
  startedAt: string | null;
  finishedAt: string | null;
}

/** How far a running alliance import is. Updated at most once a second: a bar, not a counter. */
export interface JobProgress {
  step: "roster" | "ids" | "saving"; // reading the member list; finding Governor IDs; writing the list
  done: number;
  total: number;
}

// --- a server's managers: settings ----------------------------------------------------------

export interface SettingsValues {
  kingdom: number | null;
  giftCodeChannelId: string | null; // where code summaries and the sign-up panel go
  calendarChannelId: string | null; // the daily event calendar; needs a kingdom
  updateNewsChannelId: string | null; // null: the server's general channel
  updateNewsEnabled: boolean;
  translationLanguages: string[]; // language codes, at most maxLanguages; []: translation is off
  timeZone: string; // IANA name; reminder times are entered in it
  managerRoleId: string | null; // null: only members with Manage Server manage the bot
  aiReplies: boolean;
}

export type SettingName = keyof SettingsValues;

export interface RoleChoice extends RoleRow {
  assignable: boolean; // may be chosen as the manager role (not a bot's or an integration's)
}

export interface LanguageChoice {
  code: string;
  name: string;
  native: string;
  flag: string;
}

export interface ServerSettings {
  settings: SettingsValues;
  canChangeManagerRole: boolean;
  channels: ChannelRow[]; // every channel of the server, by position (categories too)
  roles: RoleChoice[]; // highest first; @everyone is not among them
  languages: LanguageChoice[];
  maxLanguages: number;
  timeZones: string[];
}

export interface SettingsProblem {
  field: string; // a name of SettingsValues
  code: string;
  message: string;
}

export interface SettingsResult {
  saved: boolean; // false: nothing was saved; problems says why
  problems: SettingsProblem[];
  changed: string[];
  settings: SettingsValues; // the settings as they are now
  warnings: { code: string; message: string; field: string | null }[];
  calendar: { posted: boolean; message: string | null } | null;
}

// --- a server's managers: reminders ---------------------------------------------------------

export interface ServerReminder extends ReminderRow {
  localTime: string; // reminderTime on the server's clock: "YYYY-MM-DD HH:MM"
  timeZone: string;
}

export interface ServerReminders {
  timeZone: string;
  reminders: ServerReminder[]; // active first, then by time
  channels: ChannelRow[]; // where a reminder can be created
}

export interface ReminderResult {
  saved: boolean; // false for a preview
  reminderId: string | null;
  channelId: string;
  time: string;
  localTime: string;
  timeZone: string;
  message: string;
  repeatEveryDays: number | null;
  pings: string[]; // labels: "@everyone", "@Role"; []: nobody is pinged
  droppedPings: string[]; // pings the author may not use in this channel
  warnings: { code: string; message: string }[];
}

// --- a server's managers: alliance import ---------------------------------------------------

export interface AllianceChoice {
  aid: string; // send this as "alliance" to import it
  tag: string | null;
  name: string | null;
  power: number | null;
  rank: number | null;
  memberCount: number | null;
  label: string;
}

export interface AllianceList {
  kingdom: number;
  alliances: AllianceChoice[]; // strongest first; [] when the kingdom has none
}

export interface AllianceImportResult {
  alliance: { aid: string; tag: string | null; name: string; kingdom: number };
  added: { playerId: string; name: string | null }[];
  alreadyHere: string[];
  alreadyElsewhere: string[];
  reenabled: string[]; // of alreadyHere: were switched off, on again
  overServerLimit: string[];
  skipped: string[]; // in-game names of members no source gave a Governor ID for
  serverLimit: number | null;
  catchingUp: boolean;
  sources: { cache: number; lookup: number; rosterSource: number };
}

// --- a server's managers: running a code again ----------------------------------------------

export interface RerunState {
  code: string;
  status: string; // "pending": the code is being redeemed right now
  lastRerunAt: string | null;
  nextRerunAt: string | null; // when a manager may ask again; null: now
  canRerun: boolean;
}

/** What a done `reminders.cancel` job carries. */
export interface ReminderCancelled {
  cancelled: boolean;
  reminderId: string;
  channelId: string;
}

export interface RerunResult {
  status: "queued" | "not_needed" | "too_soon" | "running" | "busy" | "unavailable";
  missing: number;
  total: number;
  minutes: number | null;
  nextRerunAt: string | null;
  summaryChannelId: string | null;
}

// --- game data: the calendar, KvK and rankings (the bot's copies; the site never asks the game) ---

export interface GameData<Data> {
  kingdom: number | null; // the server's; null when it has none
  timeZone: string;
  data: Data | null;
  fetchedAt: string | null;
  refreshing: boolean; // the bot is fetching a new copy: ask again in a few seconds
  error: "unavailable" | "not_tracked" | "empty" | "busy" | null;
  boards?: { type: number; name: string; alliance: boolean }[] | null; // /leaderboard only
}

export interface CalendarStatus {
  kind: string;
  phase: string;
  phaseName: string;
  number: number | null;
  target: string | null;
}

export interface CalendarEventRow {
  key: string;
  slot: string;
  title: string;
  category: string; // WAR, ALLIANCE, GROWTH, DEALS, SPECIAL, PACK
  start: string;
  end: string; // exclusive
  main: boolean;
  estimated: boolean;
  battle: boolean;
  dayOnly: boolean; // only the day is known, not the hour
}

export interface KingdomCalendar {
  kingdom: number;
  currentWeek: number;
  includesNextWeek: boolean;
  kvk: CalendarStatus | null;
  transfer: CalendarStatus | null;
  events: CalendarEventRow[];
}

export interface KvkMatch {
  season: number | null;
  title: string | null;
  date: string | null;
  opponent: number | null;
  side: string; // attacker, defender, unknown
  prep: string; // win, loss, unknown
  castle: string;
  castleCaptured: boolean;
  // Both sides' preparation points, where the KingShot Data API knew them.
  prepPoints?: number | null;
  opponentPrepPoints?: number | null;
}

export interface KvkPrepDay {
  day: number;
  points: number | null;
  opponentPoints: number | null;
  leader: number | null;
}

export interface KvkBoardEntry {
  rank: number;
  uid: number;
  kingdom: number | null;
  score: number | null;
  name?: string;
  tag?: string;
}

/** The newest KvK of the kingdom from the KingShot Data API (services/kvk_tracker.py). */
export interface KvkDetails {
  kingdom: number;
  season: number;
  opponent: number | null;
  attackSide: number | null;
  winner: number | null;
  prepStart: string | null;
  battleAt: string | null;
  battleEnd: string | null;
  endsAt: string | null;
  prep: { points: number | null; opponentPoints: number | null; leader: number | null; margin: number | null; days: KvkPrepDay[] } | null;
  prepObservedAt: string | null;
  // The top of each preparation day ("1" to "5"); "final" once the day is over.
  boards: Record<string, { capturedAt: string | null; final: boolean; entries: KvkBoardEntry[] }>;
}

export interface KvkRecord {
  kingdom: number;
  matchCount: number;
  wins: number;
  losses: number;
  undecided: number;
  winRate: number;
  prepWins: number;
  prepLosses: number;
  prepWinRate: number;
  attacks: number;
  defenses: number;
  castleCaptures: number;
  defensesHeld: number;
  currentStreak: string;
  history: KvkMatch[];
  details?: KvkDetails | null;
}

export interface KvkComparison {
  kingdomA: KvkRecord;
  kingdomB: KvkRecord;
  advantages: Record<string, number | null>;
  score: Record<string, number>;
  headToHead: { available: boolean; matches: KvkMatch[]; winsA: number; winsB: number };
}

export interface Ranking {
  board: number;
  name: string;
  unit: string;
  alliance: boolean;
  kingdom: number | null;
  entries: { rank: number; name: string; tag: string; text: string; value: number | null }[];
}

export interface CalendarPings {
  kingdom: number | null;
  timeZone: string;
  enabled: boolean;
  events: string[];
  channelId: string | null;
  leadMinutes: number;
  roleId: string | null;
  pings: string[];
  choices: { slot: string; title: string; category: string; nextStart: string | null }[];
  leadChoices: number[];
  channels: ChannelRow[];
  roles: RoleRow[];
  upcoming: ServerReminder[];
  refreshing: boolean;
  // Both of the alliance's Bear Traps; `value` is the next opening in game time (UTC), "" when not set.
  bearTraps: { trap: number; nextStart: string | null; value: string }[];
}

/** What a done `calendar_pings.save` job carries. */
export interface CalendarPingsResult {
  saved: boolean;
  events: string[];
  channelId: string | null;
  leadMinutes: number;
  roleId: string | null;
  pings: string[];
  warnings: { code: string; message: string }[];
}
