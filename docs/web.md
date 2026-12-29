# Web site and its API

A web site over the bot's data at `https://kingshot.anyoneclown.com`. Visitors sign in with
Discord and see the Discord servers they share with the bot: in each, that server's
gift-code accounts and what was redeemed for them, the game data of the server's kingdom
(event calendar, KvK, rankings), and nothing of any other server. It is
the first step of splitting the repository into one backend with several clients:

- `api/` — the backend's HTTP side: a FastAPI application over the same `db/` models and
  `services/` the bot uses.
- `web/` — the site (React, Vite), a client of that API.
- The Discord bot stays a client of the same code in-process: it imports `services/` and
  `db/` directly and does not go through HTTP.

The API, the bot and the worker (the bot's background work, "Background work: the worker
and Redis") are separate processes built from one Docker image, with this project's own
Redis between them. The site is built into the image and served by the API, so one
container holds the whole web side.

**The bot writes Discord's facts, the site only reads the database.** The site's process
makes no request to Discord or to the game (sign-in apart) and holds no bot token or API
key. Who is in which server, who manages it, channel and role names and pictures are
written by the bot ("Names and pictures"); what needs Discord or the game is done by the
bot as a job ("Work the bot does for the site").

The API's addresses, shapes and errors are in [web-api.md](web-api.md); past decisions and
what was verified when in [web-history.md](web-history.md).

## Roles and what each sees

Three roles, the same in the bot and on the site (`services/server_roles.py`):

| Role | Who |
|---|---|
| **Owner** | One of the bot owners (`ADMIN_USER_ID` / `ADMIN_USER_IDS`; "власники бота"). In every server, member or not |
| **Manager** of a server | A member with Discord's **Administrator** or **Manage Server**, or with the manager role chosen in `/settings` |
| **Member** of a server | Anyone else in that server |

A role belongs to a visitor *in a server*: the same person can manage one server and be a
member of another. The rule for the gift-code list (decided with the owner, 2026-12-06):

- An account is seen in the server it was added from (`registered_players.added_in_guild_id`).
  It is on the list once; adding it from a second server says only that it is on a list already.
- A **member** sees the server's accounts and adds, removes and switches the ones they
  added. A **manager** does that for every account of the server. Nobody but an owner sees
  or changes another server's accounts. In Discord, a member who types the ID of an account
  somebody else added in their server gets its name and results, and "My accounts" there shows
  it from then on, view only; on the site "My accounts" has only what the visitor added.
  There is no kingdom-wide roster any more, in the bot or on the site.
- An account with no server (added before servers were recorded: 715 of 1,122 on
  2026-12-06) stays without one. An owner sees and manages it; whoever added it still sees
  it among their own accounts. Nothing was backfilled: most of them are of one kingdom
  that three servers share, and no rule says whose they are. An owner gives chosen
  accounts to a server (`POST /api/players/move`).
- Since 2026-12-11 anyone signed in with Discord may also add their own accounts with no
  server: the **public sign-up** ("Public sign-up" below). Those accounts are marked
  `registered_players.public_signup` and are not the old accounts of no server.
- Redemption is not scoped: a code is redeemed for every enabled account within each
  server's limit. What a server is *shown* about it (summaries in Discord, counts and logs
  on the site) covers its own accounts.

| What | Member | Manager | Owner |
|---|---|---|---|
| Their servers (`/api/me`) | The servers they and the bot are both in | The same | Every server the bot is in |
| A server's overview | Its accounts (all, enabled, the visitor's own), the two limits and how much of each is used, redemptions for its accounts per day for 30 days, the newest codes with its accounts' results | The same | The same |
| A server's accounts | List, search by name or Governor ID, kingdom and state filters, detail with the redemption history and, on request, the player's power, kills and KvK preparations over time; `mine` marks the visitor's own; **not** who added the others | Also who added each account (Discord name and avatar), and search by that person | The same |
| Changing accounts | Add by Governor ID (up to `MAX_SELF_REGISTERED_PLAYERS` over all servers); switch on/off and remove the ones they added | Add without a personal limit; switch and remove any account of the server | The same, in every server; move accounts between servers |
| "My accounts" (`/api/me/players`) | Everything the visitor added, in any server or none. A member of a server adds from there with **Add to {server}** (that server's `players?add=1`); **Add without a server** (the public sign-up) is a second button, shown only while the sign-up is open | The same | The same; an owner adds there with no limit, even while it is closed |
| Codes | The game's codes (they are the same for everyone) with the results of this server's accounts, counted per account ("Gift-code results on the site"), and its failures by reason | Also the channels of this server where the bot announced the code | Also in the global view: every channel |
| Redemption log | This server's accounts, with filters by code (any part, any letter case), player, result (redeemed, already had it, failed), reason and "only my accounts" | The same | Also who asked for a redemption and from which server |
| Search | This server's accounts and the codes | The same | Global search also finds Discord users and servers |
| The server's settings (what `/settings` changes) | Nothing (403) | Read them with the server's channels and roles to choose from; change them. The manager role only with Discord's **Manage Server** or **Administrator** | The same, the manager role included |
| The server's reminders | Nothing (403) | List and detail of every channel's reminders; create, edit, cancel | The same |
| The server's game data: event calendar, KvK record and comparison, rankings (what `/calendar`, `/kvk`, `/leaderboard` show) | Read, for the server's kingdom (a comparison with any kingdom) | The same | The same |
| The server's event pings (`/reminders` → **Event pings**; on the site, the Reminders page, section `#event-pings`) | Nothing (403) | Read; choose events, channel, lead time and whom to mention; turn off | The same |
| Alliance import (`/giftadmin import`) | Nothing (403) | A kingdom's alliances, and the import of one onto the server's list | The same |
| Running a known code again | Nothing (403) | Once an hour per code and server; for this server's accounts. A server's hour is its own: it neither waits for another server nor sees when another ran the code | Any time; for every server's accounts |
| Everything across servers: global overview, all accounts, Discord users, servers with their settings, channels and roles, reminders (and cancelling one), the translation log | Nothing (403) | Nothing (403) | Yes |

Why these lines:

- A member sees game data of their server (names, kingdoms, what the game answered), which
  the bot shows the same people in Discord. Of Discord accounts a member learns only
  whether an account is their own.
- A manager also learns who in their server added which account, because they are the one
  who sorts out a wrong or abandoned account. They learn nothing about people who added
  nothing there.
- The translation log (message text written by members) and the full list of Discord
  users are the owner's only.

- Settings, reminders, the alliance import and the code re-run are the manager's in Discord
  too (`/settings`, `/reminders`, `/giftadmin`). A member gets a 403 there rather than a
  404: they know the server exists. Discord shows a channel's reminders to anyone who can
  run `/reminders` in that channel; the site's list covers every channel of the server at
  once, including channels a member cannot see, so it is the manager's. It also covers
  channels the manager cannot see in Discord (see "Known limitations"): reading is by
  role, while creating, changing and cancelling ask the bot what the manager may do in
  that channel.
- Game data is the game's own, public information that `/calendar`, `/kvk` and
  `/leaderboard` show anyone in Discord, so every member sees their kingdom's. Event pings
  post in a channel and may mention a role, so they are the manager's, as reminders are.
- A holder of the manager role manages the bot but cannot hand that power to another role:
  the manager role is changed only by someone with **Manage Server** itself, on the site
  as in `/settings`.

`/terms` and `/privacy` (`web/src/pages/Legal.tsx`) are open without sign-in: the Discord
application's page links to them. Their contact address `kingshot@anyoneclown.com` is a
Cloudflare Email Routing rule on the `anyoneclown.com` zone that forwards to the operator's
mailbox. The privacy text describes what `db/models.py` stores and which providers receive
data (docs/ai-providers.md): change it when that changes.

The UI is in English unless the browser lists Ukrainian among its preferred languages
(`navigator.languages` has a `uk*` entry; decided 2026-12-13). A switch in the top bar (and
on the sign-in page) changes it; the choice is remembered in `localStorage`
(`kingshot-web-lang`) and wins over the browser. Russian is not mapped to Ukrainian. The
bot follows the same glossary ("The site and the bot in two languages" below).

## Public sign-up

Asked for by the owner on 2026-12-11: gift codes for any KingShot player, not only the
players of servers the bot is in, with a switch in the owner's part of the site against
spam. Anyone who signs in with Discord adds their own Governor IDs on "My accounts"
(`/me/players`); the accounts belong to no server. Since 2026-12-13 someone who is in a
server with the bot is sent to add there first: on "My accounts" the public sign-up is the
second button, **Add without a server**, with its conditions in one line ("The pages:
navigation, forms and jobs").

The rules (decided with the owner), `services/public_signup.py::PublicSignupRules`:

| Rule | Default | Setting |
|---|---|---|
| Accounts one person may have added, counted with those they added in servers | 3 | `PUBLIC_SIGNUP_MAX_ACCOUNTS` |
| How old the Discord account must be, from its id (a snowflake holds its creation time) | 30 days | `PUBLIC_SIGNUP_MIN_ACCOUNT_DAYS` |
| The lowest Town Center level the bot takes, read from the game when the account is looked up ("TG3" counts as 33; an unknown level passes) | 10 | `PUBLIC_SIGNUP_MIN_CASTLE_LEVEL` |
| How many public accounts in all | No limit | — |

An owner is held to none of them. The bot and the site read the same three settings;
give both the same values.

Two switches, in `site_settings` (key and value), changed by an owner on the Overview
("Sign-up without a server") through `PUT /api/public-signup`. Both are on until an owner
turns one off:

- **Open to new accounts** (`public_signup.open`). Off: nobody but an owner can add an
  account without a server, and someone in no server with the bot cannot sign in unless
  they added an account before (they keep their list and can switch or remove it).
- **Redeem codes for these accounts** (`public_signup.redeem`). Off: every public account
  is left out of the code runs (`PlayerRegistryService.get_auto_redeem_targets`), whatever
  its own switch says. Nothing is removed. Turning it back on queues `codes.catch_up`, so
  the codes still valid are redeemed for them.

Public accounts come last in every code run, after every server's accounts. With about 2 s
an account, a run over a long list reaches them last, and a code that runs out first
reaches the servers' players first.

How an addition goes: `POST /api/me/players` checks the switch and the Discord account's
age (403 `signup_closed` / `account_too_new`), then queues `players.add_public` for the
bot. The bot checks both again, looks the IDs up in the game as for a server, and refuses
an ID whose Town Center is too low (`castleTooLow`). The person's room is filled with the
IDs the bot takes: an ID refused after the look-up does not use up a place. An ID already
on the list (in a server or not) is not added again, and nothing more is said about
another person's account.

The 715 accounts with no server from before servers were recorded are not public
accounts: neither switch touches them, and they stay in the owner's filter "No server".

## Names and pictures

The site shows servers and channels by their Discord names, users with their Discord
avatars, servers with their icons and players with the photo they uploaded in the game. The
site never asks Discord or the game for any of it: the bot writes names, members and roles
into the database and downloads pictures into a folder on the Pi (the `pictures` volume),
and the API serves them from there at the site's own address.

| What | Stored in | Written by |
|---|---|---|
| Server name, icon hash, member count, whether the bot is still there | `discord_guilds` | The bot (`services/discord_directory_service.py`): a full pass when it is ready and every 6 hours, plus `on_guild_join`/`remove`/`update` |
| Channels (no threads): name, kind, category, position, and whether the bot may post there (`bot_can_post`: it sees the channel, may send and embed links) | `discord_channels` | The same pass, plus `on_guild_channel_create`/`update`/`delete`; `bot_can_post` again whenever the bot's own roles or a role's permissions change |
| Roles (not `@everyone`): name, position, colour, mentionable, managed by an integration | `discord_roles` | The same pass, plus `on_guild_role_create`/`update`/`delete` |
| Who is in each server (bots left out), whether they manage the bot there (`is_manager`) and whether they have Discord's **Manage Server** or **Administrator** themselves (`manages_server`: only they may change the manager role) | `discord_members` | The same pass, plus `on_member_join`, `on_raw_member_remove`, `on_member_update` (roles changed), a role's permissions changed or a role deleted, the server's owner changed, `on_guild_available` once the bot is running (a server back after an outage on Discord's side; at start the full pass saves every server, so it is not saved twice), and at once when a manager picks another manager role in `/settings` |
| A user's avatar hash | `users.avatar_hash` | The same pass for users in `users` the bot can see, plus `on_user_update` |
| A player's uploaded photo | `registered_players.avatar_url`, `avatar_checked_at`, `avatar_wanted_at` | Every profile the bot fetches (adding a player, `/player`, a redemption lookup), and `services/player_avatar_service.py`: every minute up to 20 players opened on the site (see "Fresh photos on demand"), and every 30 minutes 10 players never checked or checked over 7 days ago; one request each, 1.5 s apart, stopping at a failure that would be the same for everyone, after three unreadable players in a row, and when the day's requests run low ([the request budget](game-data-api.md#the-request-budget)) |

- A server the bot leaves keeps its row (`bot_present` false) so old logs keep a name; its
  channels are dropped. Servers are listed when the bot is in them, even before any setting
  or command.
- Saving an avatar does not change `users.last_seen`, and saving a photo does not change
  `registered_players.updated_at`: neither is activity.
- **`discord_members` is what the site's access rests on**: who may sign in, which servers
  they see and what they may change there. `is_manager` is computed by
  `services/server_roles.py::is_server_manager`, the function the bot's own permission check
  (`AccessPolicy.is_guild_manager`) uses, from the live Discord member and the manager role
  read from `guild_configurations` in the same transaction. The bot owners are not marked
  in the table: the site knows them from `ADMIN_USER_IDS`.
- **A row must not outlive what it stands for**, so the writes follow three rules
  (`DiscordDirectoryService._in_turn`):
  - The writes of one server run one after another, in the order they were asked for.
    Discord's events are handled as separate tasks: without this, the delete of a member
    who was kicked a moment after joining could be committed before the insert of the
    join, and the row would stay.
  - What is written is what the bot's cache says when the write's turn comes, not what
    the event carried: a member the server no longer has is not written
    (`save_member`), a member who is back is not deleted (`drop_member`), nothing is
    written for a server the bot has left, and a leave handled after the bot came back
    drops nothing (`mark_left`).
  - A write that fails (the database is away) is not left for the next full pass: the
    whole server is saved again after 15 seconds, then after 1 and after 5 minutes if
    that fails too (`RETRY_DELAYS`). Only when all three fail does the full pass remain,
    and the log says so.
- A member is removed from the table when they leave, when the bot leaves the server, and
  by a full pass that no longer finds them. A pass removes nobody while the bot does not
  hold the server's whole member list yet (`guild.chunked` false, right after a start):
  someone it has not been told about must not be taken for gone.
- A server the bot leaves loses its channels, roles and members at once
  (`DiscordDirectoryService.mark_left`), so nobody keeps access through it. A full pass
  works from the list of servers as it was when the pass began and takes a while, so each
  server is looked at again when its turn comes: one the bot left meanwhile is not written
  back, and one it joined meanwhile is not taken for left. A full pass
  also drops the servers it no longer finds, unless it finds **no server at all**: a bot
  that reports zero servers has more likely lost its view of Discord (a pass during a
  reconnect) than left every server, and forgetting everyone would lock all visitors out.
  Such a pass marks nothing as left and logs a warning.
- A player's photo comes from the profile on Jeabslist: `avatar_url` is an address under
  `/avatars/` for a photo the player uploaded and under `/assets/preset_avatars/` for one of
  the game's portraits ([Photos](game-data-api.md#photos)). A portrait counts as no photo:
  the site shows the game's default portrait for every such player
  (`web/src/assets/default-player.webp`, built into the page with a hashed name). An empty
  address means "not known", and the photo saved before stays.
- **A picture not downloaded yet** is a 404: the page shows the default portrait (a
  player) or the first letter of the name (a Discord account or a server) and asks again
  after 15, 30, 60, 120 and 240 seconds (`Avatar` in `web/src/components/bits.tsx`, with
  `&retry=N` so the browser asks the server rather than its memory). A 404 is never kept
  by the browser (`no-store`).
### The picture folder

`services/picture_store.py` keeps the current version of every picture and nothing older:

```
pictures/users/{discord user id}/{avatar hash}.png
pictures/servers/{discord server id}/{icon hash}.png
pictures/players/{governor id}/{photo version}.{png|jpg|webp|gif}
```

- **The bot writes, the site reads.** In `compose.yaml` the `pictures` volume is mounted
  at `/app/pictures` in the bot and read-only in `web`; `PICTURES_DIR` changes the place
  (default `pictures`, relative to the working directory).
- **When the bot downloads.** Avatars and icons: with each full pass (every 6 hours, which
  also fetches whatever is missing) and right after an avatar, icon or server change.
  Players' photos: at once after `/player` for a player on the list, after each check of
  a player with Jeabslist (the one-minute queue and the 30-minute batch), and in every
  30-minute run, which makes the folder match `registered_players.avatar_url`, so a photo
  saved anywhere else appears within half an hour. Downloads go one at a time,
  0.2 s apart; an address without a usable picture (404, not an image, over 2 MB) is tried
  again a day later, one whose server did not answer after 10 minutes.
- **A new version replaces the old file**; a user back to Discord's default avatar, a
  server without an icon, a player without a photo or a row that is gone loses its folder.
  A file is written under a temporary name and renamed, so the site never serves half of
  one.
- **Addresses come only from the database**: a Discord hash that must look like one, a
  photo address over https on `jeabslist.com` under `/avatars/`, or on the game's own host
  (`got-global-avatar.akamaized.net`), which addresses saved before 2026-12-23 name
  (`PLAYER_PHOTO_HOSTS`; the bot, the worker and the site must run the same version of it).
  A photo's version is a hash of its address, so each of those is downloaded once more when
  the player is next checked. Folder and file names must be letters, digits,
  `_` or `-`.
- **The site asks no one.** `/api/users/{id}/avatar?v={hash}`, `/api/servers/{id}/icon?v=`
  and `/api/players/{id}/photo?v=` name a file; the API answers from disk with no outgoing
  request. Who may have a picture follows who may see its row ([web-api.md](web-api.md#pictures)). For a visitor who is not an owner that check is answered from memory:
  `Access.pictures` (`api/access.py`) reads once which accounts they see and, for a
  manager, who added accounts in their servers, and keeps it for 30 seconds like their
  roles; the dozens of pictures a page asks for at once wait for that one read instead of
  making one each (each read to the database in the cloud takes about 0.1 s, and the
  read pool holds 8 connections, so a page of 50 photos used to wait about 3 s). The
  browser then keeps a picture for 30 days (`private, immutable`; a new version is a new
  address). A file not yet downloaded is a 404 and the page shows a stand-in
  until it is there (see "A picture not downloaded yet" above).
- **Size.** About 20 KB a picture (a game photo measured 22 KB; Discord serves avatars at
  128 px), so 10,000 pictures are about 200 MB. The folder can be deleted at any time: the
  next passes download everything again.

A player's photo is game data: whoever sees the account sees it. A Discord avatar is shown
to its own account, to a manager for the people who added accounts in their server, and to
owners. A server's icon is shown to the people in that server and to owners.

### Fresh photos on demand

A player changes their photo in the game whenever they like, and the weekly check would
show the old one for days. So a player someone looks at is checked sooner:

- **`/player`** fetches the profile anyway: the bot stores its photo and, for a player on
  the list, downloads it at once.
- **Opening a player on the site** sends `POST /api/players/{id}/photo-check` to the API,
  nowhere else (the page still makes no request outside the site). The API only sets
  `registered_players.avatar_wanted_at`, and only when the player was not checked in the
  last day and is not queued already; it answers `{"queued": true|false}` and 404 for a
  player not on the list. The bot's one-minute job checks up to 20 queued players with
  Jeabslist, oldest request first, stores the photo, downloads it and clears the flag.
  The open drawer reads the player again 30, 70, 120 and 180 seconds after a `true`, and
  when the photo changed it reloads the list behind it too, so the new photo shows
  without a reload of the page.
- Anyone who sees the account may ask (a member of its server, whoever added it, an
  owner): it changes no data anyone sees, and the one-day rule keeps it to one request to
  Jeabslist per player a day however often the page is opened. Like every change, it needs
  the site's own `Origin`.

Names and pictures appear only after the bot runs with migration `20261206120000`
applied (the photo queue needs `20261206150000`; members, roles, `bot_can_post` and jobs
need `20261206180000`): deploying only the `web` service shows
the old ids (and its new queries fail until the migration runs). The first full pass downloads every avatar and icon; photos of
existing players fill in over days (at most 480 players a day are checked with Jeabslist, and
at once each one somebody opens).

## Work the bot does for the site

Adding an account means looking the Governor ID up in the game; a settings change must
reach the running bot; a reminder is saved only where its author may post; an alliance
import reads the game's data and may take minutes. The site does none of that itself. It queues a
job in Redis, and the bot, which is connected to Discord and the game anyway, does the work
through the same service code as its slash commands. The one kind that reaches the
gift-code runs (`codes.catch_up`) is taken by the worker instead ("Background work: the
worker and Redis"):

```
page  ── POST /api/servers/{id}/players ──▶  API: a job in Redis, pending   (202 + the job)
bot   ── every 1 s: SiteJobRunner.run_once ──▶  running ──▶ done (result) | failed (error, message)
page  ── GET /api/servers/{id}/jobs/{jobId} every 2 s ──▶  shows the result
```

| Piece | Where |
|---|---|
| The queue in Redis, its limits and time-outs: `SiteJobQueue` (the site adds and reads, the bot and the worker take and finish) and `SiteJobRunner` (their loop) | `services/site_jobs.py` |
| What each kind of job does in the bot | `handlers/site_jobs.py` |
| The kinds the worker takes | `handlers/gift_runs.py` |
| The bot's loop, started when it is ready and stopped first on shutdown | `main.py` (`_site_job_loop`, `_stop_site_jobs`) |
| The worker's loop | `worker.py` |

Rules:

- **A job kind is a name and one function** registered with a runner. The function gets
  the job (who asked, for which server, a JSON payload) and returns a JSON object, or
  raises `JobFailed(code, message)`. Each kind is taken by one process
  (`CONSUMERS` in `services/site_jobs.py`; the bot unless named there). The kinds:

  | Kind | Asked by | Runs | May take |
  |---|---|---|---|
  | `players.add` | Server people: **Add my ID** | `services/player_enrollment_service.py::add_players_by_id`, as the Discord button | 10 min |
  | `players.add_public` | Anyone signed in: **Add accounts** on "My accounts" (the public sign-up) | `add_players_by_id` with no server and the public rules, after the bot checks the switch and the Discord account's age again | 10 min |
  | `codes.catch_up` | The site itself, after it switched accounts on or moved them, or an owner switched the public accounts' codes back on | The worker: `catch_up_new_accounts`, the codes active now for those accounts, as after the same change in Discord | 1 min |
  | `settings.update` | Managers | `services/server_settings.py` (`plan_settings_change`, `apply_settings_change`), the rules `/settings` uses | 90 s |
  | `reminders.save` | Managers | `services/reminder_rules.py` and `EventSchedulerService`, as the `/reminders` form and its preview | 30 s |
  | `reminders.cancel` | Managers | `EventSchedulerService.cancel_event`, as **Cancel** in `/reminders`, after the same check of the manager's permissions in the reminder's channel as for a change | 30 s |
  | `alliances.list` | Managers | `GiftAlliancesMixin.look_up_alliances`: the alliance list behind the autocomplete of `/giftadmin import` | 90 s |
  | `alliances.import` | Managers | `GiftAlliancesMixin.import_alliance`, the import of `/giftadmin import` | 10 min |
  | `codes.rerun` | Managers | `GiftMembersMixin.request_rerun`: a manager's `/giftadmin redeem` with a code the bot has. The bot checks the manager and asks the worker to run the code (`gift.rerun`) | 1 min |
  | `game.refresh` | Server people, by opening a game page or a player's history whose copy is missing or old ("Game data on the site") | `handlers/game_site_jobs.py`: the calls of `/calendar`, `/kvk` and `/leaderboard` (`KingshotCalendarService`, `TransferService`, `KVKService`, `KvkDetails`, `KvkForecastService`, `LeaderboardService`, `EventBoardsService`) and `PlayerHistoryService`, saved by `services/game_snapshots.py` | 1 min |
  | `calendar_pings.save` | Managers | `services/calendar_ping_service.py` (`check_ping_settings`, `CalendarPingService.save`), as **Save** and **Turn off** in `/reminders` → Event pings | 1 min |

  The bot also queues two kinds for the worker that no page sees: `gift.check_code` (a code
  entered in Discord that the bot does not have) and `gift.rerun` ("Background work").
- **The bot checks the visitor again, live.** The API checked the role from the database;
  the job function asks Discord's own member list: someone who left the server since gets
  `not_member`, a banned account `forbidden`, and manager rights come from
  `AccessPolicy.is_guild_manager`, the check the slash commands use: a manager kind asked
  by someone who is not a manager now fails with `not_manager`. What a manager may do
  inside the server is asked live too: whether they have Manage Server (the manager
  role), and their permissions in a reminder's channel (to create, change or cancel it).
- **A manager's job is read by a manager.** `GET …/jobs/{jobId}` answers the visitor who
  asked for the job. For the manager kinds (`MANAGER_KINDS` in `services/site_jobs.py`:
  all but `players.add`, `codes.catch_up` and `game.refresh`) the visitor must also still manage the
  server, or be an owner: someone demoted since gets the 403 of the address that queued
  it, so a result with the server's settings, alliance or reminder is not read after the
  role is gone.
- **Forms are checked twice.** The API checks a settings or reminder form against what the
  bot wrote down (the server's channels and roles, its timezone) and answers a wrong field
  at once with a 422, without a job. The bot then checks the same form with the same
  functions against Discord itself, so nothing rests on the site's copy.
- **A long job says how far it is.** `alliances.import` writes the job's `progress`: the
  step, and how many members have a Governor ID. A new step is written at once, counts within
  a step at most once a second; the page reads it with the job. Progress that cannot be written
  never stops the job.
- **Limits.** One visitor may have 3 jobs waiting or running, all visitors together 20
  (`MAX_OPEN_PER_VISITOR`, `MAX_OPEN`); more are refused with 429 before anything is
  queued. The count and the addition are one Redis transaction that watches the sets it
  counts and is tried again when another post changed them, so posts sent at the same
  moment cannot each count "one place left". The bot runs 12 at a time, because most of a job
  is waiting (an import may wait 5 minutes for Governor IDs), and the worker 3. `players.add`
  takes the first 50 Governor IDs of a request (as the Discord form does) and may run
  10 minutes: lists share 25 lookups a minute. After 7 minutes it adds those looked up so far
  and says which were not checked.
- **Nothing is left hanging.** A job still `pending` 2 minutes after it was asked for
  fails with `bot_unavailable` (the bot or the worker is down or restarting); one
  `running` longer than it may (its own limit, at most 10 minutes) fails with `timeout`.
  The API applies the same rules when it reads a job, so the page is told even while no
  bot is running. A bot or worker that shuts down gives running jobs 5 seconds, then fails
  them with `bot_unavailable`.
- **A result says nothing about another server.** An account that is on another server's
  list, or on none, comes back only as `alreadyElsewhere`. A crash is reported as `error`
  with a fixed sentence, never with the bot's exception text.
- **Redis forgets finished jobs by itself**: a job's key expires 7 days after it ended (an
  open one after a day at most), so nothing has to clean up. Job ids keep growing from the
  moment the queue first ran (a Unix time), so a page never confuses a new job with one of
  the old `site_jobs` table.
- Plain database changes (switching an account on or off, removing it, the owner's move,
  the owner's cancel of any reminder) are not jobs: the API makes them directly through `PlayerRegistryService`, the service
  the bot uses, and the bot and the worker read the list from the database on every run.

**How a settings change reaches the running bot.** The bot keeps each server's settings in
memory for 5 minutes (`GuildConfigurationService`), so a row written by the site would be
ignored until that copy expired. The site therefore writes nothing itself:

1. `PATCH /api/servers/{id}/settings` checks the form against the database
   (`plan_settings_change` on `discord_channels` and `discord_roles`) and queues
   `settings.update` with the fields that were sent.
2. Within about a second the bot takes the job, checks that the visitor still manages the
   server, and plans the change again against the live server (its channels and roles now,
   the visitor's Manage Server permission now).
3. `apply_settings_change` asks the event calendar about a new kingdom, saves through
   `GuildConfigurationService.update_for_guild` (which replaces the in-memory copy and
   tells the listeners: a new manager role re-computes `discord_members.is_manager` and
   `manages_server` at once), moves the gift-code panel to a new gift-code channel
   (`handlers/gift_channel.py`) and posts today's calendar when the daily post just got its
   kingdom or channel. These are the steps of `/settings`, from the same functions.
4. The job's result carries the settings as saved; the page shows them without asking again.
5. The worker keeps its own copy of the settings for 30 seconds only
   (`SETTINGS_CACHE_SECONDS` in `worker.py`): reminders, gift-code summaries and the daily
   calendar follow a change within that time.

**One rule, two callers.** What the site can now do was moved out of the Discord handlers
so that both use it: `services/server_settings.py` (what a setting may be, who changes the
manager role, the kingdom check, the calendar post), `services/reminder_rules.py` (the
time in the server's timezone, message and repeat limits, what the author and the bot may
do in the channel), and Discord-free methods on the gift-code handler for the alliance
list, the import and the re-run. The handlers kept their embeds and buttons and call the
same functions; a rule changed there changes for the site too.

A new feature of this kind is a job kind in `handlers/site_jobs.py` and an address under
`/api/servers/{id}` with the role check that is already there.

## Background work: the worker and Redis

Until 2026-12-09 the bot process also ran every loop of the bot's background work. That
work now runs in a process of its own, the worker (`worker.py`, the compose service
`worker`, same image), so a bot restart or a busy gateway does not stop a gift-code run,
and the site, the bot and the worker meet in one place: this project's Redis.

| Work | Runs in |
|---|---|
| Slash commands, buttons, forms, translation and chat; the members and roles pass and the pictures; the site's jobs that need the gateway (all kinds but `codes.catch_up`) | The bot (`main.py`), the only gateway connection |
| Gift-code polling and redemption runs; a code entered in Discord (the test redemption); a code run again; the active codes for accounts added just now; reminders; the daily calendar post; the update news after a deploy; the alliances' in-game notices (`handlers/alliance_notices.py`); the KvK news (`handlers/kvk_posts.py`); the gift-code proxy list; the KvK details of the servers' kingdoms (`services/kvk_tracker.py`) | The worker (`worker.py`) |
| The site and its API | `web` |

**How they talk.** Only through Redis; neither calls the other.

- The site queues jobs (`SiteJobQueue.enqueue`); each kind goes to the list of the process
  that takes it (`ds:jobs:queue:bot`, `ds:jobs:queue:worker`).
- The bot asks the worker what touches the gift-code runs (`RemoteGiftRuns` in
  `handlers/gift_runs.py`): `gift.check_code` for a code entered in Discord, `gift.rerun`
  for a known code run again, `codes.catch_up` after accounts were added or switched on in
  Discord. It queues the job (`SiteJobQueue.call`: not counted against anyone's limit)
  and waits for the answer: up to 110 s for a check (up to three test redemptions, each
  waiting its turn at the gift-code server), 30 s for a re-run, 8 s for a catch-up. The
  embeds and buttons stay the bot's, built from the answer as before. A catch-up waits 30
  minutes for a worker to take it, so accounts added while the worker restarts still get
  today's codes; the others fail after 2 minutes and the member is told to try again.
- The worker writes what its loops are doing to `ds:worker:status` every 20 s (it expires
  after 75 s); `/status` in Discord reads it (`handlers/worker_status.py`), so a stopped
  worker shows its loops as stopped.

**Why the gift-code runs move whole, not just their loop.** A run keeps state in memory
between polls (the job running for each code, the codes to run once more, the servers that
asked for a re-run, the summaries to edit), and every request to the game's gift-code
server goes through one 2.1-second pace. Both only work in one process, so everything that
touches a run is the worker's and the bot asks for it.

**Discord without a gateway.** The worker posts with the bot's token over Discord's HTTP
API (`RestDiscord` in `services/discord_rest.py`, discord.py's own client, which keeps to
Discord's rate limits). A second gateway connection with the same token would get every
event twice. The handlers ask a bot for servers, channels, roles and the bot's own
permissions; `RestDiscord` answers from a picture of every server read over HTTP when the
worker starts and every 10 minutes after. A channel made since the last picture is still
found when a reminder or summary asks for it by id.

**One runner per loop.** The bot no longer starts these loops at all. The worker runs them
only while it holds the Redis lease `ds:lease:worker`: a key with the worker's own token
that expires 60 s after its last renewal and is renewed every 15 s
(`services/leases.py`). A second worker (a second container, an old one still stopping)
waits for it, trying every 5 s. A worker that loses the lease (another holder, or no
renewal for the whole 60 s because Redis was away) stops at once with exit code 1, and
Docker starts it again to wait. A worker that stops normally gives the lease up, so the
next one starts at once. The database stays the source of truth for everything that
resumes (pending codes, each account's result, when a reminder or the daily calendar was
last posted, which update news was told, which alliance notice and which KvK news were posted), so a new worker continues where the last one
stopped, as a restarted bot did.

**Why a thin queue on redis-py, not a task library.** The site's job contract is specific
(per-visitor and global limits checked in the same transaction as the addition, pickup and
running deadlines the API applies when it reads, progress, a manager check on read), and
arq, saq and taskiq, all maintained with releases in 2026, would each have been a second
job model to wrap, while the long-lived loops need a lease rather than scheduled ticks. So
`services/site_jobs.py` is about 550 lines, docstrings included, over the asyncio client
of the `redis` package (8.2; new dependency, with `fakeredis` for the tests, which never
use a real server).

**This project's Redis.** The compose service `redis` (`redis:8.2-alpine`) publishes no
port: only this project's containers reach it, as `redis://redis:6379/0`. The Pi already
runs another project's Redis on `127.0.0.1:6379`; it is never used, and `REDIS_URL` has no
default so nothing falls back to it. Persistence is the append-only file, written every
second, without snapshots: a job queued or finished just before Redis restarts is still
there after it, which a page following that job notices, and the data is a few kilobytes.
`maxmemory` is 48 MB with `noeviction` (the container may use 64 MB): a full Redis refuses
new jobs instead of silently dropping ones a page is waiting for.

What is in it, all under `ds:`: the jobs (`ds:jobs:job:{id}`, a hash), the two lists of
waiting jobs, the sets the limits count, the lease and the worker's report. Nothing in it
is needed to rebuild anything: losing it loses the jobs open at that moment (their pages
then get 404 and ask again) and nothing else.

## Game data on the site

The **Calendar**, **KvK** and **Rankings** pages of a server (`web/src/pages/Calendar.tsx`,
`Kvk.tsx`, `Leaderboard.tsx`; any member) show what `/calendar`, `/kvk` and `/leaderboard`
show in Discord, for the server's kingdom from `/settings`. The site still never asks the
game:

- The bot saves each copy as JSON in `game_data_snapshots` (`services/game_snapshots.py`),
  one row per key: `calendar:<kingdom>`, `kvk:<kingdom>`, `kvk-compare:<kingdom>:<opponent>`,
  `leaderboard:<board>:<kingdom>`, `event-boards:<kingdom>`, `player-history:<Governor ID>`.
- `GET …/calendar` (and the others) answers with the copy there is. When there is none, or
  it is older than its time (calendar 10 minutes, KvK and a comparison 30, a ranking an hour,
  the rankings of events 3 hours, a player's history a day), the API queues a `game.refresh` job and answers `refreshing: true`;
  the page shows the old copy meanwhile and asks again every 3 seconds, for a minute at most.
  While a job for the same copy is open, no second one is queued, so many visitors cost one
  request to the game.
- A failed fetch is saved too (`error`: `unavailable`, `not_tracked`, `empty`) and keeps the
  last good copy. A fetch that takes longer than 50 seconds is such a failure. For 60 seconds after a failure the API serves that answer without asking
  the bot again, so a source that is down is not hammered.
- The bot's job checks the visitor again (still a member of the server) and that the
  kingdom is the server's own (`other_kingdom`); only a comparison may be with any other
  kingdom. A player's history has no kingdom: the API and the bot each check that the account
  is on this server's list (`not_on_list`).
- A copy that nobody asked for in 7 days is deleted when the bot saves another. Copies of the
  rankings that are gone since 2026-12-23 (of all kingdoms, and Alliance Kills) are never
  served again.
- These jobs count against a visitor's 3 open jobs and the 20 in all; when one is refused
  the answer carries `error: "busy"` and the page offers to try again. When the job queue
  (Redis) cannot be reached at all, the answer carries `error: "queue_down"` instead
  (until 2026-12-13 it was `busy` too, which blamed other people's requests for an outage):
  the copy there is still served, and the page says the bot cannot be asked right now and
  how old the copy it shows is ("Showing the copy saved …").
- Days on the Calendar page are game days (from 00:00 UTC); times are on the server's clock.
  One line under the title names the kingdom, the clock and the start of the game day, with a
  link to Event pings for managers. An agenda hour that falls on another day of
  the server's clock than its game day shows that weekday; the KvK and transfer times name
  the zone and add the visitor's own time (`zoneLabel`, `yourTime`, `sameClockDay` in
  `web/src/format.ts`).
  The page is one timeline with no tabs: the KvK and the transfer ahead; under the transfer,
  also while it runs, the kingdoms of the group, the power limit and the kingdom's place in the
  group ([Transfers](game-data-api.md#transfers)), which travel in the `calendar:<kingdom>`
  copy; **On now**, the
  running events ending soonest first, each with the time left (a countdown that moves every
  half minute), how far it has gone and a *Last day* or *Started today* mark (the heading
  counts how many end today), then the packs on sale;
  **Coming up**, each game day to the end of next week with the events that start on it and
  its packs on one line. Hours are written only for an event that does not run reset to reset.
  The names of the categories are in `web/src/pages/calendarTime.ts`, shared with Event pings.
- Each event on the Calendar page shows its artwork on a tile in its category color: the
  same `images/events/<event id>.png` the bot draws on its cards, built into the site as
  static files (`web/src/eventArt.tsx`, `import.meta.glob`; the Dockerfile copies
  `images/events` into the site's build stage, and `vite.config.ts` lets the development
  server read it). An event without bundled artwork gets its first letter instead. A tile's
  class names all start with `event-art`: a bare `alliance` also matched the rows of the
  alliance picker and pushed the picture off its tile (a test keeps it so). The
  Reminders page uses the same pictures: beside each event and Bear Trap under Event pings,
  and in the reminders list for a calendar ping (a reminder's `events`:
  `art`, `title`, `category`, from the ping's stored details or, for an older ping, from its
  event ids).
- The Rankings page is one list: the first three large (by type size, no boxes) and named in
  full, with the alliance tag above the name, then the rest as rows with the alliance tag apart from the name, a quiet bar for the size of the
  score (wide screens) and how far each is behind the one above (not for Town Center levels,
  which are steps, not amounts). The visitor's own accounts are marked "you" and a line above
  the list says where the best one stands: on players' rankings the page asks
  `…/players?mine=true&limit=200` and matches by Governor ID, so an account renamed in the game
  is still found. A copy saved before Governor IDs were kept in it is matched by name, among the
  accounts of the server's kingdom. A player whose name the game does not give is "No name".
  "Updated … ago" is the age of the numbers, not of the copy: Jeabslist reads a ranking once a
  day at most. Alliance Power has no such time, so there it is the copy's.
  Board names and score words are translated in the page; the trials' and towers' names stay
  as the game writes them. Scores use the page's number format (`3 019` in Ukrainian,
  `3,019` in English), the same as every other number of the site.
- Above the rankings its list has the **events** that run now or ended lately
  (`services/event_boards_service.py`; `?event=<event id>-<start>` in the address, so a link means
  one run of the event). One copy holds them all. Whether an event still runs is worked out in the
  page from its end. "Final results" is said only when the ranking was read after the end; before
  that the page says when it was read. Where the game ranks several kingdoms together, only the
  kingdom's own players are listed, with places counted among themselves, and the page says so. The
  score of the 200th place is shown where it is known. Event names stay in English.

**KvK details.** The `kvk:<kingdom>` copy also carries `details`: the newest KvK the worker kept
for the kingdom from Jeabslist or, for a kingdom the worker does not follow yet, what the API
answers now. It holds the sides, the stage times, the preparation points by day and each
preparation day's top, the first ten of each side with their Governor IDs (tops kept before
2026-12-23 may lack names and IDs). Who attacks is known only when the preparation is over. History
rows carry `prepPoints` and `opponentPrepPoints` where known. What is asked and when:
[KvK details](game-data-api.md#kvk-details).

**The next KvK.** The same copy carries `forecast`: the expected draw, start of the preparation and
battle, the range of kingdoms the opponent comes from and the five closest in strength. The page
shows it as a "Next KvK" block above the last match while the draw is ahead and no KvK is drawn or
running. The browser checks both, so an older copy is safe. Chances are not shown, because even
the best is about 2% ([The next KvK](game-data-api.md#the-next-kvk)).

The KvK page leads with a "This KvK" / "Next KvK" / "Last KvK" scoreboard: the server's
kingdom on the left, the opponent on the right, and between them the preparation score while it
runs (and who is ahead), "Battle" during the castle battle until its winner is known, then the
outcome. The block stays up to 21 days after the event; after that, or without details, the
newest kingshot.net history row takes its place ("This KvK" while that row has no castle winner
and its battle day is not over). The phase is computed in the browser from the stage times, so a
copy up to 30 minutes old still shows the right one; times are on the server's clock. Under it the
preparation days are a table on the same grid: our points, the day with won, lost or level (the
day still running says ahead or behind), their points, and a bar for each side; the total is a
row above them once the preparation is over. Then a day's top: the first 10 players of each
kingdom, switched by day, beside the match only on a wide page. When the API has no castle
winner yet, kingshot.net's row of the same KvK gives it. Then the record over every KvK (castle
results as a row of marks, the win counts, the history table, whose date column is the battle
day) and the comparison with another kingdom. The castle-battle marks can be tapped (not only
hovered) to name the battle.

**A player over time.** The drawer of a player has a section "Power, kills and KvK" with a **Show
history** button (`web/src/pages/PlayerHistory.tsx`): the power and kills of the last 90 days as two
small charts, how much each changed in about a month, and the points and the place in the last five
KvK preparations. It is a button because most drawers are opened for the codes switch, and each
history costs two requests and one of the visitor's three open jobs. The section is in a server's
list; in "My accounts" and the owners' list only when the visitor can open the account's own
server. The copy (`player-history:<Governor ID>`) is one for all servers. A KvK is named by its
battle day and opponent, as on the KvK page, not by a number. What the numbers are and are not:
[A player over time](game-data-api.md#a-player-over-time).

**The comparison has the four rows of the bot's card**: castle battles, preparation, castles
captured and castles defended. The kingdom with the larger share won is marked; a tie or an unknown
number marks neither. There is no count of categories led: most of the eight that
`services/kvk_service.py` scores are the same castle battles counted again. The kingdom's current
or last KvK opponent is offered as a one-tap comparison.

**Event pings** have one place on the site: the Reminders page of a server (managers),
section `id="event-pings"`; `…/reminders#event-pings` scrolls to it (decided with the owner
on 2026-12-13: the Calendar page had a second copy of the form, and managers looked for the
pings with the reminders). The Calendar page keeps only a small link there, for managers;
the calendar-channel hint on the Settings page links there too. In Discord they are under
`/reminders` → **Event pings**; see
[event calendar](event-calendar.md#event-pings). The pings are reminders: they are in the
reminders list with `fromCalendar: true` and can be cancelled one by one there; editing one
answers `409 calendar_ping`. So the pings to come are only in that list: the form has none of its own.

## Gift-code results on the site

Since 2026-12-13 the site counts gift-code results as the bot's result card does (decided
with the owner that day). Before, it counted attempts and showed "already redeemed" as a
failure, so a code that every account already had looked like a code that failed for
everyone, and a retried account counted twice.

- **Three outcomes** (`outcome_of` in `api/schemas.py`): `ok` (redeemed), `already` (the
  game says the account had the code: `ALREADY_REDEEMED`, `ALREADY_REDEEMED_BY_API`) and
  `failed`. "Already had it" / "Вже мав" is a neutral outcome of its own: never counted or
  coloured as a failure, and a success rate ("have it", "Have the reward") counts it with
  the redeemed, because the account has the reward.
- **Per account, not per attempt.** Every count of results (a code's row, a day of the
  chart, the 30-day totals, an account's or a person's codes) counts each account once per
  code, with the best outcome of its attempts (ok, then already, then failed). A code's
  `attempts` still counts every attempt, retries and re-runs included. A day of the chart
  counts an account on the UTC day of its last attempt at that code in the window. The
  reasons of a code's failures count the accounts that never got it, by the reason of their
  last failed attempt. The redemption log stays a log: one row per attempt, each with its
  `outcome`.
- **Reasons in plain words.** The page names every error code the bot logs and groups it as
  the bot does (`ERROR_NOTES` in `web/src/format.ts`): already had it, an account problem
  (wrong ID or kingdom), not eligible (level or spend), the code no longer works, temporary
  (the bot tries again), other. Each group says what to do. The game's own answer is shown
  only under a failure the site has no words for.
- **Codes the game refused for everyone** (decided with the owner on 2026-12-13). A code
  without an expiry date used to look valid forever. When a run or a member's code check
  meets a global refusal (`GIFT_CODE_EXPIRED`, `GIFT_CODE_NOT_FOUND`,
  `GIFT_CODE_CLAIM_LIMIT_REACHED`, `GLOBAL_CODE_ERROR_CODES` in
  `services/gift_redemption_service.py`), the bot marks the code
  `gift_codes.auto_redeem_status = 'rejected'` (`GiftCodeRepository.mark_rejected`; a mark
  that fails is logged and never stops the run). The run that found out ends by marking the
  code completed, which keeps `rejected`. The site shows such a code as "No longer valid" /
  "Більше не діє" with the game's answer (`CodeDetail.rejectedReason`), leaves it out of
  `codesActive`, and offers no re-run (`RerunState.canRerun` is false). Reopening it for new
  accounts, or a manager's `/giftadmin redeem` with it in Discord, asks the game once more,
  and a refusal marks it again. A member who enters it in Discord is told it no longer
  works. An unknown expiry is written "not stated" / "не вказано" (it used to read as "no
  expiry").
- **Where it shows.** The Codes page's column is "Have the reward": accounts that redeemed
  it or already had it, out of all tried, with a three-part bar; the code's drawer gives the
  results per account, says the attempts apart, groups the reasons and links to the
  visitor's own accounts in the log (`redemptions?code=X&mine=1`). The Players list has a
  "Last code" column (the best outcome of the last code tried, the code under it). A
  player's drawer says "N redeemed, N already had it, N failed", per code. The server
  overview's rates are "have it" and its 30-day text counts one result per account and
  code; the owners' overview and a person's drawer count the same way.
- **The redemption log's filters.** The code field takes any part of a code in any letter
  case and suggests known codes (the API resolves the text against `gift_codes` first, then
  filters the log by those exact codes, so the index still serves it); the result filter
  has redeemed, already had it and failed; the reason filter applies only to failures and
  is cleared for the other two; `mine=1` keeps the visitor's own accounts; an empty result
  names the filters that are on. Times are on the visitor's clock, said in the column's
  header.

## The pages: navigation, forms and jobs

Added on 2026-12-13 with the UI/UX overhaul.

- **Moving between pages.** A new page opens at the top; Back and Forward return to where
  the visitor was. A drawer, a filter or another page of results keeps the position of the
  page it belongs to (the scroll keys are kept in `sessionStorage`,
  `kingshot-web-scroll-keys`). The next page of a list is a history entry, so Back returns
  to the previous page of results; a changed filter replaces the entry. The pager under a
  list (Players, the redemption log) brings the top of the list back into view once the
  next page is shown, after the router has put back the saved position. Whatever is
  scrolled to or takes focus stops clear of what is stuck at the top and the foot of the window
  (scroll margins from `--sticky-height`, `--tabs-height` and `--bottom-bar-space`; not
  `scroll-padding` on `html`, which makes the browser scroll when the bar's own buttons take
  focus). On a page change, focus moves to the page's heading. The first Tab stop of every page
  is **Skip the menu**, which goes to that heading; the bar comes before the menu.
- **Unsaved changes.** A page that holds unsaved changes calls `useUnsavedChanges(dirty)`
  (`web/src/unsaved.ts`). One router blocker, mounted once at the root, then asks before
  moving to another page or another server (the router allows one active blocker, so pages
  only mark themselves); switching the language (a reload), signing out and closing or
  reloading the tab ask too. Moving inside the same page (a drawer, a filter) does not ask.
  The settings form, the event pings form and a reminder draft use it. The settings fields
  are locked while the bot saves, so a change typed meanwhile cannot be lost.
- **Tab titles** name the page: "Players · Kingdom 812 · FKA", with a player's or code's
  name in front while its drawer is open (`web/src/pageTitle.ts`).
- **Jobs outlive their page.** An addition and an alliance look-up or import are kept in
  the tab's `sessionStorage` (`kingshot-web-jobs`, per signed-in visitor, up to the 7 days
  the API keeps a job). `JobsProvider` (`web/src/jobs.tsx`) follows them on any page; when
  the page that started one is closed, a toast with **Details** reports the end. The add
  dialog and the import say that the window can be closed meanwhile. A reload keeps them
  too. A reminder's job is not kept: its answer is waited for in the open form.
- **When something fails, the page says what.** A 503 is the database, or the bot's job
  queue when its `code` is `queue_unavailable` (also for a change); a 502 or 504 is the site
  restarting or unreachable; a 500 or anything else is a fault of the site. A read that
  failed for want of a connection tries once more by itself when the connection is back. A
  session that ends while the page is open (signed out in another tab, or run out) brings
  the sign-in page with "Your session has ended…", not a row of failed requests.
- **A list stays when its reload fails.** A read that fails for a moment (no connection, 429,
  5xx) keeps the answer already on screen and a toast says that it may be old, at most once
  a minute (`outdated` in `web/src/api.ts`); a refusal (403, 404) still replaces it. Forms
  take only an answer that has just come: an old one kept in memory would put another
  manager's changes back on Save.
- **A page that breaks** shows "This page could not be shown" with a reload button and the
  menu stays (`PageBoundary` in `web/src/components/Broken.tsx`). After a deploy the files of
  the version on screen are gone: opening a page not loaded yet then reloads the site once.
- **A search box follows its address** (`useAddressText`): Back or a link of the menu
  changes the box too. A page past the end of a list (its last rows were removed) moves to
  the last page there is.
- **The sign-in page** says what the bot does and asks for a Governor ID once. It does not say
  whether a server is needed: before the sign-in it cannot know whether the public sign-up is
  open, and a refused sign-in explains it. Someone in no server with the bot can check again,
  add the bot to a server, or open "My accounts" when the sign-up is open or they already have
  accounts.
- **Theme.** Picking the system's theme forgets the stored choice, so the page follows the
  system again. `public/theme.js` applies a stored theme before the first paint; it is a
  file, not an inline script, because of the Content-Security-Policy.
- **Phones, tablets, laptops** have a part of their own below ("On every screen").
- **The look.** Amber is for the main action and the current place; a main button that can't
  be pressed yet is grey, not dimmed amber. A button that removes something is red in its
  words and edge on a page, where it only opens a question, and filled red in the dialog
  that asks. A switch that is on is
  ice-blue. Notes come in a few kinds of boxed callout. Empty and failed game data use one
  block (`GameUnavailable`). An address with nothing behind it (`missing` of `useApi`, a 404)
  says so without "Try again", which only a failed load offers. `/kit` shows all of these in their states.

What the pages do since that day, briefly:

- **"My accounts".** A member of a server adds from their server first (decided with the
  owner on 2026-12-13, so a member's accounts belong to their server and get its codes
  first): the main button is **Add to {server}**, which opens that server's
  `players?add=1`. **Add without a server** is a second button, shown only while the public
  sign-up is open, with one line of its conditions (codes come after every server's
  accounts, Town Center 10+, a Discord account 30+ days old). People in no server keep the
  public dialog as before. When the sign-up refuses, the dialog says the same Governor ID
  can be added from their server's players.
- **Adding accounts.** The field is "Governor ID (player ID)". A leading `ID:` is dropped
  from pasted text, and words that are not IDs are named under the field and skipped. With
  no room left (the person's or the server's) there is no form: one sentence says how many
  accounts to remove and links to them. The bot adds 50 at a time; the rest can be sent
  right after. The add button is hidden when the visitor's own limit or the server's list is
  full, or when only managers add accounts: the page says why and links a member to "My
  accounts". The answer is one list, what needs doing first, under a title that counts
  ("2 of 7 accounts added"); more than 12 accounts in one answer are a count that opens.
- **Alliance import.** The dialog opens with the alliances of the server's own kingdom,
  asked for once by itself and not again after a failure; "Another kingdom" asks for a
  number. Only an alliance visible in the list can be imported; a whole tag of three
  characters, as typed, or an alliance ID that is not in the list can be asked for (tags are
  case-sensitive). The button names the alliance. Members without a Governor ID yet are told as
  a count, with the advice to import again in a few minutes.
- **The Players list.** Columns: Name, Codes, Last code, Kingdom, Town Center, then the
  rest; a member's view of a server has no "Updated". The Codes tag reads "Paused" for a
  public account while the owners pause the public accounts' codes. A sort "Lowest Town
  Center first" (`sort=castle`) helps clean up, and the limit notice links to it for
  managers. The selection bar can select every account the search found, paging through
  it, up to 500 (one change takes at most 500).
- **Removing.** Removing an account of the public sign-up while it is closed warns that it
  cannot be added back and offers "Switch codes off instead"; removing the last account of
  someone in no server adds that they could not sign in again.
- **A player's drawer** has the ID under the name, then the codes switch, the facts,
  **Move** and **Remove**, the history behind its button, and the latest redemptions (owners also
  see the UID when one is stored; accounts added since 2026-12-23 have none). It says where the
  account belongs ("no server": its codes come after every server's accounts), and "Showing the
  latest 60" when the list is full. Owners get **Move to a server**; the move dialog names each
  server's kingdom.
- **A server's overview.** While the visitor has added nothing there, **Add my account**
  (members) or **Add accounts** (managers) is at the top. Managers see one sentence that names
  what the bot has nowhere to post (gift codes, the calendar; from `ServerOverview.setup`, which
  also says whether the kingdom is set, but the game pages ask for the kingdom themselves) with
  a link to Settings.
- **Owners.** Turning "Open to new accounts" off asks first. A reminder row of the owners'
  list opens on its server's Reminders page; Cancel there asks in a dialog. The server
  drawer links to that server's Settings, Reminders and Players and names its manager role
  and chat languages (`GuildDetail.languages`).
- **Settings.** The time zone is picked from the list or typed: a city, a zone's name or an
  offset, by the rules of `/settings`. The API checks it on Save, and one it does not know is
  marked at the field. The list leaves out the tz database's fixed offsets, because its
  `Etc/GMT+2` is two hours behind UTC. **Use my time zone** and common zones take one tap. A
  translation language has its own name and the name in the reader's language. The
  calendar-channel hint links to the event pings.
- **Reminders.** A closed reminder dialog keeps its draft until Cancel or a save. The form
  has two steps: **Next** shows what the bot will post, whom it will mention and what it
  will leave out, then **Create** or **Save**. Times are on the server's clock with its
  zone, and the visitor's own time stands beside them only when it differs; a past time is
  refused at once. A refusal stands at its field, or above the buttons when it belongs to
  none. **Mention** starts on Nobody for a new reminder and keeps whom a saved one mentions until
  another choice is made. The channel of a saved reminder can't be changed. A reminder is Scheduled, Error (it
  will be tried again), Sent, Not sent or Cancelled. The line above the list has the server's time, with links to change the zone and to
  the event pings.
- **Event pings.** The form goes from where and when, to the events under their categories
  (a picked one is on ice, with a count of the picks), to the Bear Traps; each part says on
  the left what it is about, as the settings do. The save bar stays at the foot of the window while
  something is not saved, and **Discard changes** puts the saved pings back. Save is enabled
  only for a change and reads "Turn the pings on" while
  they are off; **Turn off**, beside the "on" mark at the top, asks first, and the picks stay in the form. A channel or role
  deleted in Discord is shown as deleted and must be replaced before saving. Bear Trap times are
  checked while typing (`HH:MM`, or `YYYY-MM-DD HH:MM` within 60 days, game time UTC) and
  shown on the server's clock in the line under it; a time the API refuses is shown under its own trap (the
  `422 invalid_bear_trap` names it in `trap`, and in `reason` whether it can't be read,
  `format`, or is more than 60 days away, `too_far`).
- **Codes, log, calendar.** "Valid until" and "Found" on the Codes page are on the visitor's
  clock and say so; the server-clock pages (calendar, KvK, reminders, event pings) name the
  server's zone. Category and status colours of the calendar match the bot's cards
  (alliance tiles are blue).

### On every screen

Since 2026-12-23 the site is laid out for the room it has, not one layout squeezed.

- **A phone (up to 640px)** has tabs at the foot of the screen, under the thumb: the four
  sections used most and **More**, which opens a sheet with the other sections, the visitor's
  name and role, the theme, the language and **Sign out** (`components/PhoneTabs.tsx`; a
  section becomes a tab through `tab` in `Shell.tsx`). Sign out stands beside the name, not at
  the bottom, where a second tap on More would press it. The bar keeps the server and the search.
  Someone in no server has one section, so no tabs.
- **A tablet and a small laptop (up to 1023px)** have the sections as a strip under the bar,
  which fades at an edge with more to scroll to. Wider windows have the menu at the side. Above
  about 1720px the page stops growing.
- **Lists.** `Table` draws a table on a wide window and a list on a phone, from the same rows:
  each page says with `entry` what one row is there (picture, title, what is under it, what
  stands at the end). Sorting and "select all" move above the list ("Select mine" where the
  visitor may change only some of the rows). A code's results are in
  words there ("78 have it, 8 don't"), because the bar has no room to explain its colours.
- **Columns give way.** A table never needs sideways scrolling: a column marked `gives` is left
  out when the table does not fit, the highest number first (`components/roomFor.ts` measures
  the columns once and then follows the width, also beside an open drawer). So what such a
  column says must also be in the row's drawer.
- **Filters** (`components/Filters.tsx`) stand beside the search, and on a phone behind one
  button that says how many are on.
- **Touch.** Buttons and fields are 44px high (small ones 40px) where the pointer is a finger,
  36px and 30px for a mouse: `--control` and `--control-small`. A sortable column shows its
  arrow where there is no mouse to hover with.
- **The on-screen keyboard** covers a page without changing the window's height. `main.tsx`
  tells while it is open and how much is left (`data-keyboard`, `--visible-height`,
  `--visible-top` on `html`), and dialogs and the search fit into that, so a form's button
  stays above the keyboard. Android's browsers shrink the page themselves
  (`interactive-widget` in `index.html`).
- **Over the page.** Below 1280px an open drawer dims the list and makes everything behind it
  inert; a press beside it closes it. The page under a drawer or a dialog does not scroll.
  Toasts rise above whatever is stuck to the foot of the window, and inside a dialog they
  stand under its buttons.

### Overview

Both overviews (`pages/home.tsx` holds what they share) answer first what people open the site
for. On the left the codes that work now (up to four, then how many more there are; an older code
that still works comes before a newer one that is over, `_recent_codes` in `api/queries.py`),
large, copied with a press, with their end and how many of the accounts shown have each; on the
right the kingdom's day (the next KvK step, what starts within a day, what ends soonest, from
the saved calendar, left out without one) and the accounts as a short list of counts. The codes of the last 30 days, day by day, come last. On a
phone it is one column in that order. Counts that say nothing are not shown: accounts without
codes only when there are some, places on the list only when 50 or fewer are left. An owner's
overview has the bot's counts, the commands and the public sign-up instead of the kingdom's day.

## The site and the bot in two languages

**The site** is in English unless the browser lists Ukrainian among its preferred
languages (decided with the owner on 2026-12-13: a Ukrainian visitor should not have to find
the switch first). Any `uk*` entry of `navigator.languages`
counts, not only the first. A choice made with the switch is stored and wins. Russian is
not mapped to Ukrainian: the site is written in English and Ukrainian only.

**The bot** answers one person in their Discord client's language (decided with the owner
on 2026-12-13): Ukrainian when `interaction.locale` is Ukrainian, English otherwise
(`handlers/i18n.py`, `tr`). That covers private (ephemeral) replies, forms, `/help`,
error and permission messages, `/status`, the private `/gift` panel and "My accounts", the add and
code replies and what **Translate** says. What the bot posts in a channel by itself (the gift-code
panel and posts, the daily calendar, event pings, KvK news, alliance notices, the welcome) is in the
server's language: Ukrainian when its chat languages include Ukrainian and not English, English
otherwise (`post_locale` in `services/translation_languages.py`). Public answers to a command and the
picture cards stay English. Bot news is
translated into the server's chat languages by its own path; a Ukrainian note names a button in
Ukrainian with the English name after it (`UKRAINIAN_NAMES` in `handlers/update_news_handler.py`). A
message posted once cannot follow each reader's language, and the cards are drawn for
English text. Command and option **names** stay English (people type them, and `/help`
and the site name them); their descriptions and choices are given to Discord in Ukrainian
by `BotTranslator`, registered with `tree.set_translator` before the commands are synced,
and the **Translate** context menu appears as «Перекласти».

**One glossary** for the site and the bot (decided with the owner on 2026-12-13):

| English | Українська | Note |
|---|---|---|
| Governor ID | ID правителя | The add form says once "(also called player ID)" |
| Town Center | Ратуша | The level. KvK's castle battle stays a castle |
| Codes on / Codes off | Коди увімк. / Коди вимк. | Whether an account gets gift codes; the buttons "Switch codes on/off" |
| Already had it | Вже мав | A neutral result, never a failure |
| Redeemed | Активовано | The bot redeemed it for the account |
| Failed | Не вдалося | The account did not get it |
| Expired | Прострочений | A code past its date |
| No longer valid | Більше не діє | A code the game refuses for everyone |
| not stated | не вказано | An unknown expiry |
| gift-code panel | панель подарункових кодів | The `/gift` panel, also when posted |
| no server | без сервера | An account added without a server, through the public sign-up |
| bot news | новини бота | What is new in the bot; the files and the code still say "update news" |
| manager role | роль менеджера | The role that may manage the bot in a server |
| time zone | часовий пояс | Two words in English |
| Other | Інше | The event category `SPECIAL` |
| bot owners | власники бота | `ADMIN_USER_IDS`; the site's owners |
| Transfer Score | очки переселення | The ranking, and the place in the transfer group |
| Leading kingdom | провідне королівство (Leading) | Of a transfer group; the game's own word stays in brackets |

`tests/test_i18n.py` fails when a name the bot no longer uses returns to `handlers/`
(`RETIRED_NAMES`).

The "FKA" brand is not renamed (decided 2026-12-13).

## Layout

| File | Role |
|---|---|
| `api/app.py` | The application (`create_app`): sessions, sign-in addresses, the rate limit, security headers and caching, error answers, the built site |
| `api/routes/` | The addresses, one module per area: `servers.py` (`/api/me`, overview, search, jobs, settings, the owner's lists, the dashboard), `signup.py` (the public sign-up), `players.py` (with alliance import), `pictures.py`, `codes.py` (codes, redemptions, re-runs), `game.py` (calendar, KvK, rankings), `calendar_pings.py`, `reminders.py` |
| `api/deps.py` | Who is asking: `signed_in`, `owner_only`, `in_server`, `managers_only`, a router for each group of addresses (any visitor, a server's people, a server's managers, owners, the home dashboard) and the `View` each reads with |
| `api/reads.py`, `api/jobs.py`, `api/game_data.py` | Shared by the routes: one read against the database (`read`) and paging; handing a job to the bot and the answers about it; game data served from the bot's copies |
| `api/auth.py` | Sign-in with Discord, the session cookie, who is an owner |
| `api/access.py` | A visitor's servers and role in each, read from `discord_members`, and whose pictures they may have (both kept in memory for 30 s); `View`, which says what one read may return |
| `api/queries.py` | Every database read, as SQLAlchemy expressions; each takes a `View` |
| `api/actions.py` | What a visitor can change, through the bot's own repositories and services; queues jobs |
| `api/schemas.py` | Request and response shapes (Pydantic); camelCase on the wire |
| `api/images.py` | Serves pictures from the folder the bot fills (read-only) |
| `services/server_roles.py` | The roles, `is_server_manager` and `may_manage_account`: one rule for the bot and the site |
| `services/discord_directory_service.py` | The bot's side of "the bot writes, the site reads": servers, channels, roles, members, avatars |
| `services/site_jobs.py`, `handlers/site_jobs.py` | The job queue in Redis and what the bot does for each kind of job |
| `worker.py`, `handlers/gift_runs.py`, `handlers/worker_status.py` | The worker, the gift-code jobs it takes, its report for `/status` |
| `services/leases.py`, `services/discord_rest.py` | The Redis connection and the worker's lease; Discord over HTTP for the worker |
| `services/player_enrollment_service.py` | Adding accounts by Governor ID, for the Discord button and the site's job |
| `services/server_settings.py` | Changing a server's settings: one set of rules for `/settings` and the site |
| `services/reminder_rules.py` | What a reminder may be and who may save it where: for `/reminders` and the site |
| `services/game_snapshots.py`, `handlers/game_site_jobs.py` | Copies of game data for the site, and the `game.refresh` and `calendar_pings.save` jobs |
| `services/kvk_tracker.py`, `services/kvk_forecast_service.py`, `services/transfer_service.py`, `services/player_history_service.py` | What Jeabslist adds to those copies: the details of a KvK, the next one, the transfer group, a player over time ([game-data-api.md](game-data-api.md)) |
| `services/calendar_ping_service.py`, `handlers/calendar_pings.py` | Event pings: the rules and the feeder of the reminder scheduler; the Discord panel |
| `web/src/game.tsx` | The game pages' shared part: asking again while the bot fetches, the status line, the empty states (`GameUnavailable`, the one block for missing game data) |
| `web/src/pages/PlayerHistory.tsx` | The history section of a player's drawer |
| `web/src/types.ts` | The same shapes for the page; change both files together |
| `web/src/i18n.ts` | The two languages of the page: which one is active (the stored choice, else the browser's languages), `t(en, uk)`, the switch |
| `web/src/main.tsx` | The data router (`createBrowserRouter`, one `*` route around `App`'s `<Routes>`), `ScrollRestoration` and the unsaved-changes guard |
| `web/src/unsaved.ts` | `useUnsavedChanges(dirty)`: asking before unsaved changes are thrown away |
| `web/src/pageTitle.ts` | `usePageTitle(title)`: the tab's title, "Section · Server · FKA" |
| `web/src/jobs.tsx` | The jobs' texts, and `JobsProvider`: add and import jobs kept in the tab and followed on any page |
| `web/src/format.ts`, `web/src/components/domain.tsx` | Shared helpers: the redemption outcome tag (`ResultTag`), the bot's error codes in plain words grouped by what to do (`ERROR_NOTES`), a code's state ("No longer valid", expiry "not stated"), a reminder's state (`ReminderWords`), the limit of one person (`ownLimitText`), the game's own answer (`gameAnswer`, `GameAnswer`), clocks (`zoneLabel`, `yourTime`, `sameClockDay`) |
| `handlers/i18n.py` | The bot's two languages: `tr(interaction, en, uk)` for what one person sees, and `BotTranslator`, the Ukrainian command descriptions |
| `web/src/` | Pages, components, styles; `components/SignIn.tsx` is the page before sign-in |

Decisions worth knowing:

- **The server is in the address.** Everything about one server lives under
  `/api/servers/{id}/…`, and one dependency (`in_server` in `api/deps.py`) checks the visitor's membership
  and role before any route runs. The manager addresses add `managers_only` on top of it. The addresses without a server are the owner's
  (`/api/players`, `/api/users`, …) or the visitor's own (`/api/me/…`).
- **A read cannot leave its scope by mistake.** Every query that touches the gift-code
  list or the redemption log takes a `View` (`api/access.py`): the server, or "only what
  this visitor added", plus the role. `View` refuses to be built without a scope unless
  the visitor is an owner, and the queries add the scope themselves (`_in_view`,
  `_redemptions_in`), so a new route cannot forget it. Objects named by id (an account, a
  job, a reminder) are looked up *inside* the scope: one of another server is simply not
  found. A reminder is the server's when it records that server, or, for one made before
  reminders recorded it, when its channel is the server's (`_reminder_of`).
- **A form names only its own server's things.** A channel or role id in a settings or
  reminder form is accepted only when it is among that server's own rows, first in the
  API and again in the bot; an edit takes the reminder's channel from the stored reminder,
  never from the form.
- **Columns a role is not told are never selected**: the queries put `NULL` in their place
  (who added an account for a member; who asked for a redemption for anyone but an owner),
  instead of filtering the answer afterwards. The page hides what the server would
  refuse, but the server decides.
- **Not a member looks like no such server.** A server the visitor is not in, a server the
  bot is not in and an id that is no server at all get the same 404, for reads and for
  changes, so the site does not tell which servers the bot is in.
- **Who may change an account is the bot's rule**, `may_manage_account`: whoever added it,
  a manager of the server it belongs to, an owner. A bulk change is checked and made in
  one transaction, account by account.
- **Limits are the bot's.** An addition runs in the bot, which applies the personal limit
  (`MAX_SELF_REGISTERED_PLAYERS`) and the server's (`MAX_PLAYERS_PER_SERVER`) exactly as
  for **Add my ID**. The site reads the same two variables only to show them and to check
  the owner's move against the server's limit.
- **"My accounts" is a view of its own** (`/api/me/players`), not part of a server: the
  personal limit counts everything a person added, whichever server, and an account
  without a server would otherwise be invisible to the member who added it.
- **Pictures are not under a server.** A row carries one address for its picture
  (`/api/players/{id}/photo`, `/api/users/{id}/avatar`, `/api/servers/{id}/icon`), and the
  API decides from the visitor's servers whether they may have it. The alternative, a
  picture address per server, would make the same account's photo three addresses and
  three cached copies.
- **Queries are portable.** They run on CockroachDB in production and on SQLite in tests,
  so moments like "seven days ago" are computed in Python and the day of a timestamp goes
  through the small `utc_day` construct in `api/queries.py`.
- **Ids are strings in JSON.** Discord ids and CockroachDB row ids are 64-bit and do not fit
  a JavaScript number.
- **One session per read**, opened inside the route (`read` in `api/reads.py`), not as a FastAPI dependency:
  a 404 raised while a dependency session is open would be logged as a database error.
- **Both languages of a text are written where it is used**: `t("Players", "Гравці")`, and
  `plural(n, ["player", "players"], ["гравець", "гравці", "гравців"])` for counts. There
  are no key files to keep in step, and TypeScript refuses a text with one language
  missing. The language is read once when the page loads and switching it reloads the
  page, so texts in constants (table columns, menu sections) need no special handling.
  Dates and numbers follow the language (`en-GB` or `uk-UA`). The bot writes its texts the
  same way (`tr(interaction, "English", "Українська")`, "The site and the bot in two
  languages").
- **A data router, for two things only it offers** (decided with the owner on 2026-12-13):
  `useBlocker`, to ask before unsaved changes are thrown away, and `ScrollRestoration`. The
  site's routes did not move: `createBrowserRouter` has one route, `*`, whose element is
  `App` with its `<Routes>` tree as before, so a new page is still a `<Route>` there.
- **Changes call the bot's code** (`PlayerRegistryService`, `EventSchedulerService.cancel_event`),
  so "switched off", "removed" and "cancelled" mean the same on the site and in Discord.
  The bot reads players and reminders from the database on every pass, so such a change
  needs no restart and no job.

## Speed and caching

The database (CockroachDB Cloud) is about 40 ms from the Pi for every read, and a new
connection to it costs about a second (TLS and sign-in, measured on 2026-12-11); that, not
Python, decides how fast a page answers. What keeps it short:

- **Connections stay open.** The site, the bot and the worker touch every idle pooled
  connection with `SELECT 1` every 2 minutes (`DatabaseManager.start_keep_warm`,
  `KEEP_WARM_SECONDS`), well inside the 350 s after which the cloud's load balancer drops an
  idle one, and replace a connection only after an hour (`KEPT_WARM_RECYCLE_SECONDS`;
  before, every 5 minutes, and the next command or page paid the second). Scripts and
  migrations keep the old 5 minutes.
- **Reads at once.** A page's independent reads run in parallel, each on a connection of its
  own (`queries.together`; the API sets `DatabaseManager.parallel_reads` and a read pool of
  `READ_POOL_SIZE` = 12, enough for the largest page: a read past the pool opens a new
  connection and waits that second). The owner's overview went from about 560 ms to one round trip of
  its slowest read; a server's detail page from about 520 ms likewise. A page that reads
  something first gives that connection back before it asks for more
  (`queries.together` commits): holding it, 17 log pages filtered by a code at once
  waited for each other for 30 s and stopped every other page. The owner's overview is
  also kept for 30 s (`OVERVIEW_SECONDS`), until somebody changes something. In tests (one SQLite
  session, no `parallel_reads`) the same reads run one after another.
- **Counting only what is shown.** The overviews show six codes and six people, a code's
  page one code, a person's page one person: their redemption, account and translation
  counts are taken only over those rows (`queries._code_select(codes=...)`,
  `_user_select(users=...)`), not over all of `gift_code_redemptions` and then joined. Only
  the lists of all codes and of everyone count everything. The owner's count of redemptions
  joins the accounts only when it searches by a player's name.
- **Indexes of `gift_code_redemptions`** (the largest table, written on every redemption run):
  `(player_id, created_at)` gives an account's redemptions newest first straight from the
  index; the single-column indexes on `player_id` and `gift_code` were dropped, as that one
  and `(gift_code, success, error_code, player_id)` answer every lookup they did (migration
  `20261212120000`).
- **Fewer round trips per page.** `/api/me`, asked for by every page, reads the visitor's
  servers, picture, sign-up switches and account count at once; so do event pings (with the
  calendar copy), the public sign-up page and the list of pictures a visitor may load. A
  player's photo check is one read when the photo is queued or fresh already, a write only
  when it is not.
- **Answers kept in memory** (`api/cache.py`, one process serves the site): a server's
  kingdom and time zone for 30 seconds (`GAME_FACTS_SECONDS` in `api/game_data.py`; a settings job the page sees
  finish forgets them at once, a `/settings` change in Discord shows within the 30 seconds),
  and a copy of game data while it is fresh, at most 60 seconds (`SNAPSHOT_SECONDS`). An old
  copy is never kept, so a page waiting for the bot's new one reads the database on every
  poll. Requests for the same key at the same moment share one read. A visitor's servers
  and roles are kept for 30 seconds as before (`api/access.py`).
- **Compression.** Answers over 1,000 bytes leave the process gzipped (`GZipMiddleware`,
  level 6; pictures and fonts are left alone): the tunnel carries them to Cloudflare over the
  home connection, and Cloudflare re-encodes them for the browser.
- **Browser and Cloudflare caches.** Hashed files under `/assets/` are `public, max-age=31536000,
  immutable` (Cloudflare serves them from its cache). Pictures are `private, max-age=2592000,
  immutable` (their address changes with them). The page itself (`index.html`, the favicon)
  is `no-cache`: it holds no data, so the browser keeps it and the back button may restore
  the page, but asks for it on every visit. Every API answer stays `no-store`.
- **The page's code.** React and the router are a file of their own (`react-*.js`, Vite's
  `codeSplitting` group): it changes only on an upgrade, so browsers and Cloudflare keep it
  across deploys. A server's overview (and the owners' one) comes with the site; every other
  page is a file of its own, fetched when opened, and fetched ahead in idle time once the
  visitor is signed in (managers' pages only for someone who manages a server, owners' pages
  only for an owner). The first
  visit downloads about 50 KB of the site's own code instead of 470 KB.
- **On the page.** `useApi` (`web/src/api.ts`) shows an answer younger than 15 seconds
  without asking again (moving between pages and back), and parts of a page that ask for
  the same address at once share one request. `reload()`, a change (`send`) and a finished
  job always ask anew.

- **The process loads only what it uses.** `services/__init__.py` and `handlers/__init__.py`
  import nothing, so `api.app` no longer loads the chat models' SDKs (anthropic, openai),
  the chat bot and every other service with them: on the Pi the API starts in 2.3 s instead
  of 4.8 s and holds about 99 MB instead of 150 MB before its first request, in a container
  limited to 256 MB. `tests/test_import_weight.py` keeps it so. The image also carries the
  project's code compiled (`compileall` in the `Dockerfile`), which saves each container
  about 0.4 s of every start.

In the bot, `KVKService` keeps a kingdom's KvK history from kingshot.net for 10 minutes
(`MATCHES_CACHE_SECONDS`, successful answers only): `/kvk`, a comparison and the site's
refresh of the same kingdom ask kingshot.net once.

The bot pays the same 40 ms for every round trip, and a transaction is at least three
(`BEGIN`, the statement, `COMMIT`). What it saves since 2026-12-14:

- **Server settings on a cache miss.** Every chat message reads its server's settings
  (`GuildConfigurationService`, kept 5 minutes), twice at once: the translation gate and
  the chat gate. A miss used to run two read-or-create transactions side by side, six round
  trips on two connections. Now callers that miss together share one load
  (`_loading`, keyed by server and settings generation, so a caller that comes after a
  change never gets a load that began before it), and the load is one `SELECT` in the
  autocommit read pool (`DatabaseManager.read_session`, tried once more on a dead
  connection). Only a server with no row yet gets a write transaction to create it.
  `list_all` reads in the same pool. The bot's read pool opens its first connection at
  start (the settings read below) and keep-warm holds it open, so a message does not pay
  the second a new connection costs; two servers missing at the very same moment can still
  open a second one, once.
- **Start.** discord.py makes every server available (`on_guild_available`) before
  `on_ready`, whose directory loop begins with a full pass (`sync_all`): each server was
  saved twice. `on_guild_available` now saves only once the loop is running. The carry-over
  from the old Translator role (`adopt_translator_roles`) reads all servers' settings in
  one query first, which fills the cache, instead of one transaction per server.
- **Command usage counters.** A flush (every 5 minutes) was a `SELECT` and then an
  `INSERT` or `UPDATE` per (day, server, command). It is now one
  `INSERT … ON CONFLICT (usage_date, guild_id, command_name) DO UPDATE SET uses = uses +
  excluded.uses` per 500 counters (`CommandUsageRepository.add`, PostgreSQL's `insert`,
  which CockroachDB's dialect compiles; SQLite's in the tests).
- **Avatars.** The full pass writes a batch of changed avatars as one executemany, which
  asyncpg sends in one go, instead of one `UPDATE` per user. `on_user_update` is one
  `UPDATE` whose row count says whether the user is known (and gets a picture file), not a
  second session to look the user up. An executemany's row count is not reported by
  asyncpg, so only the single update relies on it.

## Sign-in and roles

1. The page before sign-in links to `/auth/login`. The API sends the visitor to Discord
   (OAuth2 authorization-code flow, scope `identify`) and sets a short-lived cookie that
   remembers the random `state` and the page to return to.
2. Discord sends the visitor back to `/auth/callback`. The API checks `state` against the
   cookie, exchanges the code for a token, asks Discord who this is (id and names), revokes
   the token and keeps nothing else from Discord.
3. The API checks, in its own database, that the visitor is an owner, is in at least one
   server the bot is in (`discord_members`, written by the bot), or may use the public
   sign-up: it is open, or they added an account before. Anyone else is sent back with
   `signup_closed`. Discord is not asked for the visitor's servers: the scope stays
   `identify`.
4. The API makes sure the visitor has a row in `users` (id, user name, display name),
   because accounts they add will point at it. Someone the bot has met keeps the row the
   bot wrote.
5. The API sets its own session cookie: a signed token (HS256) with the Discord id and name,
   valid for `WEB_SESSION_DAYS` (30 by default). `POST /auth/logout` removes it.

Nothing about roles or servers is stored in the session. On every request:

- the visitor is an **owner** when their Discord id is in `ADMIN_USER_ID` /
  `ADMIN_USER_IDS` (changing that list takes effect after a restart of the `web` service,
  without anyone signing in again);
- their servers and role in each are read from `discord_members` and
  `discord_guilds.bot_present`, and kept in memory for 30 seconds (`ROLE_CACHE_SECONDS` in
  `api/access.py`) because one page makes several requests. So someone who left a server,
  or lost the manager role, loses that access on the site within 30 seconds of the bot
  seeing it, without signing out;
- accounts in the bot's `BANNED_PLAYERS` cannot sign in, and a session they already hold
  stops working.

A visitor who still holds a session but is in no server any more stays signed in and sees
no server: `/api/me` answers with an empty `servers`. While the public sign-up is open, or
when they added an account, the home page is "My accounts"; otherwise the page says they
are in no server.

When sign-in fails, the visitor returns to `/?signin=<code>` and the page explains it:
`unavailable` (not configured), `expired` (took over ten minutes), `mismatch` (the answer
came to another browser), `declined`, `discord` (Discord did not confirm), `signup_closed` (the
account is in no server with the bot and the public sign-up is closed; until 2026-12-11
this was `no_server`, and until 2026-12-06 `unknown`), `refused` (banned), `busy` (the
database did not answer the check).

## Security

- Without a valid session every `/api` address that exists answers 401 (`/api/dashboard`
  takes a token instead, see "The home dashboard"). An owner's address
  answers 403 to anyone else. A server's address answers 404 to anyone who is not in that server.
  Only `/healthz` (says `ok`), the sign-in addresses and the built page (which holds no
  data) are open.
- **Rows:** what a visitor can read or change is decided by the server in the address and
  their role there, in `api/access.py` and `api/queries.py` ("Layout"). An account, code
  result, redemption or job of another server is not found, whether asked for in a list,
  by id or in a bulk change. `tests/test_api_servers.py` holds these rules.
- **Columns:** Discord ids, names and avatars of other people reach a manager only for
  those who added an account in their server; a member gets none. The translation log
  contains message text written by members, and the users list every Discord account the
  bot has met: both are the owner's, and neither may move to an address a manager or
  member can read, or to a page that is open without sign-in.
- With `WEB_DISCORD_CLIENT_ID`, `WEB_DISCORD_CLIENT_SECRET` or `WEB_PUBLIC_URL` unset nobody
  can sign in and no session is accepted, so a container started before sign-in is
  configured exposes nothing.
- Sessions are signed with a key derived from the client secret, so the site keeps one
  secret. Replacing the client secret in Discord and on the server signs everyone out; a
  single session cannot be revoked before it expires (what it may do still follows the
  roles of the moment).
- Cookies are `HttpOnly`, `Secure`, `SameSite=Lax` and carry the `__Host-` prefix. A request
  that changes something (any method but GET/HEAD/OPTIONS) must also carry an `Origin`
  equal to the site's own address, or it is refused with 403: another site cannot make a
  visitor's browser act.
- After sign-in the visitor lands only on a path of this site (`_local_path`), never on an
  address taken from the link.
- The process signs in to the database with the bot's own login. Reads are SELECTs in
  `api/queries.py`. The writes are in `api/actions.py` (jobs go to Redis, not the database):
  switching, removing and moving accounts (each logged with the visitor's id and name),
  an owner's cancel of a reminder, the `users` row at sign-in, and the
  photo-check request (it only sets `registered_players.avatar_wanted_at`). Settings and
  reminders (a manager's cancel included) are saved by the bot, never by the site's
  process.
- The site's container still has no bot token and no API key: what needs Discord or the
  game is a job the bot runs. A job's payload is data (Governor IDs, the visitor's name,
  the fields of a settings or reminder form, a kingdom and an alliance, a code), never
  code or an address, and the bot checks the visitor's membership and role again before
  it acts. The payload and the result stay in Redis until the job's key expires, 7 days
  after it finished. Redis publishes no port and has no password: only this project's
  containers reach it.
- A manager's addresses answer a member with 403 and everyone outside the server with 404.
  A reminder, channel or role of another server is not found or not accepted, for an
  owner's request through a server's address as well. `tests/test_api_manager.py` holds
  these rules.
- A request body may be at most 64 KB (`MAX_BODY_BYTES` in `api/app.py`), counted as it
  arrives, so nobody can fill the container's memory, signed in or not.
- Request bodies are validated (`api/schemas.py`): at most 500 Governor IDs in a change,
  each 1–32 characters; a reminder message of at most 4,000 characters (the rule itself,
  1,900, is the bot's); anything else is a 422.
- Responses carry a strict Content-Security-Policy, `X-Frame-Options: DENY` and
  `no-store`, except what holds no visitor's data (see "Speed and caching"). Fonts are bundled
  and pictures go through the API (see "Names and pictures"), so the page makes no
  third-party requests; Vite must not inline fonts as `data:` URLs (`assetsInlineLimit: 0`),
  or the policy blocks them.
- Each visitor (a signed-in account, or else the address Cloudflare names in
  `CF-Connecting-IP`) may make 60 requests at once and 2 a second after that to `/api` and
  `/auth` (`RateLimiter` in `api/app.py`, in memory). More answer 429 with `Retry-After`.
  Pictures are not counted: a page asks for dozens and the browser caches them. Lists go
  no deeper than `offset` 10,000; past that, a filter narrows them. Jobs have their own
  limits ("Work the bot does for the site").
- Over HTTPS every response carries `Strict-Transport-Security: max-age=31536000`.
- In `compose.yaml` the port is published on `127.0.0.1` only: the tunnel connects on the
  machine itself, nothing on the network can. The container gets only `.env.web` (the
  database URL and the site's settings, never the bot's token or API keys), runs with a
  read-only file system, no Linux capabilities and `no-new-privileges`.
- Reads go through `DatabaseManager.read_session`: a separate pool in autocommit, so a
  read is one round trip to the database, tried once more if its connection was dead
  (`read_with_retry` in `db/session.py`, for every read of the API).

### The home dashboard

The Pi's Homepage (its own compose project, not in this repository) shows the bot's totals.
It reads `GET /api/dashboard` with `Authorization: Bearer <WEB_DASHBOARD_TOKEN>`; the answer
is `{totals: Totals, commands: CommandUse[], recentCodes: CodeRow[]}`, the same numbers as
the owners' overview (the five codes found last, the five commands used most in 30 days).

- **No person is in it.** No user, player, server or reminder row, so what a home network
  may see without signing in stays numbers and the game's public codes. Keep it so: the
  dashboard itself has no sign-in.
- **Not from the internet.** A request with Cloudflare's headers is refused even with the
  right token, and every refusal is the ordinary `401 {"error": "Sign in first"}`.
- **A network of its own** (`kingshot-dashboard` in `compose.yaml`) joins the two containers.
  The port stays on `127.0.0.1`, and Homepage does not reach the project's Redis. Homepage
  needs this network to exist, so start `web` before it on a new machine.
- **Kept for 5 minutes** (`DASHBOARD_SECONDS`): one set of reads for every open tab.

### Settings

| Variable | Meaning |
|---|---|
| `COCKROACHDB_URL` | The bot's database (same variable as the bot) |
| `WEB_DISCORD_CLIENT_ID` | Client ID of the Discord application (Developer Portal → OAuth2); the bot's own application works |
| `WEB_DISCORD_CLIENT_SECRET` | Its Client Secret. A secret: it also signs the sessions |
| `WEB_PUBLIC_URL` | The site's address, `https://kingshot.anyoneclown.com`. The application's OAuth2 redirects must list `<address>/auth/callback` |
| `ADMIN_USER_ID`, `ADMIN_USER_IDS` | The bot owners (same variables as the bot): they are the site's owners |
| `BANNED_PLAYERS` | Optional, the bot's banned Discord accounts: they cannot sign in |
| `MAX_SELF_REGISTERED_PLAYERS`, `MAX_PLAYERS_PER_SERVER` | Optional (3 and 500, the bot's defaults): the gift-code list's limits. The bot enforces them when an account is added; the site shows them and checks the owner's move against the second. Give the site the bot's values when the bot's are not the defaults |
| `PUBLIC_SIGNUP_MAX_ACCOUNTS`, `PUBLIC_SIGNUP_MIN_ACCOUNT_DAYS`, `PUBLIC_SIGNUP_MIN_CASTLE_LEVEL` | Optional (3, 30, 10): the public sign-up's rules ("Public sign-up"). The bot reads them too; give both the same values |
| `WEB_SESSION_DAYS` | Optional, 30 by default |
| `WEB_DASHBOARD_TOKEN` | Optional, a secret of at least 32 characters: what the home dashboard sends to read `GET /api/dashboard`. Unset or shorter: the address answers 401 to everyone |
| `WEB_DEV_USER_ID` | Development only, see below |
| `PICTURES_DIR` | Optional: the picture folder, `pictures` by default (`/app/pictures` in the container, the `pictures` volume) |
| `REDIS_URL` | This project's Redis, where the jobs are queued. `compose.yaml` sets it for the container (`redis://redis:6379/0`); without it every address that queues a job answers `503` with `code: "queue_unavailable"`, and the rest of the site works |

## Run locally

Two processes: the API on port 8100 and, while working on the page, Vite on 5173, which
proxies `/api` and `/auth` to it. The proxy's target is `http://127.0.0.1:8100` unless
`KINGSHOT_API_URL` names another one (`web/vite.config.ts`), for example a second API on
another port.

```bash
WEB_DEV_USER_ID=1 ADMIN_USER_IDS=1 uv run uvicorn api.app:create_app --factory --port 8100
```

```bash
npm install --prefix web && npm run dev --prefix web
```

The jobs need a Redis of this project's own and `REDIS_URL` naming it, for the API, the
bot and the worker alike (never the other project's Redis on port 6379):

```bash
docker run -d --name ds-translator-redis -p 127.0.0.1:6390:6379 redis:8.2-alpine
export REDIS_URL=redis://127.0.0.1:6390/0
```

Without it the site still reads everything and every job address answers 503. The bot and
the worker refuse to start without `REDIS_URL`; the worker runs with
`uv run python worker.py`.

The API reads `COCKROACHDB_URL` from `.env`. `WEB_DEV_USER_ID` signs that Discord id in
without Discord, and only when all of these hold: Discord sign-in is not configured, the
request comes from this machine's own address, it is addressed to `localhost`, and it
carries no Cloudflare headers. Never set it on the server. With the command above the
development user is an owner. To see the site as a member or manager, set
`WEB_DEV_USER_ID` to a Discord id that `discord_members` has in some server and leave it
out of `ADMIN_USER_IDS`; an id that is in no server sees no servers. Against the
production database the buttons change real data, and an addition is run by the real bot.

To try the real sign-in locally, set the three `WEB_DISCORD_*` / `WEB_PUBLIC_URL` settings
with `WEB_PUBLIC_URL=http://localhost:8100` and add `http://localhost:8100/auth/callback`
to the application's redirects.

After `npm run build --prefix web` the API serves the built site itself at
`http://localhost:8100`, as it does in the container.

Under `npm run dev` the page has a component gallery at `/kit` (`web/src/pages/Kit.tsx`):
every building block of the pages in its states, for work on the design. It is for
development only and is not in the production build. The site uses one typeface, Ysabeau
Office (`@fontsource-variable/ysabeau-office`), for headings and text alike: headings differ
by weight only. It replaced the Cormorant and Onest pair in December 2026; its x-height is
about 0.41 of the size, so body text is 16px. The font is bundled with the site
("Security": the page makes no third-party requests). Snow falls only on the sign-in page;
the menu, the narrow-screen bar and the legal pages keep still stars and the keep.

Data lies on the page itself: tables, the overview's figures, the chart and the settings
have no box around them, only rules. Edges and a surface of their own are kept for what
floats over the page (the drawer, dialogs, menus, toasts, the selection bar); the CSS
variable `--ground` is what a sticky table cell paints, the page or that surface. A state
(`Tag` in `web/src/components/bits.tsx`) is a word with a shape before it, so it does not
depend on colour: a dot when it works, a ring when it is off, a triangle while under way,
a cross when it failed. Discord roles a reminder calls are drawn as Discord draws a
mention (`Mention`). Empty and failed places say so where the content would be, with the
way on, without an icon.

| Task | Command |
|---|---|
| API tests | `uv run pytest tests/test_api.py tests/test_api_auth.py tests/test_api_pictures.py tests/test_api_servers.py tests/test_api_manager.py tests/test_site_jobs.py tests/test_site_manager_jobs.py tests/test_server_settings.py tests/test_server_membership.py tests/test_api_game_data.py tests/test_game_site_jobs.py tests/test_api_redemption_outcomes.py` |
| The bot's two languages | `uv run pytest tests/test_i18n.py tests/test_help_ui.py` |
| Worker, lease and Redis jobs | `uv run pytest tests/test_worker.py tests/test_site_jobs.py tests/test_drop_site_jobs_migration.py` |
| Type-check and build the site | `npm run build --prefix web` |
| The site's pages over a made-up API (`web/tests`, Vitest and jsdom; CI runs them) | `npm test --prefix web` |
| Build the image (bot + site) | `docker compose build web` |

## Deploy

The `web` service in `compose.yaml` runs the API from the bot's image on the Raspberry Pi.
To update only the site, without restarting the bot:

```bash
git pull --ff-only && docker compose up -d --build web
```

A release that changes what the bot writes for the site (a migration, the members and
roles, a new kind of job) goes in this order: the migration, then the bot, then the site.
The site's tables come from two migrations: `20261206180000` (members, roles, jobs,
`bot_can_post`) and `20261206190000` (`site_jobs.progress`,
`discord_members.manages_server`, and the table `gift_code_reruns`: when each server's
manager last ran a code again); each adds only what is missing and backfills nothing.
`manages_server` is false for everyone until the bot's first pass after that migration,
so until then the site refuses a manager's change of the manager role (owners are not
affected, and `/settings` in Discord asks Discord itself).
The bot fills `discord_members`, `discord_roles` and `discord_channels.bot_can_post` in
the pass it makes when it is ready (seconds for a few servers); a site started before that
pass lets only owners in, and shows them servers without members. A site that is newer
than the bot queues jobs the bot does not know: they fail with `unknown_kind`, or with
`bot_unavailable` when the old bot has no job loop at all.

**The release that adds the worker and Redis (2026-12-09)** goes out with one
`git pull --ff-only && docker compose up -d --build`; compose starts things in the order
that matters:

1. `redis` starts and must answer `PING` (healthy) before anything that uses it.
2. `migrate` applies `20261209120000`, which drops the table `site_jobs` (the jobs are in
   Redis now; the downgrade makes the empty table again). From here until the bot and the
   site are replaced, the old bot logs a failed job poll every few seconds and the old
   site answers a job request with 503: seconds, and nothing is lost but jobs open at
   that moment (their pages get 404 and ask again).
3. The new bot replaces the old one. It never starts the background loops, so from the
   moment the old bot stopped nothing posts reminders or redeems codes until step 4.
4. The worker starts after the bot (`depends_on` the bot started), takes the lease and
   starts the loops; it continues from the database where the old bot stopped.
5. The site is replaced; it reads `REDIS_URL` from `compose.yaml`, so `.env.web` needs no
   change.

After it, `docker compose ps` shows five services (`migrate` exited) and `/status` in
Discord shows the reminders, the gift-code polling and the daily calendar as running
(read from the worker). A later release that changes only the worker:
`docker compose up -d --build worker`; the old worker gives the lease up when it stops
and the new one takes it at once.

How a request gets there:

1. `kingshot.anyoneclown.com` is a proxied DNS name that points at the Cloudflare Tunnel
   `raspberry-pi`.
2. `cloudflared` on the Pi (its own compose project in `~/cloudflared`, not part of this
   repository) holds an outbound connection to Cloudflare and passes requests for that
   hostname to `http://localhost:8100`. The hostname-to-port rule lives in the tunnel's
   configuration in Cloudflare.
3. The `web` container publishes 8100 on `127.0.0.1` only.

Settings on the Pi: the `web` service reads `.env.web` alone (`.env.web.example` lists what
goes there), so the bot's token and API keys never reach the site's container. Compose
refuses to start the service without the file. Made once from the bot's files, the client
secret never passes through anyone's hands:

```bash
grep -hE '^(COCKROACHDB_URL|WEB_[A-Z_]+|ADMIN_USER_IDS?|BANNED_PLAYERS|MAX_SELF_REGISTERED_PLAYERS|MAX_PLAYERS_PER_SERVER|LOG_LEVEL)=' .env .env.local > .env.web
```

A change to the database URL, the bot owners, the banned list or the two list limits then
goes into both files.
Until the three sign-in settings are set the site shows the sign-in page and answers
"sign-in is not configured".

Logs: the container sets `BOT_INSTANCE=web`, so `create_app` calls the bot's
`setup_logging` and writes `/app/logs/web.log` (10 MB × 6 files) to the `web-logs`
volume, the one place the read-only container may write; it survives redeploys, unlike
`docker logs`. Uvicorn's own lines, the traceback of a server error included, go to the
same file. Uvicorn's access log stays off: the site logs one line per change (any method
but GET/HEAD/OPTIONS), per `429`, per answer of 500 or more and per request slower than
2 s (`Site POST /api/... -> 202 in 85 ms (user <id>)`, WARNING for failures and slow
ones). The query string is never logged. Without `BOT_INSTANCE` (tests, a local run) the
log goes to the console only.

```bash
docker compose exec -T web tail -n 200 /app/logs/web.log
```

The worker writes `/app/logs/worker.log` in the `worker-logs` volume (the same rotation);
it names the lease's holder when it has to wait and every job it takes:

```bash
docker compose exec -T worker tail -n 200 /app/logs/worker.log
docker compose exec -T redis redis-cli get ds:lease:worker
```

A schema change in `db/models.py` that renames or drops a column the site reads fails
`tests/test_api.py` or `tests/test_api_servers.py`; fix `api/queries.py`, `api/schemas.py`,
`web/src/types.ts` and [web-api.md](web-api.md) together.

## Known limitations

- Settings, creating, editing and cancelling reminders, the alliance import and the code
  re-run need the bot: while it is down they fail after 2 minutes with `bot_unavailable`.
  Reading them works without it, and so does an owner's cancel in the global view.
- **A manager sees reminders of channels they may not see in Discord.** The list and the
  detail (`GET …/reminders`, `GET …/reminders/{id}`) show every channel's reminders of
  the server to every manager of the bot there: channel name, text, time and pings,
  including channels Discord hides from that manager (a private staff channel, when the
  manager role is given to someone outside it). This is a decision, not an oversight: the
  site reads what the bot wrote down and does not know a member's permissions per channel,
  and the server's admins chose who manages the bot. What such a manager cannot do is
  act there: creating, changing and cancelling ask the bot for their permissions in that
  channel and fail with `cannot_post`.
- The settings page offers the channels and roles the bot wrote down; a channel made
  seconds ago may be missing until the bot has recorded it, and one deleted seconds ago is
  refused by the bot (`unknown_channel` in the result) though the page still offered it.
- `canChangeManagerRole` follows `discord_members.manages_server`, which is false for
  everyone until the bot's first pass after migration `20261206190000`. Until then the
  site refuses a manager's change of the manager role (not an owner's).
- The site's reminder form picks one role; the one in Discord up to five. A reminder with several
  keeps them when it is edited on the site. Reminders cannot be created in threads from the site.
- Choosing or changing the gift-code channel on the site posts or moves the gift-code panel.
  Posting it again after somebody deleted it stays in Discord (**Post the gift-code panel** in
  `/settings` → **Channels**), and so does handing the bot a new gift code (`/giftadmin redeem`).
- When a server's next re-run is allowed is read from `gift_code_reruns`, which the bot
  writes from this release on. A re-run made in the hour before the release is known
  only to the old bot's memory, so right after the deploy the page may offer a run the
  hour has not passed for; the bot then allows it too (its memory was lost in the restart).
  Rows older than 14 days are deleted by the bot's daily maintenance.
- The hour is per server, so a code can be run again once an hour by each server. Whether
  a code is being redeemed right now (`status: "pending"`, `canRerun: false`, a job result
  `running`) is one state for all servers, as on the Codes page: a manager can see that
  the code is running, not who started it or for whom.
- An account is "already listed" by its Governor ID. (It was also found by its game uid, but
  since 2026-12-23 no source gives the bot one.) Adding or importing it from another server
  reports it as `alreadyElsewhere` and changes nothing of the row: no name, kingdom or Town Center
  level is refreshed and it is not switched on. Only who may manage the row (an owner,
  who added it, a manager of its server) refreshes it by adding it again.
- After a failed write of members or roles the bot saves the server again within about
  6 minutes at the latest (three tries); if the database is away for longer than that,
  what the site reads of that server can be stale until the next full pass (6 hours) or
  the next event that saves the whole server.
- A job's progress is written only by the alliance import.
- Members do not see reminders on the site (in Discord they see a channel's with
  `/reminders`), nor the event pings' settings (in Discord they see them read-only under
  `/reminders` → Event pings).
- Game pages show copies: up to 10 minutes old for the calendar, 30 for KvK, an hour for a
  ranking (whose numbers may themselves be a day old), 3 for the rankings of events, a day for a player's history, and older
  while the source is down. A first visit waits for the bot (seconds;
  the page gives up after a minute and offers to try again).
- An event ping cannot be edited, only cancelled, in Discord and on the site. Two roles with the
  same name are ambiguous for the pings. Events kingshot.net does not publish cannot be
  pinged.
- A member's or manager's access follows the bot's picture of Discord. Until the bot has
  run once with migration `20261206180000` and finished its first pass, `discord_members`
  is empty and only owners can sign in. While the bot is down, joins, leaves and role
  changes are not seen; the pass on its next start catches up.
- A role or membership change reaches the site up to 30 seconds after the bot saw it (the
  in-memory role cache), and owners follow `ADMIN_USER_IDS` only after a restart.
- A server whose member list the bot does not hold completely (Discord has not sent it
  yet) keeps members who left until the next pass with the full list.
- Accounts with no server are visible only to owners and to whoever added them. Until an
  owner moves them, a server whose accounts were all added before servers were recorded
  looks empty on the site, and gets no code summaries in Discord.
- A redemption is shown in the server its account belongs to *now*: the log follows an
  account that an owner moves, and redemptions of accounts since removed from the list
  are in the owner's log only.
- Adding accounts needs the bot: while it is down, an addition fails after 2 minutes with
  `bot_unavailable`. Switching and removing work without it.
- The public sign-up keeps out throwaway Discord accounts and new game accounts, not a
  determined person: someone with several old Discord accounts can add 3 game accounts
  with each. "Open to new accounts" stops new ones, and "Redeem codes" pauses all of them;
  an owner removes chosen ones from the filter "Public sign-up" of Players.
- The Town Center level is checked once, when the account is added. An account whose level
  the game did not give is taken.
- The API's first check of a form uses the bot's last picture of the server and the
  bot's second one uses Discord: a form the API accepted can still come back from the bot
  with a problem, and the page must show both.
- The job limits live in Redis and the rate limit in the site's process; both are small
  on purpose. The 20 open jobs are shared by all servers, so many people adding at once
  wait for each other.
- The site reads `MAX_SELF_REGISTERED_PLAYERS` and `MAX_PLAYERS_PER_SERVER` from its own
  settings. If they differ from the bot's, the page shows the wrong limit (the bot's still
  holds for additions).
- An owner the bot shares no server with is recorded in `users` under the name they
  signed in with.
- The rate limit lives in the process: a restart forgets it.
- Nothing is open without sign-in.
- A session cannot be revoked on its own; see "Security".
- Players with the game's own portrait have no picture (see "Names and pictures").
- A server the bot was in only before names were saved, and that has no settings, is shown
  by id until it is seen again.
- The page starts in Ukrainian only for a browser that lists Ukrainian; a browser set to
  Russian alone gets English. Texts that come from the data (reminder messages, the game's
  answers, error messages stored by the bot, a job's `message`) are shown as stored.
- Charts and "30 days" windows use UTC days. A day of the chart counts an account on the
  day of its last attempt at a code, so an account retried the next day moves to that day.
  The Codes page and the redemption log are on the visitor's clock, the game pages and
  reminders on the server's; each page says which.
- Offset paging on the redemptions log; fine at the current size (tens of thousands of rows).
- **The worker sees Discord through a picture** taken every 10 minutes: a role or
  permission changed since may be seen late when it decides whether it may post in a
  channel. A channel it does not know yet is still found by id.
- **While the worker is down** (a restart takes seconds; a crash is restarted by Docker)
  no reminder, gift code or daily calendar is posted; they resume from the database when it
  is back, as after a bot restart. A code entered in Discord meanwhile gets "Could Not
  Check the Code", and `/status` shows the loops stopped.
- **While Redis is down** the site's job addresses answer 503 (`queue_unavailable`) and
  reading works; the bot keeps its gateway work and logs failed job polls; the worker
  keeps its loops for up to a minute, then stops and waits for the lease when Redis is
  back, so a long outage stops the background work too.
- The calendar post made right after a settings change is still the bot's, and the daily
  post is the worker's. `calendar_last_posted_on` keeps them from posting twice, except
  if both decide in the same second, which needs a settings change at the minute of the
  daily post.
- An entered code waits for the worker's answer in the bot for up to 110 s; Discord's
  interaction stays deferred meanwhile, as it did while the bot tested the code itself.

From the UI/UX overhaul (2026-12-13):

- **Codes refused before 2026-12-13 are not backfilled.** They are marked `rejected` the
  next time a run or a member's check meets the refusal; until then one without an expiry
  still reads as valid. Only the game's three global refusals mark a code; a code that
  simply stops being listed by the source is not marked.
- A manager can still run a rejected code again in Discord (`/giftadmin redeem`), and a
  direct `POST …/codes/{code}/rerun` is not refused: the game is asked once more. The site
  itself offers no button for it.
- A gift-code panel posted by an older bot keeps its **Web site** link until somebody presses
  one of its other buttons: the bot then edits it into today's panel, which has no link.
- Public picture cards (rankings, KvK, the calendar) carry no link to the site: a link in an
  embed footer is not clickable, and the cards are shared by everyone in the channel.
- **What stays English in the bot's private replies:** free-text reasons that come from
  `services/` (some `services/reminder_rules.py` checks, `services/server_settings.py`
  messages that `/settings` does not map) and the last scheduler error in the owners'
  `/status`. The rule in `assets/update_news.toml` that "the bot's buttons are in English"
  holds now only for what a channel sees.
- Signing out asks only when unsaved changes would be lost; a mistaken sign-out tap otherwise
  signs out at once (it loses nothing).
- The `/reminders` panel does not list every reminder's full text for a channel with few of
  them; the select menu stays the way to read one.
- The redemption log and the Codes page are on the visitor's clock, the game and reminder
  pages on the server's. Each page names its clock, but moving between them still means
  two clocks.
- Jobs followed across pages are kept in the tab's `sessionStorage`: another tab, or the
  same visitor on another device, does not see them.
