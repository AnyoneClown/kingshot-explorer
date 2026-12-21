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
  It is on the list once; adding it from a second server says only "already on another list".
- A **member** sees the server's accounts and adds, removes and switches the ones they
  added. A **manager** does that for every account of the server. Nobody but an owner sees
  or changes another server's accounts. There is no kingdom-wide roster any more, in the
  bot or on the site.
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
| A server's accounts | List, search by name or Governor ID, kingdom and state filters, detail with the redemption history; `mine` marks the visitor's own; **not** who added the others | Also who added each account (Discord name and avatar), and search by that person | The same |
| Changing accounts | Add by Governor ID (up to `MAX_SELF_REGISTERED_PLAYERS` over all servers); switch on/off and remove the ones they added | Add without a personal limit; switch and remove any account of the server | The same, in every server; move accounts between servers |
| "My accounts" (`/api/me/players`) | Everything the visitor added, in any server or none. A member of a server adds from there with **Add to {server}** (that server's `players?add=1`); **Add without a server** (the public sign-up) is a second button, shown only while the sign-up is open | The same | The same; an owner adds there with no limit, even while it is closed |
| Codes | The game's codes (they are the same for everyone) with the results of this server's accounts, counted per account ("Gift-code results on the site"), and its failures by reason | Also the channels of this server where the bot announced the code | Also in the global view: every channel |
| Redemption log | This server's accounts, with filters by code (any part, any letter case), player, result (redeemed, already had it, failed), reason and "only my accounts" | The same | Also who asked for a redemption and from which server |
| Search | This server's accounts and the codes | The same | Global search also finds Discord users and servers |
| The server's settings (what `/settings` changes) | Nothing (403) | Read them with the server's channels and roles to choose from; change them. The manager role only with Discord's **Manage Server** or **Administrator** | The same, the manager role included |
| The server's reminders | Nothing (403) | List and detail of every channel's reminders; create, edit, cancel | The same |
| The server's game data: event calendar, KvK record and comparison, rankings (what `/calendar`, `/kvk`, `/leaderboard` show) | Read, for the server's kingdom (rankings also of all kingdoms, a comparison with any kingdom) | The same | The same |
| The server's event pings (`/reminders` or `/calendar` → **Event pings**; on the site, the Reminders page, section `#event-pings`) | Nothing (403) | Read; choose events, channel, lead time and role; turn off | The same |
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
| A player's uploaded photo | `registered_players.avatar_url`, `avatar_checked_at`, `avatar_wanted_at` | Every profile the bot fetches (adding a player, `/player`, alliance imports, a redemption lookup), and `services/player_avatar_service.py`: every minute up to 20 players opened on the site (see "Fresh photos on demand"), and every 30 minutes 40 players never checked or checked over 7 days ago; one request each, 1.5 s apart, stopping at the first 429/5xx |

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
- The KingShot Data API's profile has `avatar_url` (on `got-global-avatar.akamaized.net`)
  only for a player who uploaded a photo. Everyone else has the game's own portrait, given
  only as a number (`image`, 1001 and up); neither the Data API nor the game's gift-code
  page serves pictures for those numbers (the gift-code page shows one default portrait
  too). The site shows the game's default portrait for every player without an uploaded
  photo (`web/src/assets/default-player.webp`, built into the page with a hashed name).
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
  a player with the Data API (the 5-minute queue and the 30-minute batch), and in every
  30-minute run, which makes the folder match `registered_players.avatar_url`, so a photo
  saved by an import appears within half an hour. Downloads go one at a time,
  0.2 s apart; an address without a usable picture (404, not an image, over 2 MB) is tried
  again a day later, one whose server did not answer after 10 minutes.
- **A new version replaces the old file**; a user back to Discord's default avatar, a
  server without an icon, a player without a photo or a row that is gone loses its folder.
  A file is written under a temporary name and renamed, so the site never serves half of
  one.
- **Addresses come only from the database**: a Discord hash that must look like one, a
  photo URL on the game's host over https. Folder and file names must be letters, digits,
  `_` or `-`.
- **The site asks no one.** `/api/users/{id}/avatar?v={hash}`, `/api/servers/{id}/icon?v=`
  and `/api/players/{id}/photo?v=` name a file; the API answers from disk with no outgoing
  request. Who may have a picture follows who may see its row ("API reference",
  "Pictures"). For a visitor who is not an owner that check is answered from memory:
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
  the Data API, oldest request first, stores the photo, downloads it and clears the flag.
  The open drawer reads the player again 30, 70, 120 and 180 seconds after a `true`, and
  when the photo changed it reloads the list behind it too, so the new photo shows
  without a reload of the page.
- Anyone who sees the account may ask (a member of its server, whoever added it, an
  owner): it changes no data anyone sees, and the one-day rule keeps it to one Data API
  request per player a day however often the page is opened. Like every change, it needs
  the site's own `Origin`.

Names and pictures appear only after the bot runs with migration `20261206120000`
applied (the photo queue needs `20261206150000`; members, roles, `bot_can_post` and jobs
need `20261206180000`): deploying only the `web` service shows
the old ids (and its new queries fail until the migration runs). The first full pass downloads every avatar and icon; photos of
existing players fill in over hours (about 1,900 players a day are checked with the Data
API).

## Work the bot does for the site

Adding an account means looking the Governor ID up in the game; a settings change must
reach the running bot; a reminder is saved only where its author may post; an alliance
import talks to three services. The site does none of that itself. It queues a job in
Redis, and the bot, which is connected to Discord and the game anyway, does the work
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
  | `players.add` | Server people: **Add my ID** | `services/player_enrollment_service.py::add_players_by_id`, as the Discord button | 5 min |
  | `players.add_public` | Anyone signed in: **Add accounts** on "My accounts" (the public sign-up) | `add_players_by_id` with no server and the public rules, after the bot checks the switch and the Discord account's age again | 5 min |
  | `codes.catch_up` | The site itself, after it switched accounts on or moved them, or an owner switched the public accounts' codes back on | The worker: `catch_up_new_accounts`, the codes active now for those accounts, as after the same change in Discord | 1 min |
  | `settings.update` | Managers | `services/server_settings.py` (`plan_settings_change`, `apply_settings_change`), the rules `/settings` uses | 90 s |
  | `reminders.save` | Managers | `services/reminder_rules.py` and `EventSchedulerService`, as the `/reminders` form and its preview | 30 s |
  | `reminders.cancel` | Managers | `EventSchedulerService.cancel_event`, as **Cancel** in `/reminders`, after the same check of the manager's permissions in the reminder's channel as for a change | 30 s |
  | `alliances.list` | Managers | `GiftAlliancesMixin.look_up_alliances`: the alliance list behind the autocomplete of `/giftadmin import` | 90 s |
  | `alliances.import` | Managers | `GiftAlliancesMixin.import_alliance`, the import of `/giftadmin import` | 10 min |
  | `codes.rerun` | Managers | `GiftMembersMixin.request_rerun`: a manager's `/giftadmin redeem` with a code the bot has. The bot checks the manager and asks the worker to run the code (`gift.rerun`) | 1 min |
  | `game.refresh` | Server people, by opening a game page whose copy is missing or old ("Game data on the site") | `handlers/game_site_jobs.py`: the calls of `/calendar`, `/kvk` and `/leaderboard` (`KingshotCalendarService`, `KVKService`, `LeaderboardService`), saved by `services/game_snapshots.py` | 1 min |
  | `calendar_pings.save` | Managers | `services/calendar_ping_service.py` (`check_ping_settings`, `CalendarPingService.save`), as **Save** and **Turn off** in `/calendar` → Event pings | 1 min |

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
- **A long job says how far it is.** `alliances.import` writes the job's `progress` (the
  step, and how many members' Governor IDs are found) at most once a second; the page
  reads it with the job. Progress that cannot be written never stops the job.
- **Limits.** One visitor may have 3 jobs waiting or running, all visitors together 20
  (`MAX_OPEN_PER_VISITOR`, `MAX_OPEN`); more are refused with 429 before anything is
  queued. The count and the addition are one Redis transaction that watches the sets it
  counts and is tried again when another post changed them, so posts sent at the same
  moment cannot each count "one place left". The bot runs 3 at a time, and so does the
  worker. `players.add` takes the first 50 Governor IDs of a request (as the Discord form
  does) and may run 5 minutes.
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
   `manages_server` at once) and posts today's calendar when the daily post just got its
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
| Gift-code polling and redemption runs; a code entered in Discord (the test redemption); a code run again; the active codes for accounts added just now; reminders; the daily calendar post; the update news after a deploy; the gift-code proxy list; the KvK details of the servers' kingdoms (`services/kvk_tracker.py`) | The worker (`worker.py`) |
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
last posted, which update news was told), so a new worker continues where the last one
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
  `leaderboard:<board>:<kingdom>|all`.
- `GET …/calendar` (and the others) answers with the copy there is. When there is none, or
  it is older than its time (calendar 10 minutes, KvK and a comparison 30, a ranking 5), the
  API queues a `game.refresh` job and answers `refreshing: true`; the page shows the old copy
  meanwhile and asks again every 3 seconds, for a minute at most. While a job for the same
  copy is open, no second one is queued, so many visitors cost one request to the game.
- A failed fetch is saved too (`error`: `unavailable`, `not_tracked`, `empty`) and keeps the
  last good copy. A fetch that takes longer than 50 seconds is such a failure. For 60 seconds after a failure the API serves that answer without asking
  the bot again, so a source that is down is not hammered.
- The bot's job checks the visitor again (still a member of the server) and that the
  kingdom is the server's own (`other_kingdom`); a ranking of all kingdoms and a comparison
  with any other kingdom are allowed.
- A copy that nobody asked for in 7 days is deleted when the bot saves another.
- These jobs count against a visitor's 3 open jobs and the 20 in all; when one is refused
  the answer carries `error: "busy"` and the page offers to try again. When the job queue
  (Redis) cannot be reached at all, the answer carries `error: "queue_down"` instead
  (until 2026-12-13 it was `busy` too, which blamed other people's requests for an outage):
  the copy there is still served, and the page says the bot cannot be asked right now and
  how old the copy it shows is ("Showing the copy saved …").
- Days on the Calendar page are game days (from 00:00 UTC); times are on the server's clock,
  and the page head says so in one sentence. An agenda hour that falls on another day of
  the server's clock than its game day shows that weekday; the KvK and transfer times name
  the zone and add the visitor's own time (`zoneLabel`, `yourTime`, `sameClockDay` in
  `web/src/format.ts`).
  The page is one timeline with no tabs: the KvK and the transfer ahead; **On now**, the
  running events ending soonest first, each with the time left (a countdown that moves every
  half minute), how far it has gone and a *Last day* or *New today* mark, then the packs on sale;
  **Coming up**, each game day to the end of next week with the events that start on it and
  its packs on one line. Hours are written only for an event that does not run reset to reset.
- Each event on the Calendar page shows its artwork on a tile in its category color: the
  same `images/events/<event id>.png` the bot draws on its cards, built into the site as
  static files (`web/src/eventArt.tsx`, `import.meta.glob`; the Dockerfile copies
  `images/events` into the site's build stage, and `vite.config.ts` lets the development
  server read it). An event without bundled artwork gets its first letter instead. The
  Reminders page uses the same pictures: beside each event and Bear Trap under Event pings,
  in "Next pings", and in the reminders list for a calendar ping (a reminder's `events`:
  `art`, `title`, `category`, from the ping's stored details or, for an older ping, from its
  event ids).
- The Rankings page is one list: the first three large (by type size, no boxes), then the
  rest as rows with the alliance tag apart from the name, a quiet bar for the size of the
  score (wide screens) and how far each is behind the one above (not for Town Center levels,
  which are steps, not amounts). The visitor's own accounts are marked "you" and a line above
  the list says where the best one stands: the page asks `…/players?mine=true&kingdom=<the
  server's kingdom>&limit=200` and matches by name, on players' rankings of the server's
  kingdom only (a ranking of all kingdoms has no kingdom per entry, so a name could be
  someone else's). A name changed in the game since the account was added is not matched.
  Board names and score words are translated in the page; the trials' and towers' names stay
  as the game writes them. Scores use the page's number format (`3 019` in Ukrainian,
  `3,019` in English), the same as every other number of the site.

**KvK details.** The `kvk:<kingdom>` copy also carries `details`: the newest KvK the worker kept
for the kingdom from the KingShot Data API. It holds the sides, the stage times, the preparation
points by day and each preparation day's top. History rows carry `prepPoints` and
`opponentPrepPoints` where known.

The KvK page leads with a "This KvK" / "Next KvK" / "Last KvK" scoreboard: the server's
kingdom on the left, the opponent on the right, the outcome between them (won or lost the
castle battle; while the preparation runs, ahead or behind on points). The block stays up to
21 days after the event; after that, or without details, the newest kingshot.net history row
takes its place. The phase is computed in the browser from the stage times, so a copy up to
30 minutes old still shows the right one; times are on the server's clock. Under it, the
preparation by day as paired bars (ours to the left, theirs to the right, the day's winner
marked) with the totals, and a day's top: the first 10 players of each kingdom side by side,
switched by day. When the API has no castle winner yet, kingshot.net's row of the same KvK
gives it. Then the record over every KvK (castle results as a row of marks, the win counts,
the history table, whose date column is the battle day) and the comparison with another
kingdom. The castle-battle marks can be tapped (not only hovered) to name the battle. See [KingShot Data API, "KvK details"](kingshot-data-api.md#kvk-details).

**The comparison's score matches its rows** (decided with the owner on 2026-12-13: the score
of `services/kvk_service.py` was not changed, the page was). `kvk_service` scores eight
categories; the page used to show six of them, so the marks did not add up to the score.
It now lists all eight, *Preparations won* and *Wins against each other* included, and a
tie counts for neither side. The kingdom's current or last KvK opponent is offered as a
one-tap comparison.

**Event pings** have one place on the site: the Reminders page of a server (managers),
section `id="event-pings"`; `…/reminders#event-pings` scrolls to it (decided with the owner
on 2026-12-13: the Calendar page had a second copy of the form, and managers looked for the
pings with the reminders). The Calendar page keeps only a small link there, for managers;
the calendar-channel hint on the Settings page links there too. In Discord they are under
`/reminders` → **Event pings** and `/calendar` → **Event pings**; see
[event calendar](event-calendar.md#event-pings). The pings are reminders: they are in the
reminders list with `fromCalendar: true` and can be cancelled one by one there; editing one
answers `409 calendar_ping`.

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
  (the bot tries again), other. Each group says what to do. A code the page does not know
  is shown as the code.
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
  names the filters that are on. Times are on the visitor's clock, said in the page's intro.

## The pages: navigation, forms and jobs

Added on 2026-12-13 with the UI/UX overhaul.

- **Moving between pages.** A new page opens at the top; Back and Forward return to where
  the visitor was. A drawer, a filter or another page of results keeps the position of the
  page it belongs to (the scroll keys are kept in `sessionStorage`,
  `kingshot-web-scroll-keys`). The next page of a list is a history entry, so Back returns
  to the previous page of results; a changed filter replaces the entry. The pager under a
  list (Players, the redemption log) brings the top of the list back into view once the
  next page is shown, after the router has put back the saved position. Whatever is
  scrolled to (that list top, `…/reminders#event-pings`, the settings outcome) stops below
  the sticky bar, and below 1024px below the strip of sections too (`--sticky-height`). On a
  page change, focus moves to the page's heading.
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
  dialog says the window can be closed meanwhile. A reload keeps them too.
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
- **The sign-in page** promises "no server needed" only while the public sign-up is open.
  A visitor who is in no server sees a "My accounts" link when the sign-up is open or they
  already have accounts.
- **Theme.** Picking the system's theme forgets the stored choice, so the page follows the
  system again. `public/theme.js` applies a stored theme before the first paint; it is a
  file, not an inline script, because of the Content-Security-Policy.
- **Phones.** On narrow screens the menu strip scrolls with a hint that there is more, and
  the visitor's picture and role stay visible (the name is read out by screen readers;
  a tap says it; below 400px the role's sign stands in for the picture, so the server
  switcher keeps room). A long server name in a button ("Add to …") is cut with an
  ellipsis instead of widening the page. Toasts rise above a bar stuck to the foot of the
  window: the selection bar and the settings save bar. Tables keep the name column (and the checkbox,
  when rows can be picked) in view; a column marked `narrow: "hide"` is left out on phones,
  and what it held moves under the name where it matters (the Players list shows Name,
  Codes and Last code; the redemption log puts the player first and the game's answer under
  the result). A row that opens something has a link in its first cell; rows themselves
  are not tab stops and sort buttons have no `aria-pressed`. Below 1280px the drawer is a
  modal dialog (the page behind is inert) and the search palette is a modal `<dialog>`.
- **The look.** Amber is for the main action and the current place; a switch that is on is
  ice-blue. Notes come in a few kinds of boxed callout. Empty and failed game data use one
  block (`GameUnavailable`). `/kit` shows all of these in their states.

What the pages do since that day, briefly:

- **"My accounts".** A member of a server adds from their server first (decided with the
  owner on 2026-12-13, so a member's accounts belong to their server and get its codes
  first): the main button is **Add to {server}**, which opens that server's
  `players?add=1`. **Add without a server** is a second button, shown only while the public
  sign-up is open, with one line of its conditions (codes come after every server's
  accounts, Town Center 10+, a Discord account 30+ days old). People in no server keep the
  public dialog as before. When the sign-up refuses, the dialog says the same Governor ID
  can be added from their server's players.
- **Adding accounts.** The field is "Governor IDs" (the hint says once "also called player
  ID"). A leading `ID:` is dropped from pasted text, and words that are not IDs are a
  warning, not an error. With no room left (the person's or the server's), the form is
  replaced by the limit notice; with more IDs than room, a notice says the first N new ones
  are added.
- **The Players list.** Columns: Name, Codes, Last code, Kingdom, Town Center, then the
  rest; a member's view of a server has no "Updated". The Codes tag reads "Paused" for a
  public account while the owners pause the public accounts' codes. A sort "Lowest Town
  Center first" (`sort=castle`) helps clean up, and the limit notice links to it for
  managers. The selection bar can select every account the search found, paging through
  it, up to 500 (one change takes at most 500).
- **Removing.** Removing an account of the public sign-up while it is closed warns that it
  cannot be added back and offers "Switch codes off instead"; removing the last account of
  someone in no server adds that they could not sign in again.
- **A player's drawer** says where the account belongs ("public sign-up": its codes come
  after every server's accounts), and "Showing the latest 60" when the list is full. Owners
  get **Move to a server**; the move dialog names each server's kingdom.
- **A server's overview.** While the visitor has added nothing there, **Add my account**
  (members) or **Add accounts** (managers) is at the top, and the "Added by you" tile opens
  the add dialog. A server with no accounts shows only its empty state. Managers see which
  channels are still missing (a gift-code channel, a calendar channel; from
  `ServerOverview.setup`, which also says whether the kingdom is set, but the game pages ask
  for the kingdom themselves) with a link to Settings. A member at their limit sees "(N of M
  used)", and "Their codes" links to the log with `mine=1`.
- **Owners.** Turning "Open to new accounts" off asks first. A reminder row of the owners'
  list opens on its server's Reminders page; Cancel there asks in a dialog. The server
  drawer links to that server's Settings, Reminders and Players and names its manager role
  and chat languages (`GuildDetail.languages`).
- **Settings.** The time zone must be one from the list; the page checks it before saving,
  offers **Use my time zone** and common zones in one tap. The calendar-channel hint links
  to the event pings.
- **Reminders.** A closed reminder dialog keeps its draft until Cancel or a save. The form
  shows the typed time on the visitor's clock too and refuses a past time at once. A line
  above the list leads to the event pings.
- **Event pings.** Save is enabled only for a change and reads "Turn the pings on" while
  they are off; **Turn off** asks first, and the picks stay in the form. A channel or role
  deleted in Discord is shown as deleted and must be replaced before saving. Bear Trap times are
  checked while typing (`HH:MM`, or `YYYY-MM-DD HH:MM` within 60 days, game time UTC) and
  shown on the server's clock; a time the API refuses is shown under its own trap (the
  `422 invalid_bear_trap` names it in `trap`, and in `reason` whether it can't be read,
  `format`, or is more than 60 days away, `too_far`).
- **Codes, log, calendar.** "Valid until" and "Found" on the Codes page are on the visitor's
  clock and say so; the server-clock pages (calendar, KvK, reminders, event pings) name the
  server's zone. Category and status colours of the calendar match the bot's cards
  (alliance tiles are blue).

## The site and the bot in two languages

**The site** is in English unless the browser lists Ukrainian among its preferred
languages (decided with the owner on 2026-12-13: a Ukrainian visitor should not have to find
the switch first). Any `uk*` entry of `navigator.languages`
counts, not only the first. A choice made with the switch is stored and wins. Russian is
not mapped to Ukrainian: the site is written in English and Ukrainian only.

**The bot** answers one person in their Discord client's language (decided with the owner
on 2026-12-13): Ukrainian when `interaction.locale` is Ukrainian, English otherwise
(`handlers/i18n.py`, `tr`). That covers private (ephemeral) replies, forms, `/help`,
error and permission messages, the private `/gift` panel and "My accounts", the add and
code replies and the **Translate** frame. What a channel sees stays English: panels posted
in a channel, picture cards, gift-code announcements, reminders, calendar posts and update
news (the latter are translated into the server's chat languages by their own path). A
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
| No longer valid | Більше не діє | A code the game refuses for everyone |
| not stated | не вказано | An unknown expiry |
| gift-code panel | панель подарункових кодів | The `/gift` panel, also when posted |
| bot owners | власники бота | `ADMIN_USER_IDS`; the site's owners |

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
| `services/calendar_ping_service.py`, `handlers/calendar_pings.py` | Event pings: the rules and the feeder of the reminder scheduler; the Discord panel |
| `web/src/game.tsx` | The game pages' shared part: asking again while the bot fetches, the status line, the empty states (`GameUnavailable`, the one block for missing game data) |
| `web/src/types.ts` | The same shapes for the page; change both files together |
| `web/src/i18n.ts` | The two languages of the page: which one is active (the stored choice, else the browser's languages), `t(en, uk)`, the switch |
| `web/src/main.tsx` | The data router (`createBrowserRouter`, one `*` route around `App`'s `<Routes>`), `ScrollRestoration` and the unsaved-changes guard |
| `web/src/unsaved.ts` | `useUnsavedChanges(dirty)`: asking before unsaved changes are thrown away |
| `web/src/pageTitle.ts` | `usePageTitle(title)`: the tab's title, "Section · Server · FKA" |
| `web/src/jobs.tsx` | The jobs' texts, and `JobsProvider`: add and import jobs kept in the tab and followed on any page |
| `web/src/format.ts`, `web/src/components/domain.tsx` | Shared helpers: the redemption outcome tag (`ResultTag`), the bot's error codes in plain words grouped by what to do (`ERROR_NOTES`), a code's state ("No longer valid", expiry "not stated"), clocks (`zoneLabel`, `yourTime`, `sameClockDay`) |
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
`web/src/types.ts` and the "API reference" above together.

## API reference

Everything the page can ask. The shapes are the Pydantic models of `api/schemas.py`,
written here as they travel: camelCase names, ids as strings, moments as ISO 8601 in UTC
(`2026-12-06T18:00:00Z`), days as `YYYY-MM-DD`. `T | null` means the field is always
present and may be null.

### Common rules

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

### Shapes used in several answers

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

### Any signed-in visitor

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

### A server: `/api/servers/{serverId}/…`

For the server's people. `{serverId}` is `ServerRef.id`.

| Method and address | Who | Answer |
|---|---|---|
| `GET …/overview` | Server people | `ServerOverview` |
| `GET …/players` | Server people | `PlayerList`: the accounts that belong to this server. `server.role` is the visitor's role there at this request (the same `ServerRef` as in the overview), so a page left open notices a role that changed |
| `POST …/players` | Server people | Body `{"playerIds": string[]}` → `202` and a `JobView` (kind `players.add`), see "Adding accounts" |
| `POST …/players/bulk` | Server people | Body `{"action": "enable" \| "disable" \| "remove", "playerIds": string[]}` → `BulkResult` |
| `GET …/players/{playerId}` | Server people | `PlayerDetail`; 404 when the account is not this server's |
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
| `GET …/leaderboard?board=&scope=` | Server people | `GameData` with `Ranking`, and `boards` to choose from. `board`: a type from `boards` (3, Personal Power, by default); `scope`: `kingdom` (default) or `all`; `422` `invalid_board` |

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
  recentCodes: CodeRow[],         // newest 6
  setup: { kingdom: boolean, giftCodeChannel: boolean, calendarChannel: boolean } | null
                                  // which settings are set; for managers and owners, null for a member
}
```

Parameters of `GET …/players` (all optional):

| Parameter | Meaning |
|---|---|
| `q` | Part of a name, Governor ID or UID (up to 100 characters). For a manager or owner also part of the Discord name of who added the account |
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

A job stays `pending` until the bot's next poll (every 3 seconds) and `running` while it
works. While it is `pending` for long, the bot is probably restarting: the page may say so,
and after 2 minutes the job fails by itself.

**Game data.** The four game addresses answer at once with the copy the bot saved (see
"Game data on the site"); the page does not read the `game.refresh` job, it asks the
address again while `refreshing` is true.

```ts
GameData<Data> {
  kingdom: number | null,      // the server's; null: none set, and data is null
  timeZone: string,            // the server's clock
  data: Data | null,           // the copy; null: none yet
  fetchedAt: string | null,    // when the bot fetched it
  refreshing: boolean,         // the bot is fetching a new copy: ask again in a few seconds
  error: "unavailable" | "not_tracked" | "empty" | "busy" | "queue_down" | null,
                               // the last try failed, or the bot was not asked: "busy" too many requests
                               // are open, "queue_down" the job queue did not answer (data may still be the older copy)
  boards: { type: number, name: string, alliance: boolean }[] | null   // /leaderboard only
}
KingdomCalendar {
  kingdom: number, currentWeek: number, includesNextWeek: boolean,
  kvk: CalendarStatus | null, transfer: CalendarStatus | null,
  events: { key: string, slot: string, name: string, phase: string, title: string,
            category: string,            // WAR, ALLIANCE, GROWTH, DEALS, SPECIAL, PACK
            start: string, end: string,  // UTC; end exclusive
            main: boolean, estimated: boolean, battle: boolean,
            dayOnly: boolean }[]         // only the day is known, not the hour
}
CalendarStatus { kind: string, phase: string, phaseName: string, number: number | null, target: string | null }
KvkRecord {
  kingdom: number, matchCount: number, wins: number, losses: number, undecided: number,
  winRate: number, prepWins: number, prepLosses: number, prepWinRate: number,   // rates in percent
  attacks: number, defenses: number, castleCaptures: number, defensesHeld: number,
  currentStreak: string,
  history: { season: number | null, title: string | null, date: string | null, opponent: number | null,
             side: string, prep: string, castle: string, castleCaptured: boolean }[]   // newest first, at most 50
}
KvkComparison {
  kingdomA: KvkRecord, kingdomB: KvkRecord,   // history: at most 10 each
  advantages: { [metric: string]: number | null },   // the kingdom ahead in each metric
  score: { [kingdom: string]: number },
  headToHead: { available: boolean, matches: KvkRecord["history"], winsA: number, winsB: number }
}
Ranking {
  board: number, name: string, unit: string, alliance: boolean, kingdom: number | null,
  entries: { rank: number, name: string, tag: string, text: string, value: number | null }[]   // the top 100
}
```

### A server's managers: settings, reminders, alliance import, running a code again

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

#### Settings

```ts
SettingsValues {
  kingdom: number | null,
  giftCodeChannelId: string | null,     // where code summaries and the gift-code panel go
  calendarChannelId: string | null,     // the daily event calendar; needs a kingdom
  updateNewsChannelId: string | null,   // null: the server's general channel
  updateNewsEnabled: boolean,
  translationLanguages: string[],       // language codes, at most maxLanguages; []: translation is off
  timeZone: string,                     // IANA name; reminder times are entered in it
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
  updateNewsChannelId?: string | null,  // choosing a channel also switches the news on, unless updateNewsEnabled is sent
  updateNewsEnabled?: boolean,
  translationLanguages?: string[],      // [] switches translation off
  timeZone?: string,                    // matched as /settings does: case is ignored, "Kyiv" finds Europe/Kyiv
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
  calendar: { posted: boolean, message: string | null } | null   // today's calendar, after a new kingdom or calendar channel
}
```

A form is saved whole or not at all: one problem and no field is changed.

| Problem `code` | Field | Meaning |
|---|---|---|
| `invalid_kingdom` | `kingdom` | Not a number from 1 to 99999, or an attempt to remove the kingdom |
| `kingdom_not_tracked` | `kingdom` | The event calendar (kingshot.net) does not know this kingdom. Only the bot can tell: comes in a `done` result |
| `unknown_channel` | a channel field | Not a text or announcement channel of this server |
| `kingdom_required` | `calendarChannelId` | A calendar channel needs a kingdom: send both |
| `unknown_language`, `too_many_languages` | `translationLanguages` | A code not in `languages`; more than `maxLanguages` |
| `unknown_time_zone` | `timeZone` | Not a name from `timeZones` (`GMT+2` is refused on purpose) |
| `manager_role_denied` | `managerRoleId` | The visitor may not change the manager role |
| `unknown_role`, `role_not_assignable` | `managerRoleId` | Not a role of this server; a bot's or integration's role |

| Warning `code` | Meaning |
|---|---|
| `bot_cannot_post` | Saved, but the bot lacks View Channel, Send Messages or Embed Links in the channel named by `field` |
| `kingdom_unchecked` | Saved, but the event calendar did not answer, so the kingdom was not checked |

`calendar` is null unless the kingdom or the calendar channel changed and the server has
both; `posted: false` comes with the calendar's own sentence (for example that it will
retry). A job can also fail with `invalid` (a payload that is not a settings form: not
reachable from this address).

Not on the site: posting the gift-code panel (a button of `/settings` that posts a message,
not a setting); it stays **Post the gift-code panel** in `/settings` in Discord, the one way
to post it since `/giftadmin panel` was removed on 2026-12-13.

#### Reminders

```ts
ServerReminder {
  id: string,
  guildId: string | null,        // null for a reminder made before reminders recorded their server
  channelId: string, channelName: string | null,
  reminderTime: string,          // the next time it is posted (UTC)
  localTime: string,             // the same on the server's clock: "YYYY-MM-DD HH:MM"
  timeZone: string,
  roles: string[],               // whom it pings: "everyone", "here" or role names; []: nobody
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
  channels: ChannelRow[]         // where a reminder can be created: the server's text and announcement channels
}

NewReminder  { channelId: string,
               when: string,                 // "YYYY-MM-DD HH:MM" (or with a T between) on the server's clock
               message: string,              // 1–1900 characters after trimming
               repeatEveryDays?: number | null,   // 1–365; null: once
               preview?: boolean }           // true: check everything, save nothing
ReminderEdit { when?: string | null,         // null or left out: keep the reminder's time
               message: string, repeatEveryDays?: number | null, preview?: boolean }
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

- A new reminder pings `@everyone` when its author may mention everyone in that channel,
  and nobody otherwise (`droppedPings: ["@everyone"]`, warning `ping_dropped`). An edit
  keeps the reminder's pings, minus the ones its editor may not use.
- Warning `bot_cannot_ping`: the bot itself may not mention `@everyone` there; the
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

#### Event pings

What `/calendar` → **Event pings** sets (docs/event-calendar.md, "Event pings").

```ts
CalendarPings {
  kingdom: number | null,        // null: set the kingdom first (no choices then)
  timeZone: string,
  enabled: boolean,
  events: string[],              // the chosen event slots
  channelId: string | null, leadMinutes: number, roleId: string | null,   // null role: @everyone
  pings: string[],               // whom the pings mention, as saved ("@everyone", "@Role"); []: nobody
  choices: { slot: string, title: string, category: string, nextStart: string | null }[],
  leadChoices: number[],         // 5, 10, 15, 30, 60
  channels: ChannelRow[], roles: RoleRow[],
  upcoming: ServerReminder[],    // the next 10 pings written
  refreshing: boolean            // the calendar copy is being fetched: ask again for the choices
}
CalendarPingsChange {
  channelId: string, leadMinutes: number, roleId?: string | null,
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

#### Alliance import

What `/giftadmin import` does: pick a kingdom, pick one of its alliances, and its members
are put on this server's gift-code list. There is no preview in Discord and none here; the
selection step is the alliance list.

1. `POST …/alliances/lookup` with `{"kingdom": 830}` (a whole number from 1). Job kind
   `alliances.list`; usually seconds, up to about 20 while the names are still being
   resolved. `result`:

```ts
AllianceList {
  kingdom: number,
  alliances: { aid: string,              // send this as "alliance" to import it
               tag: string | null,       // the 3-character tag
               name: string | null,
               power: number | null, rank: number | null, memberCount: number | null,
               label: string }[]         // one line, as Discord's menu shows it: "[FKN] Frost Knights - 97 members"
}                                         // strongest first; [] when the kingdom has none
```

2. `POST …/alliances/import` with `{"kingdom": 830, "alliance": "<aid>"}`. `alliance` may
   also be an alliance's exact 3-character tag (case is ignored), as in Discord. Job kind
   `alliances.import`; it may run several minutes for a large alliance whose members the
   bot has not met (one lookup per member), at most 10. While it is `running`, the
   `JobView` carries `progress`:

```ts
JobProgress { step: "roster" | "ids" | "saving",   // reading the member list; finding Governor IDs; writing the list
              done: number, total: number }        // for "ids": members looked up so far, of those that need a lookup
```

   `progress` is null before the first report, for other kinds, and once the job has
   ended. It is updated at most once a second: a bar, not a counter to rely on.

3. `result` when `done`. Every member is in `added`, `alreadyHere`, `alreadyElsewhere`,
   `overServerLimit` or `skipped` (`reenabled` repeats some of `alreadyHere`):

```ts
AllianceImportResult {
  alliance: { aid: string, tag: string | null, name: string, kingdom: number },
  added: { playerId: string, name: string | null }[],
  alreadyHere: string[],        // Governor IDs already on this server's list
  alreadyElsewhere: string[],   // on another list; nothing more is told
  reenabled: string[],          // were switched off on this server's list: on again
  overServerLimit: string[],    // the server's list is full
  skipped: string[],            // in-game names of members no source gave a Governor ID for
  serverLimit: number | null,
  catchingUp: boolean,          // the codes active now are being redeemed for the new accounts
  sources: { cache: number, lookup: number, rosterSource: number }   // where the Governor IDs came from
}
```

The imported accounts belong to this server and are added by the manager who ran the
import; there is no personal limit for an import, only the server's.

The failure codes of both kinds are in the table of "Jobs: the limits and every error
code". The list is written in one step near the end, so after a `timeout` either every
member was handled or none: reload the list before trying again.

#### Running a code again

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

### Jobs: the limits and every error code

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
| `timeout` | The bot did not finish within the kind's time ("Work the bot does for the site"). The change may or may not have been made: read the list, the settings or the reminders again before trying once more. `players.add` may have added some of the accounts; the others save in one step, so it is all or nothing |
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
| | `not_configured` | The bot has no game data service set up |
| | `lookup_failed` | The alliances could not be loaded: try again |
| `alliances.import` | `invalid_kingdom`, `not_configured`, `lookup_failed` | As for the list |
| | `none_found` | The kingdom has no alliances |
| | `loading` | The list was still loading: ask for the list again |
| | `invalid_alliance` | Not an id from the list, nor an exact tag |
| | `invalid_alliance_id` | The chosen alliance has no usable id |
| | `fetch_failed` | The alliance's members could not be loaded |
| | `wrong_alliance` | The data service answered with another alliance |
| | `no_members` | The alliance has no readable member list |
| `codes.rerun` | `unknown_code` | The bot does not have this code |
| `game.refresh` | `invalid` | Not a copy the site asks for |
| | `other_kingdom` | A calendar or KvK record of another kingdom than the server's (the server's kingdom changed meanwhile) |
| `calendar_pings.save` | `no_kingdom` | The server has no kingdom |
| | `channel_gone` | The channel is not in the server any more, or is a thread |
| | `unknown_role` | Not a role id |
| | `cannot_post`, `bot_cannot_post` | As for `reminders.save` |
| | `invalid_lead`, `invalid_events` | The form's own checks, made again by the bot |

A `game.refresh` whose source fails is `done`, not `failed`: the failure is saved with the
copy (`error` in `GameData`).

`codes.catch_up` is queued by the site for itself and never returned to a page.

### Owners: everything, across servers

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

### Pictures

| Address | Who gets it |
|---|---|
| `GET /api/players/{playerId}/photo?v=` | An owner; whoever added the account; anyone in the server it belongs to |
| `GET /api/users/{userId}/avatar?v=` | An owner; the account itself; a manager of a server in which that person added an account |
| `GET /api/servers/{serverId}/icon?v=` | An owner; anyone in that server |

Everyone else, and a file the bot has not downloaded yet, gets 404: show the first letter
of the name. Use the addresses the rows carry (`avatar`, `addedByAvatar`, `icon`); `v`
names the file's version and the browser may keep the picture for 30 days.

### Sign-in addresses

| Address | What it does |
|---|---|
| `GET /auth/login?next=<path>` | Redirects to Discord; afterwards to `next` (a path of this site) or `/` |
| `GET /auth/invite` | Redirects to Discord's page that adds the bot to a server (scopes `bot applications.commands`, the permissions in `BOT_PERMISSIONS` of `api/auth.py`); needs only `WEB_DISCORD_CLIENT_ID`, which must be the bot's own application |
| `GET /auth/callback` | Discord's return. On failure redirects to `/?signin=<code>` ("Sign-in and roles") |
| `POST /auth/logout` | `204`; removes the session |
| `GET /healthz` | `ok`, without a session |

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
- A new reminder from the site pings `@everyone` or nobody, as one made with `/reminders`;
  neither has a choice of roles. Reminders cannot be created in threads from the site.
- The site does not post the gift-code panel and does not hand the bot a new gift code;
  both stay in Discord (**Post the gift-code panel** in `/settings`, `/giftadmin redeem`).
- When a server's next re-run is allowed is read from `gift_code_reruns`, which the bot
  writes from this release on. A re-run made in the hour before the release is known
  only to the old bot's memory, so right after the deploy the page may offer a run the
  hour has not passed for; the bot then allows it too (its memory was lost in the restart).
  Rows older than 14 days are deleted by the bot's daily maintenance.
- The hour is per server, so a code can be run again once an hour by each server. Whether
  a code is being redeemed right now (`status: "pending"`, `canRerun: false`, a job result
  `running`) is one state for all servers, as on the Codes page: a manager can see that
  the code is running, not who started it or for whom.
- An account is "already listed" by its Governor ID or by its game uid (the same player
  under an older ID). Adding or importing it from another server reports it as
  `alreadyElsewhere` and changes nothing of the row: no name, kingdom or Town Center
  level is refreshed and it is not switched on. Only who may manage the row (an owner,
  who added it, a manager of its server) refreshes it by adding it again.
- After a failed write of members or roles the bot saves the server again within about
  6 minutes at the latest (three tries); if the database is away for longer than that,
  what the site reads of that server can be stale until the next full pass (6 hours) or
  the next event that saves the whole server.
- A job's progress is written at most once a second and only by the alliance import.
- Members do not see reminders on the site (in Discord they see a channel's with
  `/reminders`), nor the event pings' settings (in Discord they see them read-only under
  `/reminders` or `/calendar` → Event pings).
- Game pages show copies: up to 10 minutes old for the calendar, 30 for KvK, 5 for a
  ranking, and older while the source is down. A first visit waits for the bot (seconds;
  the page gives up after a minute and offers to try again).
- An event ping edited in Discord's `/reminders` form is rewritten by the next sync (at most
  5 minutes); on the site the edit is refused. Two roles with the same name are ambiguous
  for the pings. Events kingshot.net does not publish cannot be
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
- Gift-code panels posted before this release keep their **Web site** link to `/me/players`
  until a manager posts the panel again (**Post the gift-code panel** in `/settings`); new
  ones open `/s/{server}/players`.
- Public picture cards (rankings, KvK, the calendar) carry no link to the site: a link in an
  embed footer is not clickable, and the cards are shared by everyone in the channel.
- **What stays English in the bot's private replies:** free-text reasons that come from
  `services/` (some `services/reminder_rules.py` checks, `services/server_settings.py`
  messages that `/settings` does not map), the private copy of a shared panel someone else
  opens by pressing it (calendar, leaderboard, KvK comparison: the copy keeps the shared
  panel's English labels), and the operator-only values of `/status`. The rule in
  `assets/update_news.toml` that "the bot's buttons are in English" holds now only for what
  a channel sees.
- Signing out asks only when unsaved changes would be lost; a mistaken sign-out tap otherwise
  signs out at once (it loses nothing).
- The `/reminders` panel does not list every reminder's full text for a channel with few of
  them; the select menu stays the way to read one.
- The redemption log and the Codes page are on the visitor's clock, the game and reminder
  pages on the server's. Each page names its clock, but moving between them still means
  two clocks.
- Jobs followed across pages are kept in the tab's `sessionStorage`: another tab, or the
  same visitor on another device, does not see them.

## Decisions of the UI/UX overhaul (2026-12-13)

Taken with the owner before the audit's findings were implemented:

| # | Decision | Why |
|---|---|---|
| 1 | "My accounts": a member of a server adds with **Add to {server}** (that server's `players?add=1`); **Add without a server** is secondary, only while the public sign-up is open, with its conditions in one line | The public sign-up's accounts get codes last and must pass its checks; a member's accounts belong with their server |
| 2 | KvK comparison: `kvk_service`'s score is not changed; the page shows the two missing rows | The score was right, the page showed six of its eight categories |
| 3 | The bot is bilingual for what one person sees (`interaction.locale`); command descriptions through `app_commands.Translator`; what a channel sees stays English | The site already speaks Ukrainian and the bot did not; a channel message cannot follow each reader's language, and the cards are drawn for English text |
| 4 | One glossary for the site and the bot ("The site and the bot in two languages") | The same thing had several names (player ID, castle level, operators) |
| 5 | "Already had it" is its own neutral outcome, counted per account with the best outcome per code | It is how the bot's result card counts; the site showed a code everyone had as failing |
| 6 | The bot marks a code the game refused for everyone as `rejected`; the site says "No longer valid", and an unknown expiry "not stated" | A code without an expiry looked valid forever |
| 7 | The site opens in Ukrainian for a browser that lists Ukrainian, unless a choice is stored | Visitors should not have to find the switch |
| 8 | The web router becomes a data router around the existing `<Routes>` | `useBlocker` and `ScrollRestoration` exist only there |
| 9 | Paused accounts: the gift-code channel's post mentions who added each one (`AllowedMentions(users=True)`); someone whose accounts no channel was told about gets a DM with a link to `/me/players` | The fix (correct the ID, press **Switch codes on**) is theirs, and nobody was telling them |
| 10 | The gift-code panel's **Web site** button opens that server's players page | The panel is in a server; that is where its accounts are added and seen |
| 11 | Owners: closing the public sign-up asks first; the move dialog names each server's kingdom; a player's drawer has **Move to a server** | Closing affects everyone; a server is chosen by its kingdom |
| 12 | Event pings have one place on the site, the Reminders page (`#event-pings`); the Calendar page keeps a manager-only link | Two copies of one form; managers look for pings with the reminders |
| 13 | Someone else's press on a user's panel gets a private copy of it in the same state, as `/calendar` did, not a refusal. The `/leaderboard` browser and **Prep dossier** stay | A refusal left the presser with nothing |
| 14 | `/giftadmin panel` is removed; the `/settings` button is **Post the gift-code panel**; `/help` says so | One place per action: the panel goes to the server's gift-code channel |
| 15 | The "FKA" brand is not renamed | — |

## History

The first version (2026-12-05) was a Cloudflare Worker reading the database through
Hyperdrive. It was replaced the same day by this API so that the web side shares the bot's
Python code and runs next to it on the Raspberry Pi. It was deployed at
`fka.anyoneclown.com`, the address first chosen for the site. The Worker `fka-admin` (with
that address) and the Hyperdrive configuration `fka-admin-db` in the Cloudflare account
belonged to that version; both were deleted on 2026-12-06, after the site ran from the Pi.

Sign-in was first built on Cloudflare Access (a login page Cloudflare puts in front of a
site). It was replaced by sign-in with Discord before Access was ever switched on: the
site's visitors are the bot's Discord users, roles follow the bot's own operator list, and
the Cloudflare account needed no extra product.

Until 2026-12-11 a visitor in no server with the bot could not sign in (`no_server`): the
public sign-up opened the site, and the gift codes, to any KingShot player.

Until 2026-12-06 the site had two global roles: a `user` (anyone the bot had ever met)
saw every account, code and redemption without Discord names, and an `admin` (a bot
operator) saw and changed everything. The owner's rule replaced it: the people of a
Discord server see and change only what belongs to that server. Hence the three roles per
server, the server in every address, `discord_members` written by the bot, and jobs for
what the site cannot do alone. The bot's kingdom-wide roster (every account of the
server's kingdom, read-only for accounts added elsewhere) went away at the same time:
`/giftadmin roster` lists the accounts added in the server.

## Verification performed

### Technical debt and speed (2026-12-14)

Measured on the Pi with the deployed image, its code against the new (best of 2, a
container of its own with no network): `import api.app` 4.8 → 2.3 s, 150 → 99 MB peak
memory, 4,601 → 919 modules; with the code compiled into the image, `main` 4.4 → 3.9 s,
`worker` 4.2 → 3.8 s, `api.app` 2.3 → 2.0 s. In the database: a gift-code poll writes only
new or changed codes (it opened a transaction per listed code every minute); an automatic
translation into several languages is logged in one transaction instead of one per
language; a redemption no longer writes back a player profile it read from the player's
own row (one transaction per player of a run). The test suite runs in parallel
(`pytest -n auto`, pytest-xdist): 44 → 14 s on a 10-core Mac, and a retry test no longer
sleeps through random jitter; the 1,180 warnings discord.py raises on Python 3.13 are
filtered. Tests: `tests/test_import_weight.py`, the new cases in
`test_gift_code_rosters.py` and `test_guild_rosters_storage.py`; the whole suite passes.

### Fewer database round trips in the bot (2026-12-14)

Found by reading the code against an audit list; not timed against production, so the
savings above are counted in round trips, not measured. Each change has a test that fails
without it: `tests/test_guild_configuration_service.py` (two callers that miss share one
read and write nothing; a server without a row gets one create; a caller after a settings
change gets its own load; a cancelled caller does not stop the shared load; `list_all`
fills the cache), `tests/test_translation_handler_auto.py` (start reads all settings once,
and still carries every server over when that read fails),
`tests/test_audit_gift_data_layer.py` (a flush is one `INSERT … ON CONFLICT` statement that
adds to a stored counter; the statement compiled for CockroachDB),
`tests/test_discord_directory_and_photos.py` (the avatar pass is one read and one
executemany, `on_user_update` one `UPDATE`; a server that comes up before `on_ready` is
saved by the full pass only, one that comes back later is saved). Ruff and the whole suite
pass.

### The UI/UX overhaul (2026-12-13)

An audit of the site and the bot (91 findings, each proposal checked against the code by a
second reader) was implemented in nine parts, merged and reviewed against the findings.

- New tests: `tests/test_api_redemption_outcomes.py` (12: "already had it" is no failure
  and an account counts once per code; the log filtered by outcome, by part of a code and
  by the visitor's accounts; `lastRedemption` and `sort=castle`; a rejected code shown as
  no longer valid, kept rejected when its run ends, reopened; a run marking a code on each
  global refusal, and a failed mark not ending the run; `ServerOverview.setup` for
  managers; `GuildDetail.languages`; `invalid_bear_trap` naming its trap),
  `tests/test_i18n.py` (`tr` by client language, Ukrainian plurals, `BotTranslator` gives
  Ukrainian descriptions and keeps names English for every registered command, refusals,
  `/help`, the gift-code panel and its form in Ukrainian), `tests/test_card_text_sizes.py`
  (no card draws text under 9 pt). Changed to match: the game-data tests (`queue_down`),
  and the help, gift-code, roster, settings, event, KvK, leaderboard, player and status
  handler tests.
- On the merged branch: `uv run pytest -q` 1441 passed; `BOT_THEME=classic uv run pytest -q
  tests/test_card_theme.py tests/test_*_card_renderer.py` 76 passed; `uv run ruff check .`
  clean; `npx tsc -b` in `web/` clean; `npm run build --prefix web` built. (`ruff format
  --check` reports files that were already unformatted on `main`; CI runs `ruff check`
  only.)
- The bot's cards: `tests/test_card_text_sizes.py` draws every card and checks that no
  text is under 9 pt. Whether long text overflows was not checked by eye on this branch.
- In the browser against the development CockroachDB (API and site run locally, no bot,
  no Redis): both overviews first failed with a 503. CockroachDB sums integers as
  `DECIMAL`, and `COALESCE(sum, 0)` with an `INT` zero is refused there while SQLite
  accepts it, so the tests did not catch it; `_code_select` now casts the sum of attempts
  to `BIGINT`. After the fix every GET route of the API answered (57 requests, the
  players and redemption filters and `sort=castle` included; only the two job routes 503
  without Redis, as they should). Seen at 375 px and on a desktop: the empty server's
  overview (add button first, the setup notice, no list of empty codes), a server's
  overview and codes counted per account with "already had it", the players table with
  the name first and the last code, the calendar with its clock named and the
  link to event pings, and `reminders#event-pings` scrolling to its section.
- Not verified: the site against a running bot (the jobs that outlive their page, the
  unsaved-changes prompts), the
  Ukrainian command descriptions in a real Discord client, and the paused-account mentions
  and DMs in a real server.

### Public sign-up (2026-12-11)

- `tests/test_public_signup.py` (21): the account age from the snowflake, the castle level
  parser, the rules from settings, the switches' defaults and saving; `/api/me` `canAdd`
  for a stranger, a new Discord account, a member and an owner; `POST /api/me/players`
  queues a job only its asker can read; closed sign-up and too-new account refused, owners
  never; an owner's switches (403 to anyone else), a catch-up when codes come back on; the
  owner's filters `public` and `none`; public accounts last in a code run and left out
  while codes are off; the bot's job (castle too low does not use a place, over the limit,
  already added, the switch and the age checked again, the owner exempt).
- Changed: the sign-in tests (`signup_closed` instead of `no_server`; an open sign-up lets
  a visitor of no server in, a closed one only someone who added an account before), the
  `/api/me` shape, the job kinds. The whole suite: 1401 passed. Ruff clean, the site
  type-checks and builds.
- The migration applied on a fresh local CockroachDB (every revision to `20261211160000`).
  Against it, in the browser: a stranger of no server lands on "My accounts" with the rules,
  queues an addition (`202`, the job read back at `/api/me/jobs/{id}`); an owner sees the
  card on the Overview, turns the sign-up off (saved, with who and when), and the stranger
  then sees no **Add** button and why; the owner's filter "Public sign-up" lists the
  account. Not run: an addition by the real bot (no bot against that database).

### Counting only what is shown (2026-12-12)

Production could not be queried for this change, so it was measured on SQLite with 200,000
redemptions, 2,000 accounts and 500 people (best of 3): the six recent codes 48 → 3 ms
(owner) and 27 → 14 ms (a server), one code 48 → 0.6 ms, one person 7.6 → 0.1 ms, the six
latest people 8.3 → 0.4 ms, the owner's count of redemptions 26 → ~0 ms. Tests:
`tests/test_query_scoping.py` (the restricted reads give the numbers of the full ones, for
an owner and a server) and `tests/test_redemption_indexes_migration.py` (the migration
swaps the indexes, runs twice, goes back, and matches the model); the whole suite passes.

### Speed and caching (2026-12-11)

Every GET of the site's pages was timed as an owner against the real database, from inside
the `web` container on the Pi (median of 5, after one warm-up), before and after: an owner's
view of one server 523 → 92 ms, the owner's overview 564 → 259 ms, the server list
211 → ~90 ms, event pings 359 → 118 ms, a server's overview 146 → 94 ms, Calendar, KvK and
Rankings ~130 → 2–3 ms while their copy is fresh. A new database connection measured
~1 s, a reused one ~40 ms; the first version of this change (a read pool of 8) made the
server view 1.3 s because its 12 reads opened overflow connections, hence the pool of 12.
Through Cloudflare: `index.html` is `no-cache`, `/assets/` `immutable` and gzipped by the
process. The main script went from 469 KB to 50 KB plus the 257 KB React file. The
signed-out pages (sign-in, Terms) were opened in a browser; a signed-in page was not
(it needs a Discord sign-in). Tests: `tests/test_api_cache.py`, the new cases in
`test_api_game_data.py`, `test_kvk_service.py` and `test_db_transactions.py`; the whole
suite passes.

### Background work out of the bot (2026-12-09)

Everything ran with `fakeredis` in place of Redis and SQLite in place of the database;
no real Redis, Discord or game server was involved and nothing was deployed.

- `uv run ruff check .` passes; `uv run pytest -q` passes in full.
- `tests/test_site_jobs.py`, `tests/test_site_manager_jobs.py`, `tests/test_api_servers.py`,
  `tests/test_api_manager.py`: the job contract is unchanged on Redis (limits, the pickup
  and running deadlines, progress, the manager check on read, every error code), four
  posts racing for the last place leave exactly one in, each process takes only its own
  kinds, a finished job expires after 7 days, and a missing Redis is a 503 for a job and
  no failure for switching an account on.
- `tests/test_worker.py`: one lease holder at a time, a holder that loses the lease or
  cannot renew it for its whole time stops, a second worker runs nothing until the first
  stops and then starts at once, a worker stopped while it waits leaves the running one's
  lease and report alone; the bot's questions to the worker come back with the answers the
  bot's own runs gave, and without a worker the member is told and the catch-up waits;
  the bot never starts a redemption once the runs are the worker's; `/status` reads the
  worker's report.
- `tests/test_drop_site_jobs_migration.py`: the migration drops the table once, its
  downgrade makes it again with its indexes, and the migrations have one head.
- `docker compose config` accepts `compose.yaml` with the example settings files.
- **Not verified:** the worker against real Discord (the picture of the servers, posting
  over HTTP), the deploy order on the Pi, Redis's append-only file across a real restart,
  and two real workers competing for the lease over a network.
### Game pages and event pings (2026-12-09)

Everything below ran on SQLite. Migration `20261209130000` was run up, again, and down in
a test, not against CockroachDB; neither the bot nor the API was started with the real
settings, and no ping was posted in a real Discord server.

- `uv run ruff check .` passes; `uv run pytest -q` passes in full (1,311 tests);
  `BOT_THEME=classic` card tests pass (75); `npm ci && npm run build` in `web/` passes.
- The Calendar, KvK (with a comparison), Rankings and Reminders (Event pings) pages were
  looked at in a browser, in English and Ukrainian, against a
  local API over SQLite with sample copies (no bot running, so a missing copy stays
  "fetching").
- The power history built alongside was taken out again before release (the bot saw most
  players about once a week, too seldom for a "+X in 7 days" line).

### Fixes after an independent review (2026-12-06)

A read-only review of the server ownership and manager changes found eight faults at the
edges (no hole through which one server reads another's data). Each is fixed with a test.
Everything ran on SQLite in tests; nothing was run against the production database, and
migration `20261206190000`, changed in place because it was applied nowhere, was not
applied either.

- `uv run ruff check .` passes; `uv run pytest` passes in full (1,235 tests; 1,220 before).
- **Cancelling a server's reminder skipped the channel check.** It is now the job
  `reminders.cancel` with the live check a change gets. `tests/test_site_manager_jobs.py`
  (38): a manager who cannot write in the reminder's channel is refused with
  `cannot_post`, as for an edit; a member, an outsider, another server's reminder and a
  foreign channel are refused; who may write there, an admin and an owner outside the
  server cancel; a second cancel is `reminder_gone`. `tests/test_api_manager.py` (41):
  the address queues the job with the reminder's own channel and stops nothing itself, a
  stopped reminder is a 409 at once, and the owner's global cancel is still direct.
- **A game uid match was not "already listed".** `tests/test_guild_rosters_storage.py`
  (18) and `tests/test_site_jobs.py` (19): adding the same player under another Governor
  ID from another server reports it as elsewhere and leaves the row as it was (name, ID,
  paused); its own server's manager still refreshes it.
- **An import refreshed other servers' rows.** Same file: an import in one server leaves
  another server's account untouched and refreshes its own.
- **Membership rows could outlive a departure.** `tests/test_server_membership.py` (16):
  a kick handled as a second task waits behind the join it follows (the test fails with
  the per-server order taken out); a late join, role change or leave writes what the
  server has now; nothing is written for a server the bot left, and a late leave drops
  nothing once the bot is back; a failed write is made good by the new tries (a lost
  delete, a lost insert, a lost leave), three failures in a row are logged, closing
  cancels the tries.
- **A demoted manager read manager jobs.** `tests/test_api_manager.py`: after the role is
  taken away the job answers 403, the owner still reads it, and the same person's
  `players.add` job stays readable. `tests/test_site_manager_jobs.py`: `MANAGER_KINDS`
  is every registered kind but the two a member may ask for.
- **The re-run hour was shared and shown to all servers.** `tests/test_gift_code_rosters.py`
  (41), `tests/test_site_manager_jobs.py`, `tests/test_api_manager.py`: a server inside
  its hour is refused while another server runs the code at once and then has its own
  hour; the stored time survives a restart; another server's state shows no last or next
  run; an owner's run uses up no server's hour; old times are purged.
  `tests/test_server_ownership_migration.py` (6): the table is made once, kept with its
  rows by a second run, dropped by the downgrade, and `gift_codes` gets no column.
- **Job limits were counted without isolation.** `tests/test_site_jobs.py`: the count and
  the insert run in one SERIALIZABLE transaction with retries. SQLite cannot show two
  posts colliding; the test checks that the transaction is asked for.
- **A full pass wrote back a server the bot had left.** `tests/test_server_membership.py`:
  a server left (and one joined) while the pass ran is neither written back nor forgotten.
- The reviewer's three probes (kept outside the repo) were run against the fixed code:
  the demoted manager's read is a 403, the uid collision reports `alreadyElsewhere` with
  the row unchanged, and the import leaves the other server's row as it was.
- **Not verified:** two real posts racing for the last job place on CockroachDB; the order
  of real gateway events under load; the repair tries against a database that is really
  away; the changed migration on CockroachDB; any of it against the running bot.

### Manager features (2026-12-06)

The counts and three statements below are as they were when this was written; the review
fixes above changed them (cancelling is a job, the re-run hour is per server and stored
in `gift_code_reruns`, the second migration adds two columns and that table).

Settings, reminders, alliance import and code re-run for managers, the three fixes, and
three additions asked for by the site's pages. Everything below ran on SQLite in tests.
Nothing was run against the production database: migration `20261206190000` was not
applied, and neither the bot nor the API was started with the real settings.

- `uv run ruff check .` passes; `uv run pytest` passes in full (1,220 tests; 1,128
  before this change).
- `tests/test_api_manager.py` (38): every manager read and change against every role (the
  owner and the server's manager are served; a member of the server gets 403 "Managers
  only"; a manager or member of another server and someone in no server get 404; signed
  out 401; a forged cross-site change 403) and that a refused change queues no job; the
  settings page's shape, that it offers only this server's channels and roles, and who
  may change the manager role; the payload the bot receives for each form; every 422 of
  the settings and reminder forms, including another server's channel and role, also for
  an owner; a server's reminders with times on its clock, legacy reminders found by
  channel, and that another server's reminder cannot be seen, edited or cancelled through
  this server's address; cancelling; progress of a running job and who may read it; the
  per-visitor job limit on these addresses; the re-run state before, inside and after the
  hour, for a manager of each server and for an owner, and the 409.
- `tests/test_site_manager_jobs.py` (36), each job kind against a stand-in bot with real
  services on SQLite: who gets a manager job done (a member, a manager of another server,
  a banned account and a server the bot is not in are refused; a manager by Discord
  permission, by the chosen role, and an owner outside the server are served); settings
  saved through `GuildConfigurationService` with the in-memory copy and the listeners
  updated, each problem code, the manager-role rule, the kingdom check (unknown, calendar
  down, cannot be removed), the calendar post, cleared channels and the `bot_cannot_post`
  warning; reminders created, previewed and edited in the server's timezone, the author's
  and the bot's permissions (cannot post, cannot ping, pings dropped), every form
  refusal, clock changes, another server's or a cancelled reminder; the alliance list;
  an import with its result per account, progress, the server's limit and each refusal of
  the Discord command; the re-run for a server's accounts, the shared hour, the owner's
  exemption, a code the bot does not have, a bot shutting down; each kind stopped by its
  timeout; every result validated against its model in `api/schemas.py`.
- `tests/test_server_settings.py` (11): the planning rules on their own (an unchanged
  form is no change, all-or-nothing, the update-news switch), and the reminder helpers.
- `tests/test_server_membership.py` (11): a full pass that sees no server at all removes
  no member, role or channel and marks no server as left; a pass that sees some servers
  still drops the others; `manages_server` tells Manage Server from the manager role.
- `tests/test_gift_code_rosters.py`: a re-run asked for by name follows the Discord rule,
  and the hour survives a restart of the bot (read from `gift_codes.manager_rerun_at`).
- `tests/test_server_ownership_migration.py` (6): both migrations in order give tables
  equal to the models; the second adds its three columns once, skips tables that are not
  there, and takes them back. **Not run on CockroachDB.**
- `tests/test_api_auth.py`: a Discord account in no server with the bot is sent back with
  `no_server`. `tests/test_api_servers.py` (43): `POST /api/me/players/bulk` changes only
  what the visitor added; a server's player list carries the visitor's role there.
- The Discord commands whose rules moved into `services/` (`/settings`, `/reminders`,
  `/giftadmin import`, `/giftadmin redeem`) keep their own test files, which pass
  unchanged apart from two imports.
- **Not verified:** any of these addresses from a browser or against the running bot; the
  bot's job loop with the new kinds; a settings change reaching a live bot; the calendar
  post, the reminder permissions and the alliance import against real Discord and the
  real data service; the migration on CockroachDB; anything on the Raspberry Pi.

### Server ownership (2026-12-06)

Everything below ran on SQLite in tests. Nothing was run against the production database:
the migration was not applied, and neither the bot nor the API was started with the real
settings.

- `uv run ruff check .` passes; `uv run pytest` passes in full (1,128 tests; 1,040 before
  this change).
- `tests/test_api_servers.py` (41): `/api/me` for each role; each role against every
  server address; a server the visitor is not in, a server the bot left and an id that is
  no server all answer 404, for reads and for changes; no response of server A's
  addresses contains a name, id or count of server B (lists, search, codes, redemptions,
  overview, by id, in a bulk change, photos and photo checks); a member cannot change
  another member's account and a manager can; an owner can everywhere; who-added columns
  are null for a member; body validation; `/api/me/players`; queuing an addition, polling
  it, another visitor's job is a 404, the per-visitor limit is a 429, a job nobody took is
  reported failed; enabling queues one catch-up; the owner's move, its 409 and 404, and
  its 403 for everyone else.
- `tests/test_api.py` (56), `tests/test_api_auth.py` (39), `tests/test_api_pictures.py`
  (19): the owner's global side and its 403 for everyone else; sign-in by membership
  (owner, member, in no server, banned, database failure), the `users` row made at
  sign-in, roles read per request and the 30-second cache; who gets which picture.
- `tests/test_site_jobs.py` (17): the life of a job; a refusal, a crash and an unknown
  kind; pickup and run timeouts, also seen from the site's side with no bot running; a
  bot shutting down; the limits per visitor and overall; at most five running; purge; and
  the two job kinds against a stand-in bot, including someone who left the server, a
  banned account and that the result matches `AddPlayersResult`.
- `tests/test_server_membership.py` (9): `is_server_manager` and `may_manage_account`;
  the bot's pass writes members (bots left out), roles and `bot_can_post`; a manager role
  chosen in settings re-computes `is_manager` at once; an incomplete member list removes
  nobody; leaving a server drops its members.
- `tests/test_server_ownership_migration.py` (4): the revision chain, tables equal to the
  models, nothing backfilled, upgrade and downgrade repeatable. The migration was read
  for CockroachDB (plain `CREATE TABLE`/`ADD COLUMN`, boolean and text defaults as in
  earlier migrations) but **not run on CockroachDB**.
- The bot's side (`tests/test_gift_code_rosters.py`, `test_gift_code_members.py`,
  `test_addalliance_uid_cache.py`, `test_audit_gift_code_ui.py`): rosters list only the
  server's accounts; summaries, live progress and paused-account notices count only the
  server's; a manager's re-run counts and retries only the server's; operators still open
  a whole kingdom.
- **Not verified:** the new addresses in a browser (the pages are being rebuilt and
  `web/src/types.ts` does not match the API yet); the bot's member events against real
  Discord (join, leave, role change, an unavailable server); the job loop in the running
  bot; anything on the Raspberry Pi.

### The first version (2026-12-05)

The roles named below are the two global ones of that version ("History").

- Every read route compared answer by answer with the Worker version on the production
  database (36 addresses: lists, details, filters, paging, search, 404s): identical apart
  from a 20-digit id, which is now a 404 instead of a failed query. Done before roles were
  added; an admin's answers have not changed shape since.
- `tests/test_api.py`: queries, filters, paging, headers, the built site, path traversal;
  what a user is refused (401 without a session, 403 on admin routes); that a user's
  answers contain no Discord ids, names or channels; both admin actions; refusal of a
  change from another site or by a user.
- `tests/test_api_auth.py`: settings; roles following the operator list; valid, expired,
  tampered, unsigned and wrong-kind sessions; the round trip against a stand-in for Discord;
  each failure reason; open-redirect attempts; cookie flags; the development sign-in rules.
- In the browser, the built site served by the API over the tests' sample database: as a
  user (four sections, no owner column, no action buttons, admin pages say "admins only"),
  as an admin (all sections; switching a player's codes off; cancelling a reminder with its
  confirmation), and signed out (the sign-in page, a failure reason, the return address).
  No console errors.
- On the Raspberry Pi through the tunnel: `/healthz` answers `ok`, `/api` answers 401
  without a session, `/auth/login` redirects to Discord with the `__Host-signin` cookie, and
  a real sign-in by a bot operator through Discord ended in an `admin` session (2026-12-06).
- Both languages in the browser over the sample database (2026-12-06): every section, the
  detail drawers and the sign-in page in English; the switch to Ukrainian and back; dates,
  plurals and the page title follow the language.
- Not verified on the live site: a real sign-in by a non-operator account (a `user`), and the
  two admin actions against production data.
