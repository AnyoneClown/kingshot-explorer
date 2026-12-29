# The site's API

The reference of the HTTP API behind the web site. How the site works, who may see what and
how it is deployed: [web.md](web.md).

Everything the page can ask. The shapes are the Pydantic models of `api/schemas.py`,
written here as they travel: camelCase names, ids as strings, moments as ISO 8601 in UTC
(`2026-12-06T18:00:00Z`), days as `YYYY-MM-DD`. `T | null` means the field is always
present and may be null.

## Common rules

- **Session.** Every `/api` address below needs the session cookie the sign-in sets; the
  page sends it by itself (same origin). Without it: `401 {"error": "Sign in first"}`.
- **Changes** (`POST`, `PATCH`, `DELETE`) send JSON (`Content-Type: application/json`) and
  must carry the site's own `Origin`, which a browser adds to such a request from the
  site's pages. Without it: `403 {"error": "Cross-site request refused"}`.
- **Errors** are always `{"error": "<a sentence in English>"}`, some with extra fields
  named below. The page should decide by the status (and `code` where given), not by
  the sentence.

| Status | When | Body |
|---|---|---|
| 401 | No valid session | `{"error": "Sign in first"}` |
| 403 | A change without the site's `Origin` | `{"error": "Cross-site request refused"}` |
| 403 | An owner's address, asked by someone else | `{"error": "Owners only"}` |
| 403 | A member changes an account of their server that someone else added (single-account addresses) | `{"error": "You can change only the accounts you added"}` |
| 403 | A manager's address of a server, asked by a member of that server; also a manager's job read by someone who no longer manages the server | `{"error": "Managers only"}` |
| 404 | No such thing *for this visitor*: a server they are not in (or that does not exist, or the bot left), an account outside the address's scope, another visitor's job, an unknown address | `{"error": "Not found"}` |
| 404 | A picture the bot has not downloaded | `{"error": "No picture"}` |
| 405 | An unknown address with a method other than GET | `{"error": "Method not allowed"}` |
| 409 | `POST /api/players/move`: the server has no room | `{"error": "...", "room": <number>}` |
| 409 | A manager's change that cannot be made now: a reminder that is no longer active, a code re-run inside the hour, an edit of an event ping | `{"error": "...", "code": "reminder_gone" \| "too_soon" \| "calendar_ping"}` (`too_soon` with `nextRerunAt`) |
| 413 | A body over 64 KB (`MAX_BODY_BYTES`); it is refused before it is read | `{"error": "Content Too Large"}` or the same text as plain text |
| 422 | A body or parameter of the wrong shape | `{"error": "The request is not valid."}` |
| 422 | A settings, reminder or event-ping form with a wrong value; a wrong kingdom or ranking on a game page | `{"error": "...", "code": "<code>"}`, for settings also `problems` (see the managers' part) |
| 429 | Too many requests (60 at once, then 2 a second) | `{"error": "Too many requests. Wait a few seconds."}`, header `Retry-After: <seconds>` |
| 429 | Too many jobs waiting (`POST …/players` and every manager address that answers 202) | `{"error": "...", "code": "too_many_own" \| "too_many"}`, header `Retry-After: 15` |
| 503 | The database did not answer | `{"error": "The database did not answer. Try again in a moment."}` |
| 503 | An address that queues a job, while the job queue (Redis) cannot be reached | `{"error": "...", "code": "queue_unavailable"}` ("Jobs: the limits and every error code") |

- **Lists** take `limit` (1–200, default 50) and `offset` (0–10,000); values outside are
  clamped, not refused. The page's pager stops there and says to narrow the list.
- **Who may call** is written per group below. "Server people" means a member or manager
  of the server in the address, or an owner. To everyone else a server address answers
  404, whatever comes after the server id. A manager's address answers a member of the
  server with 403.
- Roles in a response are `"owner"`, `"manager"` or `"member"`.

## Shapes used in several answers

```ts
ServerRef  { id: string, name: string | null, icon: string | null, role: "owner" | "manager" | "member" }
Limits     { maxOwned: number,            // accounts a member may add, over all servers; 0: members cannot add
             serverLimit: number | null } // accounts the members of one server may add together; null: no limit

PlayerRow {
  id: string,                 // row id; use playerId in addresses
  playerId: string,           // Governor ID
  playerUid: string | null,
  name: string | null,
  kingdom: string | null,
  castleLevel: string | null,
  enabled: boolean,           // codes are redeemed for it
  createdAt: string, updatedAt: string,
  serverId: string | null,    // the server the account belongs to; null: none
  serverName: string | null,
  mine: boolean,              // the visitor added it
  canManage: boolean,         // the visitor may switch and remove it
  addedById: string | null,   // who added it: managers and owners; always null for a member
  addedByName: string | null,
  addedByAvatar: string | null,   // address of that person's avatar, or null
  avatar: string | null,      // address of the photo uploaded in the game, or null
  lastRedemption: LastRedemption | null   // the code tried last and how it went; null: never tried.
                                          // Only in lists of accounts and in one account's answers
}
LastRedemption { code: string, outcome: Outcome,
                 errorCode: string | null,   // why; null unless outcome is "failed" or "already"
                 createdAt: string }
Outcome = "ok" | "already" | "failed"        // "already": the account had the code (ALREADY_REDEEMED,
                                             // ALREADY_REDEEMED_BY_API); it has the reward, no failure

RedemptionRow {
  id: string, code: string, playerId: string, playerName: string | null,
  userId: string | null, guildId: string | null,   // who asked and where: owners; null for everyone else
  success: boolean, errorCode: string | null, message: string | null, createdAt: string,
  outcome: Outcome            // from success and errorCode
}

CodeRow {
  code: string, discoveredAt: string, expiresAt: string | null,
  status: string,             // the bot's auto-redeem state: "pending", "completed", or "rejected"
                              // (the game refused it for everyone: no longer valid, whatever expiresAt says)
  completedAt: string | null,
  ok: number, already: number, failed: number,   // accounts the address covers, each once with the best
  players: number,                               // outcome of its attempts: ok + already + failed = players
  attempts: number            // attempts, retries and re-runs included
}

DayCount   { day: string, ok: number, already: number, failed: number }   // accounts per code, on the UTC
                                                                          // day of their last attempt

PlayerList {
  rows: PlayerRow[], total: number,                     // total matches the filters
  kingdoms: { kingdom: string, players: number }[],     // of every account the address covers, largest first
  servers: { id: string | null, name: string | null, players: number }[],  // only in GET /api/players; else []
  server: ServerRef | null    // only in GET /api/servers/{id}/players: the server and the visitor's role in it now
}
PlayerDetail   { player: PlayerRow,
                 ok: number, already: number, failed: number,   // codes tried for it, each with its best outcome
                 redemptions: RedemptionRow[] }                  // attempts, newest 60
CodeDetail     { code: CodeRow,
                 errors: { errorCode: string | null,
                           count: number,        // accounts that never got the code, by their last failed attempt
                           sample: string | null }[],
                 announcements: { channelId: string, channelName: string | null, guildId: string | null,
                                  messageId: string, createdAt: string }[],   // [] for a member
                 rejectedReason: string | null }   // a rejected code: GIFT_CODE_EXPIRED, GIFT_CODE_NOT_FOUND
                                                   // or GIFT_CODE_CLAIM_LIMIT_REACHED; null otherwise
RedemptionList { rows: RedemptionRow[], total: number,
                 errorCodes: { errorCode: string, count: number }[],   // failures among what the code, player
                                                                       // and mine filters leave
                 codes: string[] }   // the codes a code filter matched; [] without one
SearchResults  { users: SearchUser[], players: { playerId, name, kingdom }[], codes: { code }[], guilds: SearchGuild[] }
BulkResult     { changed: string[], refused: string[], notFound: string[] }   // Governor IDs

JobView {
  id: string, kind: string,
  status: "pending" | "running" | "done" | "failed",
  progress: object | null,    // while a long job runs (alliances.import: JobProgress); null otherwise
  result: object | null,      // when done; its shape depends on kind
  error: string | null,       // when failed: a short code
  message: string | null,     // when failed: a sentence to show
  createdAt: string, startedAt: string | null, finishedAt: string | null
}
```

Pictures: `avatar`, `addedByAvatar` and `icon` are addresses on this site (or null), to be
used as an `<img src>` as they are.

## Any signed-in visitor

| Method and address | Answer |
|---|---|
| `GET /api/me` | `Me` |
| `GET /api/me/players` | `PlayerList`: the accounts the visitor added, in any server or none |
| `POST /api/me/players` | Body `{"playerIds": string[]}` → `202` and a `JobView` of `players.add_public` (the public sign-up). `403 {"error", "code": "signup_closed"}` while it is closed, `403 {"error", "code": "account_too_new", "allowedFrom": iso}` for a Discord account too young; an owner is never refused either. `429` as every job |
| `GET /api/me/jobs/{jobId}` | `JobView` of a `players.add_public` the visitor asked for; 404 for any other job |
| `GET /api/me/players/{playerId}` | `PlayerDetail`; 404 unless the visitor added it |
| `PATCH /api/me/players/{playerId}` | Body `{"enabled": boolean}` → the changed `PlayerRow`; 404 unless the visitor added it |
| `DELETE /api/me/players/{playerId}` | `204`, no body; 404 unless the visitor added it |
| `POST /api/me/players/bulk` | Body `{"action": "enable" \| "disable" \| "remove", "playerIds": string[]}` → `BulkResult`, as a server's bulk change, over the accounts the visitor added (in any server or none). An account someone else added is in `notFound`, also for a manager or owner; `refused` is always empty here |
| `POST /api/players/{playerId}/photo-check` | `{"queued": boolean}`: the bot checks the in-game photo within minutes (true), or it was checked in the last day (false). 404 unless the visitor sees the account |

```ts
Me { id: string, name: string, avatar: string | null, isOwner: boolean,
     servers: ServerRef[],    // by name; for an owner every server the bot is in, each with role "owner"
     limits: Limits,
     publicSignup: PublicSignup }
PublicSignup { open: boolean, redeem: boolean,         // the owners' two switches
               maxAccounts: number, minAccountDays: number, minCastleLevel: number,
               owned: number,                           // accounts the visitor added, in any server or none
               accountAllowedFrom: string,              // when their Discord account is old enough (iso)
               canAdd: boolean }                        // open, old enough and under maxAccounts; always for an owner
```

The result of `players.add_public` is the `AddPlayersResult` of a server's addition, plus
`castleTooLow: string[]` (IDs whose Town Center is under `minCastleLevel`) and
`minCastleLevel`. `alreadyHere` means already among the visitor's own accounts.

`GET /api/me/players` takes `q`, `kingdom`, `state`, `sort`, `limit`, `offset` as the
server's list below. Its rows have `mine: true`, `canManage: true`, and `serverId` /
`serverName` say where each account belongs; `public: true` marks an account of the public
sign-up.

`servers` may be empty (a visitor whose servers the bot has left, or an owner before the
bot's first pass): show "no servers", not an error.

## A server: `/api/servers/{serverId}/…`

For the server's people. `{serverId}` is `ServerRef.id`.

| Method and address | Who | Answer |
|---|---|---|
| `GET …/overview` | Server people | `ServerOverview` |
| `GET …/players` | Server people | `PlayerList`: the accounts that belong to this server. `server.role` is the visitor's role there at this request (the same `ServerRef` as in the overview), so a page left open notices a role that changed |
| `POST …/players` | Server people | Body `{"playerIds": string[]}` → `202` and a `JobView` (kind `players.add`), see "Adding accounts" |
| `POST …/players/bulk` | Server people | Body `{"action": "enable" \| "disable" \| "remove", "playerIds": string[]}` → `BulkResult` |
| `GET …/players/{playerId}` | Server people | `PlayerDetail`; 404 when the account is not this server's |
| `GET …/players/{playerId}/history` | Server people | `GameData` with `PlayerHistory` (see "Game data" below); needs no kingdom of the server. 404 when the account is not this server's; `error: "empty"` when nothing is stored about the player |
| `PATCH …/players/{playerId}` | Whoever added it, a manager, an owner | Body `{"enabled": boolean}` → the changed `PlayerRow`; 404 not this server's; 403 someone else's (member) |
| `DELETE …/players/{playerId}` | The same | `204`, no body; 404 / 403 as above. The account leaves the list altogether |
| `GET …/codes` | Server people | `CodeRow[]`, newest first (at most 2,000): every code of the game, counts for this server's accounts |
| `GET …/codes/{code}` | Server people | `CodeDetail`; 404 for an unknown code. `announcements`: this server's channels for a manager or owner, `[]` for a member |
| `GET …/redemptions` | Server people | `RedemptionList`: redemptions for the accounts that belong to this server now |
| `GET …/search?q=` | Server people | `SearchResults`: up to 8 of this server's accounts and 5 codes; `users` and `guilds` are `[]`. A `q` under 2 characters answers all-empty |
| `GET …/jobs/{jobId}` | Whoever asked for the job, or an owner | `JobView`; 404 for another visitor's job or a job of another server; `403 {"error": "Managers only"}` for a job of a manager kind (every kind but `players.add` and `game.refresh`) when the visitor no longer manages the server |
| `GET …/calendar` | Server people | `GameData` with `KingdomCalendar` (see "Game data" below) |
| `GET …/kvk` | Server people | `GameData` with `KvkRecord` |
| `GET …/kvk/{opponent}` | Server people | `GameData` with `KvkComparison`: the server's kingdom against `opponent`; `422` `invalid_kingdom` (not 1–99999), `same_kingdom` |
| `GET …/leaderboard?board=` | Server people | `GameData` with `Ranking`, and `boards` to choose from. `board`: a type from `boards` (3, Personal Power, by default); `422` `invalid_board` |
| `GET …/event-boards` | Server people | `GameData` with `EventRankings`, and `boards` as above |

```ts
ServerOverview {
  server: ServerRef, limits: Limits,
  totals: {
    players: number, playersEnabled: number,   // accounts of this server
    myPlayers: number,                         // of them, added by the visitor
    myOwned: number,                           // everything the visitor added anywhere: counts against limits.maxOwned
    limitUsed: number,                         // accounts members added here: counts against limits.serverLimit
    codes: number, codesActive: number, codesPending: number,   // the game's codes, the same for every server;
                                                                // codesActive leaves out rejected codes
    redemptions30d: number, redemptionsOk30d: number,           // for this server's accounts: accounts per
    redemptionsAlready30d: number                               // code, as DayCount (all, redeemed, already had it)
  },
  redemptionsByDay: DayCount[],   // the last 30 UTC days, oldest first; a day without redemptions is left out
  recentCodes: CodeRow[],         // 6: the codes that still work, then the newest others; newest first
  setup: { kingdom: boolean, giftCodeChannel: boolean, calendarChannel: boolean } | null
                                  // which settings are set; for managers and owners, null for a member
}
```

Parameters of `GET …/players` (all optional):

| Parameter | Meaning |
|---|---|
| `q` | Part of a name, Governor ID or UID (up to 100 characters; only accounts added before 2026-12-23 may have a UID). For a manager or owner also part of the Discord name of who added the account |
| `kingdom` | Exactly this kingdom |
| `state` | `on` (enabled) or `off` (disabled) |
| `mine` | `true`: only the accounts the visitor added |
| `sort` | `created` (newest first, the default), `updated`, `name`, `kingdom`, `castle` (lowest Town Center first; a Truegold level such as `TG3` is above every number, an unknown level first) |
| `limit`, `offset` | Paging |

Parameters of `GET …/redemptions` (and the owners' `GET /api/redemptions`), newest first:

| Parameter | Meaning |
|---|---|
| `code` | A code in any letter case, or part of one: the API looks the text up in `gift_codes` (the code itself, else up to 50 codes that contain it) and filters the log by those exact codes, listed in `codes` of the answer. A text that names no known code is matched as typed |
| `player` | Exact Governor ID, or part of a name |
| `result` | `ok`, `already` or `failed` |
| `error` | An exact error code; applies only to failures, ignored with `result=ok` or `already`. `errorCodes` in the answer lists the 40 most frequent among what `code`, `player` and `mine` leave |
| `mine` | `true`: only the accounts the visitor added (added on 2026-12-13) |
| `limit`, `offset` | Paging |

**Changing accounts.** `canManage` on a row says whether the visitor may change it; the
server checks again. For a member that is the accounts they added; a member may add
accounts only while `totals.myOwned < limits.maxOwned` (the bot decides, see below).

- `PATCH` and `DELETE` on one account answer 404 or 403 as in the table.
- `POST …/players/bulk` never fails for a single account: every Governor ID (1–500 of
  them, each once) ends in exactly one list of `BulkResult`: `changed`, `refused` (in this
  server, but someone else's and the visitor is a member), `notFound` (not on the list, or
  not this server's). The accounts in `changed` are changed even when others are refused.
- Enabling an account makes the bot redeem the codes active now for it (the site queues
  that itself; there is nothing to poll).

**Adding accounts** is a job, because the bot looks each Governor ID up in the game:

1. `POST …/players` with `{"playerIds": ["12345678", "23456789"]}` (1–500 strings of 1–32
   characters; the bot takes the first 50 valid ones of a request). The answer is `202`
   with the `JobView`, `status: "pending"`.
   - `429` with `code: "too_many_own"` or `"too_many"`: too many jobs are open ("Jobs:
     the limits and every error code"). Try again after `Retry-After`.
2. Poll `GET …/jobs/{id}` about every 2 seconds until `status` is `done` or `failed`. A
   job usually finishes within seconds (one lookup per new ID). Stop polling after
   `done`/`failed`; a finished job stays readable for 7 days.
3. `done`: `result` is an `AddPlayersResult`. Every Governor ID sent is in exactly one of
   its lists (with `selfRegistrationOff` nothing was looked up: only `invalid` and
   `ignored` are filled):

```ts
AddPlayersResult {
  added: { playerId: string, name: string | null, kingdom: string | null }[],
  alreadyHere: string[],        // already on this server's list
  alreadyElsewhere: string[],   // on another list; nothing more is told
  overLimit: string[],          // over the visitor's own limit
  overServerLimit: string[],    // over the server's limit
  notFound: string[],           // the game knows no such player
  unchecked: string[],          // the game's lookup did not answer: try these again later
  invalid: string[],            // not a number
  ignored: string[],            // more than 50 in one request
  ownedAfter: number | null,    // accounts the visitor owns now; null for managers and owners
  maxOwned: number | null,      // and may own; null for managers and owners
  serverLimit: number | null,
  selfRegistrationOff: boolean, // members cannot add accounts on this bot; nothing was added
  catchingUp: boolean           // the codes active now are being redeemed for the new accounts
}
```

4. `failed`: `error` is a code from "Jobs: the limits and every error code" below
   (`players.add` has only the general ones); `message` says the same in English.

A job stays `pending` until the bot's next poll (every second) and `running` while it
works. While it is `pending` for long, the bot is probably restarting: the page may say so,
and after 2 minutes the job fails by itself.

**Game data.** The game addresses and a player's history answer at once with the copy the bot
saved (see [Game data on the site](web.md#game-data-on-the-site)); the page does not read the
`game.refresh` job, it asks the address again while `refreshing` is true.

```ts
GameData<Data> {
  kingdom: number | null,      // the server's; null: none set, and data is null
  timeZone: string,            // the server's clock
  data: Data | null,           // the copy; null: none yet
  fetchedAt: string | null,    // when the bot fetched it
  refreshing: boolean,         // the bot is fetching a new copy: ask again in a few seconds
  error: "unavailable" | "not_tracked" | "empty" | "busy" | "queue_down" | null,
                               // the last try failed: "not_tracked" the source does not know the kingdom (the
                               // calendar, a ranking), "empty" an empty ranking or nothing stored about the
                               // player; or the bot was not asked: "busy" too many requests are open,
                               // "queue_down" the job queue did not answer (data may still be the older copy)
  boards: { type: number, name: string, alliance: boolean }[] | null   // /leaderboard and /event-boards only
}
KingdomCalendar {
  kingdom: number, currentWeek: number, includesNextWeek: boolean,
  kvk: CalendarStatus | null, transfer: CalendarStatus | null,
  events: { key: string, slot: string, name: string, phase: string, title: string,
            category: string,            // WAR, ALLIANCE, GROWTH, DEALS, SPECIAL, PACK
            start: string, end: string,  // UTC; end exclusive
            main: boolean, estimated: boolean, battle: boolean,
            dayOnly: boolean }[],        // only the day is known, not the hour
  transferGroup: {                       // of the next or running transfer; missing in copies saved before 2026-12-23
    firstKingdom: number, lastKingdom: number | null,          // null: every newer kingdom too
    kingdomsExpected: boolean,                                 // worked out, not published by the game
    powerLimit: number | null, powerLimitExpected: boolean,
    place: number | null, places: number | null,               // the kingdom's place by Transfer Score, among so many
    leadingChance: number | null                               // 0 to 1; only for a kingdom with a forecast
  } | null
}
CalendarStatus { kind: string, phase: string, phaseName: string, number: number | null, target: string | null }
KvkRecord {
  kingdom: number, matchCount: number, wins: number, losses: number, undecided: number,
  winRate: number, prepWins: number, prepLosses: number, prepWinRate: number,   // rates in percent
  attacks: number, defenses: number, castleCaptures: number, defensesHeld: number,
  currentStreak: string,
  history: { season: number | null, title: string | null, date: string | null, opponent: number | null,
             side: string, prep: string, castle: string, castleCaptured: boolean,
             prepPoints?: number | null, opponentPrepPoints?: number | null }[],   // newest first, at most 50
  details?: KvkDetails | null,   // the newest KvK
  forecast?: {                   // the next KvK until its draw; missing in copies saved before 2026-12-23
    drawAt: string, prepStart: string, battleAt: string,   // UTC, expected times
    lowest: number, highest: number,                       // the kingdoms the opponent comes from, both included
    closest: number[]                                      // at most 5, the closest in strength first
  } | null
}
KvkDetails {
  kingdom: number, season: number,   // the game's own number, 3 above history's
  opponent: number | null, attackSide: number | null, winner: number | null,   // kingdoms; null: not known (yet)
  prepStart: string | null, battleAt: string | null, battleEnd: string | null, endsAt: string | null,
  phase: string, prepDay: number | null,   // when the copy was saved: the page works them out from the times
  prep: { points: number | null, opponentPoints: number | null, leader: number | null, margin: number | null,
          days: { day: number, points: number | null, opponentPoints: number | null,
                  leader: number | null }[] } | null,   // leader: who won the day; null while it runs and
                                                         // when its points were last read before it ended
  prepObservedAt: string | null,
  boards: { [day: string]: {   // the top of each preparation day, "1" to "5"
    capturedAt: string | null, final: boolean,
    entries: { rank: number, playerId?: string,   // Governor ID; missing when not known
               kingdom: number | null, score: number | null, name?: string, tag?: string }[] } }
}
KvkComparison {
  kingdomA: KvkRecord, kingdomB: KvkRecord,   // history: at most 10 each
  advantages: { [metric: string]: number | null },   // the kingdom ahead in each metric
  score: { [kingdom: string]: number },
  headToHead: { available: boolean, matches: KvkRecord["history"], winsA: number, winsB: number }
}
Ranking {
  board: number, name: string, unit: string, alliance: boolean, kingdom: number,
  fetchedAt?: string | null,   // when the source read it in the game; null when it does not say (Alliance Power)
  entries: { rank: number, name: string, tag: string, text: string, value: number | null,
             playerId?: string }[]   // the top 100. playerId: Governor ID, "" when not known; missing for
                                     // alliances and in copies saved before 2026-12-23
}
EventRankings {
  kingdom: number,
  events: { key: string,             // "<event id>-<start, unix time>": one run of the event
            name: string,            // in English
            start: string, end: string,          // UTC; end exclusive
            capturedAt: string | null,           // when the source read it in the game
            final: boolean,          // read after the end
            top200: number | null,   // the score of the 200th place, where it is known
            ownPlayersOnly: boolean, // several kingdoms are ranked together: only this kingdom's
                                     // players are in entries, with places among themselves
            entries: Ranking["entries"] }[]      // the running ones first; [] when no event has a ranking
}
PlayerHistory {                      // a null is "not known", never 0
  since: string, until: string,      // the 90 days
  readings: { at: string, power: number | null, kills: number | null }[],   // oldest first, hours to weeks apart
  powerChange: { by: number, days: number } | null,   // over about a month up to the last reading
  killsChange: { by: number, days: number } | null,
  preparations: { season: number,    // the game's own number, 3 above kingshot.net's
                  battleDay: string | null,   // YYYY-MM-DD
                  kingdom: number | null, opponent: number | null,   // the player's kingdom then, and its opponent
                  points: number, atLeast: boolean,   // atLeast: not all points are known
                  rank: number | null }[]    // in that kingdom; the newest first, at most 5
}
```

## A server's managers: settings, reminders, alliance import, running a code again

Added on 2026-12-06 on top of the server addresses above. Nothing above changed, and
three things were added there the same day: `JobView.progress`, `PlayerList.server`, and
`POST /api/me/players/bulk`.

All of these are under `/api/servers/{serverId}/…` and are for the server's **managers and
owners**:

- a **member** of the server gets `403 {"error": "Managers only"}`;
- anyone outside the server gets the usual `404 {"error": "Not found"}`;
- a reminder, channel or role that belongs to another server is not found (404) or not
  accepted (422), for an owner asking through this server's address too.

| Method and address | Answer |
|---|---|
| `GET …/settings` | `ServerSettings`: the settings and everything the form offers |
| `PATCH …/settings` | Body `SettingsChange` → `202` and a `JobView` (kind `settings.update`); `422` for a wrong form |
| `GET …/reminders` | `ServerReminders`: the active reminders; with `?state=all` the finished ones too (at most 500) |
| `GET …/reminders/{reminderId}` | `ServerReminder`; 404 when it is not this server's |
| `POST …/reminders` | Body `NewReminder` → `202` and a `JobView` (kind `reminders.save`); `422` for a wrong form |
| `PATCH …/reminders/{reminderId}` | Body `ReminderEdit` → `202` and a `JobView` (kind `reminders.save`); 404 not this server's; `409` when it is no longer active; `422` for a wrong form |
| `POST …/reminders/{reminderId}/cancel` | No body → `202` and a `JobView` (kind `reminders.cancel`); 404 not this server's; `409` when it is no longer active |
| `GET …/calendar-pings` | `CalendarPings`: the server's event pings and what to choose from, with both Bear Traps (`bearTraps`) |
| `PUT …/calendar-pings` | Body `CalendarPingsChange` (optional `bearTraps: [{trap, start}]`, game time UTC; null keeps them) → `202` and a `JobView` (kind `calendar_pings.save`); `422` for a wrong form (`invalid_bear_trap` for a time it cannot read, with `trap`: 1 or 2, the field it belongs to, and `reason`: `format` or `too_far`) |
| `POST …/alliances/lookup` | Body `{"kingdom": number}` → `202` and a `JobView` (kind `alliances.list`) |
| `POST …/alliances/import` | Body `{"kingdom": number, "alliance": string}` → `202` and a `JobView` (kind `alliances.import`) |
| `GET …/codes/{code}/rerun` | `RerunState`; 404 for a code the bot does not have |
| `POST …/codes/{code}/rerun` | No body → `202` and a `JobView` (kind `codes.rerun`); 404 unknown code; `409` inside the hour |

**Jobs here work as "Adding accounts" above**: `202` with a `JobView`, poll
`GET …/jobs/{id}` about every 2 seconds until `done` or `failed`. A job of these kinds is
read only while the visitor still manages the server: after a demotion the poll answers
`403 {"error": "Managers only"}`, like every other address here (an owner reads any job). When a job is not
queued, and every `error` a failed job of each kind can carry, are in "Jobs: the limits
and every error code" below.

**Forms are answered at once when they are wrong.** `PATCH …/settings` and the two
reminder forms are checked by the API before the bot is asked; a wrong form is a `422`
whose body has a `code` (and for settings a `problems` list), not a job. The bot checks
again against Discord, so the same `code` can still come back as a failed job or, for
settings, inside a `done` result with `saved: false`.

### Settings

```ts
SettingsValues {
  kingdom: number | null,
  giftCodeChannelId: string | null,     // where code summaries and the gift-code panel go
  calendarChannelId: string | null,     // the daily event calendar; needs a kingdom
  updateNewsChannelId: string | null,   // null: the gift-code channel, or without one the server's general channel
  updateNewsEnabled: boolean,           // false: off, whatever channel is stored
  allianceNoticeAid: string | null,     // the alliance whose in-game notice is posted, one of the server's kingdom
  allianceNoticeName: string | null,    // "[TAG] Name" when it was picked; read only, ignored when sent
  allianceNoticeChannelId: string | null, // where; nothing is posted without both an alliance and a channel
  kvkPostChannelId: string | null,      // where the news of the kingdom's KvK is posted; null: nowhere
  translationLanguages: string[],       // language codes, at most maxLanguages; []: translation is off
  translationSkipChannelIds: string[],  // channels whose chat is not translated, at most 25; kept while translation is off
  timeZone: string,                     // IANA name; reminder times are entered in it. A fixed offset is "Etc/GMT-2",
                                        // which is two hours AHEAD of UTC: show it as UTC+2
  managerRoleId: string | null,         // null: only members with Manage Server manage the bot
  aiReplies: boolean
}

ServerSettings {
  settings: SettingsValues,
  canChangeManagerRole: boolean,   // false: show managerRoleId read-only
  channels: ChannelRow[],          // every channel of the server, by position (categories too, for grouping)
  roles: RoleChoice[],             // highest first; @everyone is not among them
  languages: { code: string, name: string, native: string, flag: string }[],
  maxLanguages: number,            // 3
  timeZones: string[]              // every name the bot accepts, sorted (about 600)
}
ChannelRow { id: string, name: string, kind: string,   // "text", "news", "voice", "category", "forum", …
             categoryId: string | null, position: number,
             botCanPost: boolean | null }   // null for a category and until the bot has recorded it
RoleChoice { id: string, name: string, position: number, color: number, mentionable: boolean,
             managed: boolean,      // a bot's or an integration's role
             assignable: boolean }  // may be chosen as the manager role (not managed)
```

- A channel setting takes a channel of kind `text` or `news` only. `botCanPost: false`
  means the bot cannot post there now: allow the choice, and expect the `bot_cannot_post`
  warning in the result.
- `canChangeManagerRole` is true for an owner and for a manager who has Discord's
  **Manage Server** or **Administrator** themselves; a manager who only holds the manager
  role may not change it.

`SettingsChange` (the body of `PATCH …/settings`) has the fields of `SettingsValues`, all
optional. **Only the fields that are sent are changed**, and a field sent with its current
value is not a change, so the page may send its whole form.

```ts
SettingsChange {
  kingdom?: number | null,              // 1–99999. null is accepted only while the server has none: a kingdom cannot be removed
  giftCodeChannelId?: string | null,    // null clears the channel
  calendarChannelId?: string | null,
  updateNewsChannelId?: string | null,  // a channel also switches the news on and null switches them off, unless updateNewsEnabled is sent
  updateNewsEnabled?: boolean,
  allianceNoticeAid?: string | null,    // an "aid" of POST …/alliances/lookup for the kingdom of this form (or the saved one); null: off
  allianceNoticeChannelId?: string | null,
  kvkPostChannelId?: string | null,
  translationLanguages?: string[],      // [] switches translation off
  translationSkipChannelIds?: string[], // the whole list; [] translates every channel
  timeZone?: string,                    // matched as /settings does: case is ignored, "Kyiv" and "Київ" find Europe/Kyiv, "UTC+2" and "GMT+2" are two hours ahead
  managerRoleId?: string | null,        // null: back to Manage Server only
  aiReplies?: boolean
}
```

Answers of `PATCH …/settings`:

- `422 {"error": "Nothing to change.", "code": "nothing_to_change"}`: no known field was sent.
- `422 {"error": "<the first problem>", "code": "invalid_settings", "problems": SettingsProblem[]}`:
  nothing was asked of the bot. Every wrong field is listed.
- `202` and the job. Its `result` when `done`:

```ts
SettingsProblem { field: string,     // the name of the field in SettingsValues
                  code: string, message: string }

SettingsResult {
  saved: boolean,                    // false: nothing was saved; problems says why
  problems: SettingsProblem[],
  changed: string[],                 // names of the fields that changed; [] when the form changed nothing
  settings: SettingsValues,          // the settings as they are now: put them in the form
  warnings: { code: string, message: string, field: string | null }[],
  calendar: { posted: boolean, message: string | null } | null,  // the calendar's post, after a new kingdom or calendar channel
  panelPosted: boolean | null        // whether the gift-code panel is in the new gift-code channel; null when it did not change or was cleared
}
```

A form is saved whole or not at all: one problem and no field is changed.

| Problem `code` | Field | Meaning |
|---|---|---|
| `invalid_kingdom` | `kingdom` | Not a number from 1 to 99999, or an attempt to remove the kingdom |
| `kingdom_not_tracked` | `kingdom` | The event calendar (kingshot.net) does not know this kingdom. Only the bot can tell: comes in a `done` result |
| `unknown_channel` | a channel field, `translationSkipChannelIds` | Not a text or announcement channel of this server. A deleted channel that is still in the saved `translationSkipChannelIds` may be sent back |
| `too_many_channels` | `translationSkipChannelIds` | More than 25 |
| `kingdom_required` | `calendarChannelId`, `allianceNoticeAid` | A calendar channel and an alliance need a kingdom: send both |
| `unknown_alliance` | `allianceNoticeAid` | Not an id, or not among the alliances the bot can list (the kingdom's 100 strongest). The second only the bot can tell: comes in a `done` result |
| `alliances_unavailable` | `allianceNoticeAid` | The bot could not load the kingdom's alliances to check the choice; comes in a `done` result |
| `unknown_language`, `too_many_languages` | `translationLanguages` | A code not in `languages`; more than `maxLanguages` |
| `unknown_time_zone` | `timeZone` | Neither a name from `timeZones`, nor a city, nor an offset |
| `manager_role_denied` | `managerRoleId` | The visitor may not change the manager role |
| `unknown_role`, `role_not_assignable` | `managerRoleId` | Not a role of this server; a bot's or integration's role |

| Warning `code` | Meaning |
|---|---|
| `bot_cannot_post` | Saved, but the bot lacks View Channel, Send Messages or Embed Links in the channel named by `field`; the message says which |
| `panel_not_posted` | Saved, but the gift-code panel could not be posted in the new channel. Not said when `bot_cannot_post` names that channel already |
| `panel_not_pinned` | Saved, and the panel is in the new channel, but the bot lacks Pin Messages there: a manager should pin it |
| `kingdom_unchecked` | Saved, but the event calendar did not answer, so the kingdom was not checked |
| `alliance_notice_off` | Saved, and the server's [alliance notices](kingshot-data-api.md#alliance-notices) stopped: the alliance belongs to the kingdom before. Not said when the form itself sent `allianceNoticeAid` |

`calendar` is null unless the kingdom or the calendar channel changed and the server has
both; `posted: false` comes with the calendar's own sentence (for example that it will
retry). A job can also fail with `invalid` (a payload that is not a settings form: not
reachable from this address).

**The gift-code panel follows the gift-code channel**: a new channel gets the panel, pinned
where the bot may, and the old one goes away; `null` removes it. A panel that was deleted by
hand is posted again under `/settings` → **Channels** in Discord, not on the site.

### Reminders

```ts
ServerReminder {
  id: string,
  guildId: string | null,        // null for a reminder made before reminders recorded their server
  channelId: string, channelName: string | null,
  reminderTime: string,          // the next time it is posted (UTC)
  localTime: string,             // the same on the server's clock: "YYYY-MM-DD HH:MM"
  timeZone: string,
  roles: string[],               // whom it mentions: "everyone", "here", role names, or the id of a deleted role; []: nobody
  message: string,
  repeatEveryDays: number | null,
  isActive: boolean,
  createdBy: string | null, createdByName: string | null,
  lastSentAt: string | null, lastError: string | null, createdAt: string,
  fromCalendar: boolean          // an event ping: cancel it here, change the pings under Event pings
}
ServerReminders {
  timeZone: string,              // the server's; change it in the settings
  reminders: ServerReminder[],   // active first, then by time
  channels: ChannelRow[],        // where a reminder can be created: the server's text and announcement channels
  roles: RoleRow[]               // whom it can mention, besides @everyone
}

NewReminder  { channelId: string,
               when: string,                 // "YYYY-MM-DD HH:MM" (or with a T between) on the server's clock
               message: string,              // 1–1900 characters after trimming
               repeatEveryDays?: number | null,   // 1–365; null: once
               mentions?: string[],          // up to 5: "everyone" or a role's id; [] or left out: nobody
               preview?: boolean }           // true: check everything, save nothing
ReminderEdit { when?: string | null,         // null or left out: keep the reminder's time
               message: string, repeatEveryDays?: number | null,
               mentions?: string[] | null,   // null or left out: keep whom it mentions; []: nobody
               preview?: boolean }
```

An edit sends the whole reminder (`message` and `repeatEveryDays` as they should be
afterwards; leaving `repeatEveryDays` out makes it a one-time reminder). The channel of a
reminder cannot be changed. Threads are not offered for new reminders (the bot does not
record them), but a reminder made in a thread through Discord is listed and can be edited
and cancelled.

`422` answers of the two forms, `{"error": "<sentence>", "code": "<code>"}`:

| `code` | Meaning |
|---|---|
| `unknown_channel` | (`POST`) not a text or announcement channel of this server |
| `unknown_role` | `mentions` has something else than `everyone` and roles of this server |
| `invalid_time` | `when` is not `YYYY-MM-DD HH:MM` |
| `time_does_not_exist`, `time_is_ambiguous` | The local time falls into the hour the clocks skip, or the hour they repeat |
| `time_in_past` | Not in the future |
| `invalid_message` | Empty, or over 1900 characters |
| `invalid_repeat` | Not 1–365 |
| `invalid_time_zone` | The server's stored timezone is not valid: set it in the settings |

`PATCH` also answers `409 {"error": "This reminder is no longer active.", "code": "reminder_gone"}`.
`POST …/cancel` answers the same `409` for a reminder that is already cancelled or finished.

The job (`reminders.save`) is where the bot asks Discord what the author may do in the
channel, exactly as the `/reminders` form does. `result` when `done`:

```ts
ReminderResult {
  saved: boolean,                // false for a preview
  reminderId: string | null,     // null only for a preview of a new reminder
  channelId: string,
  time: string, localTime: string, timeZone: string,
  message: string, repeatEveryDays: number | null,
  pings: string[],               // labels to show: "@everyone", "@Role"; []: nobody is pinged
  droppedPings: string[],        // pings the author may not use in this channel: left out
  warnings: { code: string, message: string }[]
}
```

- What the author may not mention in that channel is left out (`droppedPings: ["@everyone"]`,
  warning `ping_dropped`). An edit without `mentions` keeps the reminder's, minus the ones its
  editor may not use.
- Warning `bot_cannot_ping`: the bot itself may not mention that there; the
  reminder is saved and will be posted without notifying anyone.
- `preview: true` is Discord's preview step: the same checks and the same result with
  `saved: false`. Show it before saving when the page wants a confirmation.

A failed job carries `cannot_post` (the author cannot write in that channel, so cannot
schedule posts there), `bot_cannot_post` (the bot cannot write there: the reminder could
never be delivered), `channel_gone`, `reminder_gone`, or one of the `422` codes above.

**Cancelling** (`POST …/reminders/{reminderId}/cancel`, no body) is a job too, since
2026-12-06 (it was a direct change for a few hours before; no page was built on that). In
Discord, **Cancel** works only in the reminder's own channel, so only for a manager who
can be there; the site cannot know that, so the bot asks Discord what the manager may do
in the reminder's channel, with the same check as for a change:

- `404 {"error": "Not found"}`: not a reminder of this server;
- `409 {"error": "This reminder is no longer active.", "code": "reminder_gone"}`: already
  cancelled or finished (answered at once, no job);
- `429`: too many open jobs (see below);
- `202` and the job (kind `reminders.cancel`). `result` when `done`:

```ts
ReminderCancelled { cancelled: true, reminderId: string, channelId: string }
```

A failed cancel carries `cannot_post` (the manager cannot see or write in the reminder's
channel: the code an edit gets there), `reminder_gone` (cancelled or finished between the
page's check and the bot's) or `channel_gone`. The bot's own permissions do not matter for
a cancel. After `done`, read the list again: the reminder is there with `isActive: false`
under `?state=all`.

An event ping (`fromCalendar: true`) is cancelled like any reminder and stays cancelled;
`PATCH` answers `409 {"code": "calendar_ping"}` for it.

### Event pings

What `/reminders` → **Event pings** sets ([event-calendar.md](event-calendar.md), "Event pings").

```ts
CalendarPings {
  kingdom: number | null,        // null: set the kingdom first (no choices then)
  timeZone: string,
  enabled: boolean,
  events: string[],              // the chosen event slots
  channelId: string | null, leadMinutes: number,
  roleId: string | null, nobody: boolean,   // without a role: @everyone, or nobody
  pings: string[],               // whom the pings mention, as saved ("@everyone", "@Role"); []: nobody
  choices: { slot: string, title: string, category: string, nextStart: string | null }[],
  leadChoices: number[],         // 5, 10, 15, 30, 60
  channels: ChannelRow[], roles: RoleRow[],
  upcoming: ServerReminder[],    // the next 10 pings written
  refreshing: boolean            // the calendar copy is being fetched: ask again for the choices
}
CalendarPingsChange {
  channelId: string, leadMinutes: number,
  roleId?: string | null, nobody?: boolean,   // without a role: @everyone, or nobody when true
  events: string[]               // up to 25 slots; [] turns the pings off
}
CalendarPingsResult {            // the job's result
  saved: true, events: string[], channelId: string | null, leadMinutes: number, roleId: string | null,
  pings: string[], warnings: { code: "ping_dropped" | "bot_cannot_ping", message: string }[]
}
```

The API answers `422` with `invalid_lead`, `invalid_events`, `no_kingdom`,
`unknown_channel` or `unknown_role` before a job is queued. Turning off (`events: []`)
checks none of them: nothing is posted, and a deleted channel is a reason to turn off. The
bot checks again, as for a reminder: the manager must be able to write in the channel
(`cannot_post`), the bot too (`bot_cannot_post`); a role or `@everyone` the manager may not
mention there is left out with the warning `ping_dropped`.

### Alliance import

What `/giftadmin import` does: pick a kingdom, pick one of its alliances, and its members
are put on this server's gift-code list. There is no preview in Discord and none here; the
selection step is the alliance list.

1. `POST …/alliances/lookup` with `{"kingdom": 830}` (a whole number from 1). Job kind
   `alliances.list`; usually a few seconds (one request to the game's data, kept for 10
   minutes). Alliances without a tag and a name are left out, unless none of the kingdom's
   has one. `result`:

```ts
AllianceList {
  kingdom: number,
  alliances: { aid: string,              // send this as "alliance" to import it
               tag: string | null,       // the 3-character tag
               name: string | null,
               power: number | null, rank: number | null, memberCount: number | null,
               label: string }[]         // one line, as Discord's menu shows it: "[FKN] Frost Knights - 97 members"
}                                         // strongest first, up to 100; [] when the kingdom has none
```

2. `POST …/alliances/import` with `{"kingdom": 830, "alliance": "<aid>"}`. `alliance` may
   also be an alliance's 3-character tag, as in Discord. Tags are case-sensitive: only
   the exact one counts, and a tag that several alliances share is refused. The ID of an alliance the list leaves out for want of a name
   works too. Job kind `alliances.import`; usually a few seconds. For an alliance the source has
   never read, the bot waits up to 5 minutes for the members' Governor IDs and reads again every
   20 seconds; the job's limit is 10 minutes. While it is `running`, the `JobView` carries
   `progress`:

```ts
JobProgress { step: "roster" | "ids" | "saving",   // reading the member list; waiting for Governor IDs; writing the list
              done: number, total: number }        // for "ids": members that have a Governor ID, of all members
```

   `progress` is null before the first report, for other kinds, and once the job has
   ended. A new step is written at once, counts within a step at most once a second: a bar,
   not a counter to rely on.

3. `result` when `done`. Every member with a Governor ID is in `added`, `alreadyHere`,
   `alreadyElsewhere` or `overServerLimit` (`reenabled` repeats some of `alreadyHere`);
   `unlinked` counts the others:

```ts
AllianceImportResult {
  alliance: { aid: string, tag: string | null, name: string, kingdom: number },
  added: { playerId: string, name: string | null }[],
  alreadyHere: string[],        // Governor IDs already on this server's list
  alreadyElsewhere: string[],   // on another list; nothing more is told
  reenabled: string[],          // were switched off on this server's list: on again
  overServerLimit: string[],    // the server's list is full
  unlinked: number,             // members without a Governor ID yet (their names are not known either)
  skipped: string[],            // always empty: read by pages opened before 2026-12-23
  serverLimit: number | null,
  catchingUp: boolean           // the codes active now are being redeemed for the new accounts
}
```

The imported accounts belong to this server and are added by the manager who ran the
import; there is no personal limit for an import, only the server's.

The failure codes of both kinds are in the table of "Jobs: the limits and every error
code". Members are put on the list as soon as their Governor ID is known, so after a `timeout`
some may be there already: reload the list before trying again.

### Running a code again

A manager's `/giftadmin redeem` with a code the bot already has: the code is run again for
the enabled accounts of this server that do not have it, and the summary is posted in the
server's gift-code channel. A server has one such run per code per hour (every server
waits in one redemption queue), whichever of its managers asks, in Discord or here. The
hour is the server's own (`gift_code_reruns`, a row per code and server): another server's
run neither makes this one wait nor shows in this server's answer. Owners are not limited,
an owner's run covers every server's accounts and uses up no server's hour. Handing the
bot a *new* code stays in Discord.

```ts
RerunState {
  code: string,
  status: string,                // the code's state; "pending": it is being redeemed right now; "rejected": the game
                                 // refused it for everyone, so the page offers no run
  lastRerunAt: string | null,    // the last run a manager of THIS server asked for (in Discord or here)
  nextRerunAt: string | null,    // when a manager of this server may ask again; null: now. Always null for an owner
  expired: boolean               // its expiry date has passed
  canRerun: boolean              // nextRerunAt is null and the code is not being redeemed, rejected or expired
}
```

The shape is as it was; since 2026-12-06 `lastRerunAt` and `nextRerunAt` are this server's
only (before, one hour was shared by all servers and its time shown to each). `status` is
the code's own state and the same for every server: while the code is being redeemed for
anyone it is `pending` and `canRerun` is false. A `rejected` code has `canRerun: false` too
(since 2026-12-13), but `POST` is not refused for it: the bot reopens the code and its
first account asks the game once more, which marks it rejected again if the game still
refuses it.

`POST …/codes/{code}/rerun`:

- `409 {"error": "...", "code": "too_soon", "nextRerunAt": "<moment>"}` inside the hour
  (for a manager), without asking the bot.
- `202` and the job (kind `codes.rerun`). `result` when `done`:

```ts
RerunResult {
  status: "queued"        // the code is running again; watch the redemption log and the Discord summary
        | "not_needed"    // every enabled account of the server has the code (or it has no accounts)
        | "too_soon"      // a manager of this server ran it within the hour: see nextRerunAt
        | "expired"       // the code's time is over: nobody can redeem it any more
        | "running" | "busy"   // the code is being redeemed already
        | "unavailable",  // the bot is shutting down, or could not reopen the code
  missing: number, total: number,    // enabled accounts of the server without the code, and all of them (an owner: of every server)
  minutes: number | null,            // about how long the run takes, when queued (the worker's estimate, proxies counted)
  nextRerunAt: string | null,        // with too_soon
  summaryChannelId: string | null    // the server's gift-code channel; null: none is set, no summary is posted
}
```

A job fails with `unknown_code` when the bot does not have the code (it was removed
between the page's check and the bot's). The run itself is not part of the job: it goes
on in the bot's redemption queue for about `minutes`, and its results appear in
`GET …/redemptions?code=` as they are made.

## Jobs: the limits and every error code

For every address that answers `202` with a `JobView` (`POST …/players` and the managers'
addresses).

**When a job is not queued (429).** The body is
`{"error": "<sentence>", "code": "too_many_own" | "too_many"}` with `Retry-After: 15`; no
job was written. (The 429 of the request rate limit has no `code`.) A job is *open* while
it is `pending` or `running`.

| `code` | Refused when | What is counted |
|---|---|---|
| `too_many_own` | The visitor already has **3** open jobs (`MAX_OPEN_PER_VISITOR`) | Every open job this visitor asked for: all kinds, all servers. It includes a `codes.catch_up` the site queued in their name when they switched accounts on or moved them (that job is itself never refused) |
| `too_many` | **20** jobs are open in all (`MAX_OPEN`) | Every open job of every visitor and server, the site's own included. Checked after `too_many_own` |

A job stops counting the moment it is `done` or `failed`; one nobody took fails by itself
after 2 minutes, and one left `running` by a bot that died after 11.

**When the queue cannot be reached (503).** The body is
`{"error": "The bot cannot be reached right now. Try again in a minute.", "code": "queue_unavailable"}`:
Redis did not answer, or the site has no `REDIS_URL`. Nothing was queued. Reading a job
answers the same way. Switching accounts on or moving them is not refused for it: only the
`codes.catch_up` that would follow is skipped (the accounts get the next code like
everyone).

**When a job fails.** `status` is `failed`, `error` is one of the codes below and nothing
else, and `message` is an English sentence for the same thing. The page shows its own text
by `error`; a code it does not know (a newer bot) can fall back to `message`.

Every kind:

| `error` | Meaning |
|---|---|
| `bot_unavailable` | Nobody took the job within 2 minutes (the bot, or for `codes.catch_up` the worker, is down or restarting), or the process that ran it stopped meanwhile. Try again later |
| `timeout` | The bot did not finish within the kind's time ([Work the bot does for the site](web.md#work-the-bot-does-for-the-site)). The change may or may not have been made: read the list, the settings or the reminders again before trying once more. `players.add` and `alliances.import` may have added some of the accounts; the others save in one step, so it is all or nothing |
| `error` | The job crashed in the bot. The message is a fixed sentence |
| `unknown_kind` | The bot is older than the site and does not know this kind |
| `forbidden` | The visitor's account is banned from the bot |
| `not_member` | The visitor is not in the server any more (also: the bot is not in it, asked by anyone but an owner) |
| `not_found` | The bot is not in the server any more (asked by an owner) |

Per kind, in addition:

| Kind | `error` | Meaning |
|---|---|---|
| `players.add` | — | None: what became of each Governor ID is in the result |
| `players.add_public` | `signup_closed` | An owner closed the public sign-up meanwhile |
| | `account_too_new` | The Discord account is younger than `PUBLIC_SIGNUP_MIN_ACCOUNT_DAYS` |
| every manager kind | `not_manager` | The visitor does not manage the server any more |
| `settings.update` | `invalid` | The payload is not a settings form (not reachable from the site's address). Wrong values are not failures: the job is `done` with `saved: false` and `problems` |
| `reminders.save` | `channel_gone` | The channel is not in the server any more |
| | `reminder_gone` | (edit) the reminder is no longer active, or was cancelled meanwhile |
| | `calendar_ping` | (edit) the reminder is an event ping: it is changed under Event pings (the API answers a 409 first) |
| | `cannot_post` | The author cannot write in that channel |
| | `bot_cannot_post` | The bot cannot write in that channel |
| | `invalid_time`, `time_does_not_exist`, `time_is_ambiguous`, `time_in_past`, `invalid_time_zone`, `invalid_message`, `invalid_repeat` | The form's own checks, made again by the bot (the API answers them with a 422 first) |
| `reminders.cancel` | `channel_gone` | The reminder's channel is not in the server any more |
| | `reminder_gone` | The reminder is no longer active (cancelled or finished meanwhile) |
| | `cannot_post` | The manager cannot see or write in the reminder's channel, so cannot cancel what is posted there |
| `alliances.list` | `invalid_kingdom` | Not a positive whole number |
| | `not_configured` | The bot has no token for the game data |
| | `lookup_failed` | The alliances could not be loaded: try again |
| `alliances.import` | `invalid_kingdom`, `not_configured`, `lookup_failed` | As for the list |
| | `none_found` | The kingdom has no alliances |
| | `loading` | The list was still loading: ask for the list again |
| | `invalid_alliance` | Not an alliance ID or tag of this kingdom, or a tag several alliances share |
| | `invalid_alliance_id` | The chosen alliance has no usable id |
| | `fetch_failed` | The alliance's members could not be loaded |
| | `wrong_alliance` | The data service answered with another alliance, or with one of another kingdom |
| | `no_members` | There is no member list of this alliance yet: try again in a few minutes |
| `codes.rerun` | `unknown_code` | The bot does not have this code |
| `game.refresh` | `invalid` | Not a copy the site asks for |
| | `other_kingdom` | A calendar, KvK record or ranking of another kingdom than the server's (the server's kingdom changed meanwhile) |
| | `not_on_list` | The player whose history was asked for is not on this server's list any more |
| `calendar_pings.save` | `no_kingdom` | The server has no kingdom |
| | `channel_gone` | The channel is not in the server any more, or is a thread |
| | `unknown_role` | Not a role id |
| | `cannot_post`, `bot_cannot_post` | As for `reminders.save` |
| | `invalid_lead`, `invalid_events` | The form's own checks, made again by the bot |

A `game.refresh` whose source fails is `done`, not `failed`: the failure is saved with the
copy (`error` in `GameData`).

`codes.catch_up` is queued by the site for itself and never returned to a page.

## Owners: everything, across servers

All of these answer `403 {"error": "Owners only"}` to anyone who is not an owner.

| Method and address | Answer |
|---|---|
| `GET /api/overview` | `Overview`: totals over everything, redemptions per day, commands used, newest codes, failing reminders, recent users |
| `GET /api/players` | `PlayerList` over every account. Parameters as a server's list (without `mine`), plus `server`: a server id, `none` for the old accounts of no server, or `public` for the public sign-up's. `servers` in the answer counts the accounts per server (`id: null` for none, `"public"` for the public sign-up) |
| `GET /api/public-signup` | `PublicSignupSettings`: the two switches, when and by whom they last changed (`updatedAt`, `updatedById`, `updatedByName`), the rules, and `accounts`, `enabled`, `people` of the public sign-up |
| `PUT /api/public-signup` | Body `{"open"?: boolean, "redeem"?: boolean}` → `PublicSignupSettings`. Turning `redeem` on queues `codes.catch_up` |
| `POST /api/players/bulk` | As a server's, over every account |
| `POST /api/players/move` | Body `{"playerIds": string[], "serverId": string \| null}` → `{"moved": string[], "notFound": string[]}` |
| `GET /api/players/{playerId}` · `PATCH` · `DELETE` | As a server's, for any account |
| `GET /api/codes` · `GET /api/codes/{code}` | Counts over every account; every announcement |
| `GET /api/redemptions` | The whole log, with `userId` and `guildId` |
| `GET /api/search?q=` | Also up to 6 Discord users and 5 servers |
| `GET /api/users` | `UserRow[]`: everyone the bot has met (newest activity first, at most 2,000) |
| `GET /api/users/{userId}` | `UserDetail`: the accounts they added, their last translations, the servers they were seen in |
| `GET /api/servers` | `GuildRow[]`: every server, with its settings and usage |
| `GET /api/servers/{serverId}` | `GuildDetail`: also its channels (`botCanPost`), roles, how many members and managers the bot knows of, command usage, reminders |
| `GET /api/reminders` | `ReminderRow[]` |
| `POST /api/reminders/{reminderId}/cancel` | The cancelled `ReminderRow`; 404 for an unknown one |
| `GET /api/translations` | `TranslationRow[]`: the newest 500 |

`POST /api/players/move` gives accounts to a server (`serverId`) or to none (`null`):

- `moved`: the accounts whose server changed. One already in that server is in neither
  list. `notFound`: not on the gift-code list.
- `404` when `serverId` is not a server the bot is in.
- `409 {"error": "...", "room": n}` when the accounts added by members (not by owners)
  would put the server over `MAX_PLAYERS_PER_SERVER`: nothing is moved, and `room` is how
  many more such accounts fit.
- Enabled accounts that moved get the codes active now (queued by the site).

An owner's servers in `GET /api/me` all have `role: "owner"`, and every server address
answers an owner as it answers a manager, plus the owner-only columns (`userId`,
`guildId` of a redemption). An owner adds accounts through a server's address too
(`POST /api/servers/{id}/players`), or without a server through `POST /api/me/players`.

`GET /api/reminders` and `POST /api/reminders/{reminderId}/cancel` stay the owner's view
over every server; a server's own reminders are in the managers' part above.

The shapes of `Overview`, `UserRow`, `UserDetail`, `GuildRow`, `GuildDetail`, `ChannelRow`,
`RoleRow`, `ReminderRow` and `TranslationRow` are in `api/schemas.py`; apart from
`GuildDetail` (new: `roles`, `members`, `managers`, `channels[].botCanPost`) they did not
change with the server model. On 2026-12-13 they gained the per-account counts:
`Overview.totals.redemptionsAlready30d` (as in a server's overview),
`UserDetail.redemptionsAlready` beside `redemptionsOk` and `redemptionsFailed` (codes per
account of theirs, each with its best outcome), and `GuildDetail.languages` (the server's
chat languages with their names, as `ServerSettings.languages`).

## Pictures

| Address | Who gets it |
|---|---|
| `GET /api/players/{playerId}/photo?v=` | An owner; whoever added the account; anyone in the server it belongs to |
| `GET /api/users/{userId}/avatar?v=` | An owner; the account itself; a manager of a server in which that person added an account |
| `GET /api/servers/{serverId}/icon?v=` | An owner; anyone in that server |

Everyone else, and a file the bot has not downloaded yet, gets 404: show the first letter
of the name. Use the addresses the rows carry (`avatar`, `addedByAvatar`, `icon`); `v`
names the file's version and the browser may keep the picture for 30 days.

## Sign-in addresses

| Address | What it does |
|---|---|
| `GET /auth/login?next=<path>` | Redirects to Discord; afterwards to `next` (a path of this site) or `/` |
| `GET /auth/invite` | Redirects to Discord's page that adds the bot to a server (scopes `bot applications.commands`, the permissions in `BOT_PERMISSIONS` of `api/auth.py`); needs only `WEB_DISCORD_CLIENT_ID`, which must be the bot's own application |
| `GET /auth/callback` | Discord's return. On failure redirects to `/?signin=<code>` ([Sign-in and roles](web.md#sign-in-and-roles)) |
| `POST /auth/logout` | `204`; removes the session |
| `GET /healthz` | `ok`, without a session |
