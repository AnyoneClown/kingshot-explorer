# DS Translator Bot

A Discord bot focused on translation, scheduling, player lookup, KVK tracking, and gift code automation.

## Features

- A small command surface: one command per job, picture cards instead of button
  browsers, and a private `/help` whose commands are clickable.
- A gift-code panel with buttons: members add their Governor ID, manage their accounts,
  copy active codes and send in codes the bot has not found yet, without knowing any
  command. `/gift` opens it privately, or the person's accounts once they have one; picking the
  gift-code channel in `/settings` posts it there permanently.
- Multi-server ready: per-server settings in `/settings` (the server's kingdom, the
  gift-code channel, daily event calendar, timezone, bot manager role) and one gift-code list
  redeemed for all servers, of which each server sees and manages the accounts added in it.
- Picture cards instead of walls of text: the event calendar, gift-code results, KvK
  history, KvK comparison, two kingdoms' top alliances and players, the scout report, the
  `/leaderboard` rankings and the
  reminders dashboard are drawn
  as images in one shared style (`services/card_drawing.py`) and attached to their embeds.
  Text on them is large enough to read on a phone without zooming in; a line that does
  not fit is cut or left out rather than shrunk. When a card cannot be drawn or
  attached, the same information is posted as text.
- Kingdom event calendar from kingshot.net as picture cards with the event artwork:
  `/calendar` shows what is running today, what is next, and a timeline of this week and
  the next; a server can have this week's timeline posted every day at 08:00 UTC.
- Event pings: under `/reminders` → **Event pings** (or on the site's
  Reminders page, its one place there) a
  manager picks calendar events, a channel, 5 to 60 minutes and whom to mention (a role, @everyone or
  nobody), and the bot pings before each start and removes the post when the events are over. They go
  through the reminder scheduler: one
  ping per start, also across restarts, none after the event began, and the same rules for
  mentions and channels as `/reminders` ([event calendar](docs/event-calendar.md#event-pings)).
- Update news: after a deploy the bot tells every server what is new, once, in the
  server's chat languages, one after another. The notes are written by hand in
  `assets/update_news.toml` (one `[[update]]` per post, new ones at the bottom): at most three
  lines, one per command, up to 100 characters each. A command in backticks becomes a link
  that opens it. A note can show pictures from `assets/update_news/`, in its kingdom's version
  for a server whose kingdom has one. Until a manager picks a channel in `/settings` or turns
  the news off there, a server gets them in its gift-code channel, and without one in its
  general channel (Discord's system channel, else a channel called `general`). A server that
  is new to the notes, or that just added the bot, never gets the history; one that fell
  behind gets the newest three, and none up to `CLOSED_THROUGH` in `services/update_news.py`.
- Alliance notices: under `/settings` → **Channels**, or on the site's settings page, a
  manager picks one of the kingdom's strongest alliances and a channel. The bot posts that
  alliance's notice from the game there in the server's chat languages, within about ten
  minutes of each change; an original in another language opens with the button under it
  ([alliance notices](docs/kingshot-data-api.md#alliance-notices)). This is the one feature
  that needs `KS_DATA_API_KEY`: without the key nothing is posted.
- KvK news: with a channel picked in the same place, the bot posts the server's KvK as it
  goes, in the server's language: the opponent after the draw with a comparison, the score and
  the top players after each preparation day, that the castle battle is on with who attacks
  and who defends, and its winner
  ([KvK news](docs/game-data-api.md#kvk-news)).
- Two-way chat translation without roles: a server manager picks the server's languages
  in `/settings` (up to three, for example English + Ukrainian), and every chat message
  is translated into each of those languages it is not written in. English is answered in
  Ukrainian, Ukrainian in English, Korean in both. One language (English) translates
  everything else into it; no languages switches chat translation off, and up to 25 channels
  can be left out. What a member writes in a row gets one post, a long message its beginning
  and a button for the rest, and a translation is changed or deleted with its original.
  Translations keep mentions, emoji, links, `inline code` (gift codes, command names) and
  line breaks intact, skip text that needs no translation ("ok", "thanks", emoji, links) and
  cache repeated messages ([how it works](docs/ai-providers.md#chat-translation)).
- **Apps → Translate** on a message (right-click it, or hold it on a phone) shows a private
  translation in the reader's own Discord language. A reply with `!en` or `!t Spanish`
  translates a message for the whole channel. Both also read embeds: gift-code posts, news,
  posts of other bots.
- The bot answers each person in their Discord language, English or Ukrainian: private
  replies, forms, `/help`, errors and the panels opened for one person follow the
  client's language, and the commands' descriptions are shown in Ukrainian to Ukrainian
  clients (the command names stay English). What the bot posts in a channel by itself (gift codes,
  the daily calendar, event pings, KvK news) is in Ukrainian where the chat languages include
  Ukrainian and not English, and in English everywhere else; public answers to a command and
  the picture cards stay English. The bot and the
  [web site](docs/web.md#the-site-and-the-bot-in-two-languages) share one glossary:
  Governor ID / ID правителя, Town Center / Ратуша, Codes on / Коди увімк., gift-code
  panel / панель подарункових кодів, bot owners / власники бота.
- AI translation plus contextual chat replies: Claude when an Anthropic key is set, with
  NVIDIA NIM as the fallback (and the only provider without a key). Mentioning the bot (or
  its own role, which Discord's autocomplete also offers) can
  answer questions from this server's data (reminders, active gift codes,
  a Governor ID lookup, the kingdom's event calendar, the Kingshot knowledge base) through
  read-only tools. When it answers, it also looks at pictures, GIFs and stickers from the
  message, the message it replies to and the recent chat (`CHAT_MAX_IMAGES`, default 4).
- Emoji reactions where AI replies are on: the bot may answer thanks or praise with an
  emoji alone, and now and then reacts to a funny message or to one that talks about it
  (`REACTION_CHANCE`, `REACTION_COOLDOWN_SECONDS`, `REACTIONS_ENABLED`).
- Event scheduling with a self-healing background scheduler, role pings and delivery tracking.
- Player info lookups with a hero card, plus KVK history, comparisons, the date and the
  likely opponents of the next KvK, and the top alliances and players of two kingdoms.
- Gift code polling and auto-redemption for registered players.
- A list of the server's accounts for managers: first the ones the game refuses and the ones
  with codes off, then any other by a search.
- Scout reports (top players with their heroes) and KvK history as picture cards,
  without controls.
- Accounts added later get the codes that are still active.
- Reminders in the server's timezone, with save previews and edit/cancel controls.
- Unified player profile storage in a single players table.
- Clear redemption result categories:
    - Success
    - Already redeemed
    - API rejected
    - Invalid ID

## Gift Code Flow

Gift code support includes:

- One gift-code list for all servers (`registered_players`). An account is listed once,
  with one enabled flag and the Discord user who added it, and a code is redeemed for
  every enabled account whichever server it was added from. Members can enroll up to
  `MAX_SELF_REGISTERED_PLAYERS` (3) accounts of their own; server managers can add more
  and import alliances. Each server holds at most `MAX_PLAYERS_PER_SERVER` (500)
  accounts added by its members and managers; accounts over that limit (older data)
  are left out of redemption. What the bot owners (`ADMIN_USER_IDS`) add is not
  counted.
- Anyone, in a server with the bot or not, can get the codes: they sign in on the
  [web site](docs/web.md) with Discord and add their Governor IDs on "My accounts" (the
  public sign-up). Up to 3 accounts per person, a Discord account at least 30 days old and
  a Town Center of level 10 or higher (`PUBLIC_SIGNUP_*`). The bot's owners can close the
  sign-up to new accounts, or pause the codes of all these accounts, on the site's
  Overview.
- An account belongs to the server it was added from (`added_in_guild_id`). People of a
  server see that server's accounts and nobody else's, in Discord and on the
  [web site](docs/web.md): a member manages the accounts they added, a manager all of the
  server's, a bot owner everything. An account without a server (added before servers
  were recorded) is seen by whoever added it and by the bot owners, who can give it
  to a server on the web site.
- Members manage their own accounts in one place: **My accounts** on the panel lists
  them with the result of the three latest codes and has **Add my ID**,
  **Switch codes off** / **Switch codes on** and **Remove** (with confirmation).
- A player whose alliance a manager imported did not add their account themselves. When they
  type its ID into **Add my ID**, the bot answers with the account's name, whether its codes
  are on and what came of the latest ones, and **My accounts** shows it to them from then on
  (`account_viewers`): to look at only, with **Stop showing**. A person keeps the last three
  such accounts, sees them only while they are in the account's server, and is not told who
  added them. More than three listed IDs at once are a check of a list and are not kept.
- Server rosters for managers. `/giftadmin roster` shows the accounts added in this
  server, whoever of its members added them. Two servers of the same kingdom have two
  rosters; the kingdom chosen in `/settings` plays no part. Bot owners can also open
  every account of a kingdom, from any server, with `/giftadmin roster kingdom:<n>`.
- Who may remove or pause an account: the user who added it, the managers of the server
  it was added from, and bot owners (`services/server_roles.py`, the same rule on the
  web site). `/giftadmin roster` opens with the accounts whose redemptions keep failing
  permanently (at least two of the last five codes, and none reached them) and can switch
  the codes of all of them off after one question.
- An account is on the list once. Adding one that another server (or nobody's) list has says
  that it is already added somewhere else and gets codes if they are switched on there, and
  nothing more: not whether they are.
  An account of another server is left exactly as it is: adding or importing
  it elsewhere neither renames it, nor refreshes it, nor switches it on.
- Polling the upstream gift code source every minute.
  Only codes that are new or changed since the last poll are written to the database.
  Discovery runs independently of redemption, so a new code is recorded even while
  another code is being redeemed. Members can also send in a code with **Submit a code**
  on the panel: it is checked with up to three accounts (the member's own first) and, if
  it works, queued for everyone; one submission per member per minute. Managers do the
  same with `/giftadmin redeem`, without the rate limit. A finished code is run again by
  a server's managers at most once an hour (each server has its own hour; the time is
  stored per code and server, so it survives a restart and the web site shows a server
  when its next run is allowed, and nothing about another server's).
- One kind of run and one kind of report. Every redemption goes through the automatic
  pipeline and ends as the summary card in the gift-code channel; there is no separate
  manual job.
- Active codes for accounts added later. When an account is added, imported or switched
  back on, the codes the source still lists are queued again. Such a re-run skips every
  account with a stored result, so it costs one request per new account and code. The same
  goes for a code a member handed in that the source does not list, among the five latest
  codes and until the game refuses it for everyone; an
  account changed since its failure (switched back on, its ID or kingdom corrected) is
  tried again. It is quiet: it updates the summaries of the servers whose accounts it
  tried and posts nothing new, and when the code has stopped working meanwhile it leaves
  them alone. An account added while a code is running gets one more pass when that run
  ends.
- Running a code again. When a manager enters a code the bot already finished
  (`/giftadmin redeem`, or **Submit a code**), it is redeemed for the enabled accounts
  that do not have it. The manager is told how many of the server's accounts that is,
  the server's accounts whose earlier failure looked final are tried again, and the
  server gets a fresh summary in its gift-code channel (a bot owner's re-run does
  this for every account). One re-run per code per hour for each server; a code whose
  expiry date has passed is not run again. Members
  who enter a known code are told the bot already has it.
- The post about a code has the code as copyable text with its expiry, and one sentence
  that says how many of the server's accounts have the reward. The same post is updated
  while the run goes on; a server whose accounts are all through gets the final sentence
  at once, although the run goes on for others. An account the game has not answered for
  yet is called that, not refused. A result card (picture) under it says how many of the
  accounts have the reward, how many got it now or had it already, how many have no answer
  ("not answered yet" while the bot still tries them, "without an answer" once it is done)
  and how many the game refused, and splits the first number per kingdom when there are two or
  more (the five largest; the rest folded into one row); its description for screen readers
  says how many accounts have the reward. Under the post are the panel's own **Add my ID** and
  **My accounts**, answered in Discord and still working after a restart, and, in a server,
  **All results**, a link to that code's page in the server's part of the site. Where the
  bot lacks **Attach Files**, or the card cannot be drawn, the counts are posted as text
  instead. Cards are drawn by `services/gift_card_renderer.py` with the same drawing code as
  the calendar cards (`services/card_drawing.py`).
- Members' own accounts go first: a run redeems self-registered accounts (owners with
  at most `MAX_SELF_REGISTERED_PLAYERS` accounts on the list), then the accounts added
  in bulk, and the public sign-up's accounts last. The gift-code server allows about 30
  requests a minute from one address: 1,000 accounts take roughly 40 minutes without
  proxies and about 5 minutes with ten (see
  [Gift-code proxies](docs/gift-codes.md#gift-code-proxies)).
- Auto-redeeming new codes for every enabled account on the list. Removing an account
  takes it off the list for every server.
- Resumable runs. New codes are stored as `pending`; each player's result is saved as
  soon as it is known, and every poll resumes pending, unexpired codes, skipping players
  already handled. A restart or deploy mid-run therefore continues where it stopped.
  Auto runs skip players with final failures for the code (invalid ID, kingdom mismatch,
  level or spend requirement); a manager's re-run skips only players who already have it.
  Temporary failures (outage, rate limit, HTTP 5xx, an unreachable player lookup) are
  not final: an auto pass whose probe fails temporarily stops at once, a pass that meets
  six temporary failures in a row ends early, and a pass that ends with temporary
  failures keeps the code pending and retries just those players after 2, 5, 10 and
  then 15 minutes (up to 6 passes, or until the code expires); a pass that settled
  nobody waits 15 minutes. A pass that could not reach everyone does not
  count toward those 6: the code stays pending until it expires, or for 72 hours when
  it has no expiry date. When passes reach every account left and settle nobody for 24
  hours, the code is finished without them. Entering a code is refused while the bot is shutting down.
- Accounts that keep failing are paused. After a completed run, an account whose
  Governor ID or kingdom was rejected on at least 3 of the last 5 codes (including the
  current one) and that none of them reached is disabled. The gift-code channel of
  the server each account was added from gets that server's list with the panel's **My
  accounts** button, mentioning who added each account (only those people are pinged);
  whoever added an account that no channel was told about (no server, or a server without a
  gift-code channel) gets a DM with a **My accounts** link to the site; the bot owners get
  the whole list by DM. A manager of that server switches the account's codes back on in
  `/giftadmin roster`, or whoever added it presses **Switch codes on** under **My
  accounts**, after fixing the ID.
- One job per code: runs and the check of an entered code share a guard, so a code is
  never redeemed twice concurrently.
- Posting summary embeds when at least one auto-redemption succeeds: each server's
  summary (the accounts added in that server) goes to the gift-code channel set in `/settings`, and
  the legacy `AUTO_REDEEM_CHANNELS` receive the global summary (a legacy channel that a
  server also chose in `/settings` gets only that server's summary). While at least a
  minute of a run is left, the same message is posted early with the code, its expiry,
  the progress and about when the run ends; it is refreshed about once a minute and
  becomes the summary. Message IDs are stored, so a restart edits the message instead of
  posting a second one.
- Telling a server without accounts. A server that has a gift-code channel and where nobody
  added an account gets a new code once somebody has received it: the code and an **Add my
  ID** button, no results and no picture. It is one post per code, changed later only when
  the code ends before the run does. The third one in a row says that no more follow until
  somebody adds an account, and none do (`gift_quiet_codes` of the server's settings). A code
  run again is no news, and a server whose accounts all have codes off is told nothing.

The posts in a channel are in the server's language: Ukrainian where the translation
languages chosen in `/settings` have Ukrainian and no English, otherwise English
(`post_locale`). The picture is in English.

## Requirements

- Python 3.11 through 3.13
- A Discord bot token
- Redis, this project's own (`REDIS_URL`): the web site's jobs and the worker's lease.
  Docker Compose starts one; it is never the Redis of another project on the same
  machine.
- CockroachDB (or compatible PostgreSQL setup used by current models/migrations).
  asyncpg connections time out after 15 s when connecting and 60 s per statement
  (`db/session.py`), so a connection left half-open by a network blip fails one
  operation instead of stalling a background loop for minutes.

## Setup

1. Install dependencies.

```bash
uv sync --group dev
```

2. Create a .env file.

```env
DISCORD_TOKEN=your_local_discord_bot_token_here
ADMIN_USER_ID=your_discord_user_id
COCKROACHDB_URL=cockroachdb+asyncpg://postgres:password@host:26257/database-name
NVIDIA_API_KEY=your_nvidia_api_key_here
NVIDIA_BASE_URL=https://integrate.api.nvidia.com/v1
NVIDIA_MODEL=nvidia/nemotron-3.5-super-vl-120b-a12b
NVIDIA_CHAT_MODEL=nvidia/nemotron-3.5-super-vl-120b-a12b
# Optional: Claude answers first, NVIDIA is the fallback (docs/ai-providers.md)
# ANTHROPIC_API_KEY=sk-ant-...
# Game data: players, alliances, rankings, KvK (docs/game-data-api.md)
JEABSLIST_API_TOKEN=your_jeabslist_api_token
# The old game-data API: only alliance notices in Discord still need it
# KS_DATA_API_KEY=your_kingshot_data_api_key
COMMAND_PREFIX=!
AUTO_REDEEM_CHANNELS=123456789012345678,876543210987654321
RANDOM_REPLY_CHANCE=0
RANDOM_REPLY_COOLDOWN_SECONDS=180
CHAT_HISTORY_LIMIT=25
MAX_CHAT_RESPONSE_CHARS=500
LOG_LEVEL=INFO
# This project's Redis, e.g. `docker run -d --name ds-translator-redis -p 127.0.0.1:6390:6379 redis:8.2-alpine`
REDIS_URL=redis://127.0.0.1:6390/0
```

The bot and the worker are two processes and both are needed: the bot
(`uv run python main.py`) holds the Discord connection and answers commands, the worker
(`uv run python worker.py`) runs the gift-code polling and redemption, reminders, the daily
calendar post, alliance notices, KvK news and the update news, posting to Discord over HTTP with the same token.
Only one worker runs at a time (a lease in Redis); a second one waits. See
[docs/web.md](docs/web.md#background-work-the-worker-and-redis).

Use `ADMIN_USER_IDS=123,456` instead of `ADMIN_USER_ID` if multiple Discord users should be bot owners.

The bot, the site and migrations verify the database's TLS certificate and host name
(certifi's list of authorities, which signs CockroachDB Cloud's certificates). A database
on `localhost` is reached without TLS; add `?ssl=...` (asyncpg) or `?sslmode=...` to the URL
to choose yourself.

Optional settings (defaults in parentheses): `BANNED_PLAYERS` (Discord user IDs the bot
ignores), `MAX_SELF_REGISTERED_PLAYERS` (3), `MAX_PLAYERS_PER_SERVER` (500),
`LLM_TIMEOUT_SECONDS` (30), `CHAT_USER_COOLDOWN_SECONDS` (10),
`KINGSHOT_RAG_MAX_DISTANCE` (0.7) and `TRANSLATION_LOG_RETENTION_DAYS` (30; `0` keeps
stored translation text forever). See `.env.local.example`.

Gift-code redemption can also go through HTTP proxies, each with its own budget of 30
requests per minute: `GIFT_PROXY_URLS` (comma-separated `http://user:pass@host:port`)
and/or `GIFT_PROXY_LIST_URL` (a downloadable `ip:port:user:pass` list such as Webshare's,
read again every hour). The bot's own address is always used as well. See
[docs/gift-codes.md](docs/gift-codes.md#gift-code-proxies).

The picture cards and embeds wear a Christmas look from 1 December to 7 January (UTC) and the
everyday dark one for the rest of the year, without a restart. `BOT_THEME` fixes one of them:
`christmas` hangs a string of lights over the cards, with a little snow in the header, and
switches embeds to holly green, berry red, gold and frost blue, with pine (`0x3E7D63`) as the
neutral accent so it shows in Discord's light theme too; `classic` is the everyday look.

`TRANSLATOR_ROLE` (`Translator`) is a leftover of role-based translation. It is read only
to carry a server over: a server that has not chosen its languages yet gets English
translation for everyone if that role exists there and somebody has it, and no chat
translation otherwise. After that the role is not used and can be deleted.

## Permissions

The bot uses three access levels, enforced by `handlers/permissions.py`:

- **Bot owners** (`ADMIN_USER_ID` / `ADMIN_USER_IDS`; "власники бота") can do everything, including
  managing the gift-code accounts of every server.
- **Server managers** manage the bot inside one server: members with **Manage Server**
  or **Administrator**, members with the bot manager role chosen in `/settings`, and
  bot owners. They configure the server, create/edit/cancel reminders, start/stop
  alliance tracking, import alliances, run redemptions (for everyone on the shared
  list) and manage the gift-code accounts added in their server.
- **Members** use everything else: lookups, reports, translation, AI replies, and
  enrolling a few of their own accounts for gift codes.

The [web site](docs/web.md) has the same three levels (there called owner, manager and
member). The bot writes who is in each server and who manages it into the database;
both sides decide "manager" with one function, `services/server_roles.py`. A server's
managers can also do there what `/settings`, `/reminders`, `/giftadmin import` and a
re-run with `/giftadmin redeem` do in Discord: the site hands each request to the bot,
which checks the manager against Discord again and runs the same rules
(`services/server_settings.py`, `services/reminder_rules.py`, the gift-code handler).
Event pings are set the same way. Every member of a server also sees its kingdom's
event calendar, KvK record and comparison, and the rankings there: copies the bot
fetched, never a request from the site to the game.

Manager-only slash commands are hidden from members by default
(`default_permissions(manage_guild=True)`); a server can expose them to the manager
role in **Server Settings → Integrations**. The bot re-checks access on every action,
so hiding is a convenience, not the guard. Messages generated from user or model text
can never ping `@everyone`, `@here` or roles; only reminders opt in to pings.

3. Run migrations.

```bash
uv run alembic upgrade head
```

4. Start the bot.

```bash
uv run python main.py
```

## Docker

Docker uses one Compose file with five services:

- `redis` is this project's own Redis (no published port, append-only file, 64 MB): the
  web site's jobs, the worker's lease and its report for `/status`. Everything else waits
  until it answers.
- `migrate` is a one-off service that runs `alembic upgrade head` with `.env.local`; the
  bot, the worker and the site start only after it succeeds.
- `translator-bot-local` uses `.env.local` and runs the bot: the Discord connection,
  commands, translation, chat and the site's jobs. It shuts down gracefully on
  `docker stop` (SIGTERM, 30 s grace period).
- `worker` uses `.env.local` too and runs the background work: gift-code polling and
  redemption, reminders, the daily calendar post, alliance notices, KvK news and the bot news. It posts to Discord
  over HTTP and starts after the bot. On `docker stop` (40 s grace period) gift-code
  progress is saved and the lease is given up, so the next worker starts at once.
- `web` runs the web site and its API from the same image on `127.0.0.1:8100`
  ([docs/web.md](docs/web.md)). Visitors sign in with Discord and see the servers they
  share with the bot: a member manages the gift-code accounts they added, a manager all
  of the server's plus the server's settings, reminders, alliance import and code
  re-runs, a bot owner everything. Until the `WEB_DISCORD_*` settings and
  `WEB_PUBLIC_URL` are set, nobody can sign in.

Container logs are rotated by Docker (`json-file`, 10 MB × 3 files per container) and
start empty whenever the container is recreated. The bot, the worker and the site also
write a rotating file log (`/app/logs/<instance>.log`, 10 MB × 6 files) to the `bot-logs`,
`worker-logs` and `web-logs` volumes, which survive rebuilds:
`docker compose exec translator-bot-local tail -n 200 /app/logs/local.log`,
`docker compose exec worker tail -n 200 /app/logs/worker.log` and
`docker compose exec web tail -n 200 /app/logs/web.log`. The bot logs each slash command
(name, user and server ids, never the arguments). Answers the gift-code API gives by
design (used, expired, "retry later") and each retry are INFO; what stayed failed after
a pass is a WARNING.

Create the real env file from the committed example:

```bash
cp .env.local.example .env.local
```

Start the bot:

```bash
docker compose -f compose.yaml up --build
```

Start in the background:

```bash
docker compose -f compose.yaml up -d --build
```

Start only the bot, or only the worker:

```bash
docker compose -f compose.yaml up -d --build translator-bot-local
docker compose -f compose.yaml up -d --build worker
```

Common commands:

```bash
docker compose -f compose.yaml logs -f translator-bot-local
docker compose -f compose.yaml logs -f worker
docker compose -f compose.yaml restart translator-bot-local
docker compose -f compose.yaml stop translator-bot-local
```

### Getting data back

Which copies of the database exist, and how to bring back rows or the whole database:
[docs/database.md](docs/database.md).

## Commands Overview

The bot registers slash commands through handler modules in handlers/.

Gift code related commands:

- `/gift` (everyone) opens **My accounts** privately for whoever has an account to see, with
  **Add my ID**, **Active codes** and **Submit a code** below. Everybody else gets the
  gift-code panel: the same three buttons and **My accounts**. There are no subcommands.
- **My accounts** shows each of the person's accounts, from every server, with what came of
  the last three codes: received, not received with the reason, or no result yet. Up to
  four accounts have their own buttons to switch codes off or on and to remove the
  account; a longer list has one menu and one pair of buttons. It lists the first ten,
  the menu holds 25, and **Open on the site** opens all of them. The heading says how many of
  the allowed accounts are used; at the limit **Add my ID** is off. The message works for ten
  minutes after the last press, its bottom row for as long as the message is there.
- **Add my ID** takes one ID or several with commas. When an ID is wrong, or could not be
  checked, **Try again** opens the form with it filled in.
- **Active codes** has each code once with its expiry, so it can be copied on a phone, and a
  link to the game's own page for redeeming.
- The same panel stands permanently in the server's gift-code channel. It is posted when a
  manager picks the channel, in the setup form, in `/settings` or on the site, and pinned
  where the bot has **Pin Messages** (the manager is asked to pin it otherwise); another
  channel moves it, and clearing the channel removes it. When it is missing (someone
  deleted it), `/settings` → **Channels** has **Post the gift-code panel**. Its buttons keep
  working after restarts.
  A panel an older bot posted, or one whose server has changed its language since, becomes today's
  when somebody presses one of its buttons (`refresh_panel` in `handlers/gift_panel.py`).
- `/giftadmin redeem gift_code:<code>` (managers; "Redeem a gift code for every account
  with codes on") hands the bot a code: a new one is
  checked and queued for every enabled account, a finished one is run again for the
  accounts without it (see Gift Code Flow). The field suggests the bot's codes that still
  work and takes any other text.
- `/giftadmin import alliance:<choice> [kingdom:<number>]` (managers; without `kingdom` it
  is the server's kingdom from `/settings`). The suggestions are the kingdom's 100 strongest
  alliances and can be searched by name, tag or alliance ID; tags are case-sensitive, as in
  the game, and an alliance Jeabslist has no name for is found by its ID. The members' Governor
  IDs come from Jeabslist. For an alliance nobody has looked up there before they arrive over a
  few minutes: the import waits up to five, adds the members who have an ID and says how many had
  none yet. The progress is shown privately to the manager; the channel gets one line saying how
  many players get the codes from now on.
- `/giftadmin roster` (managers) opens the accounts added in this server (bot owners
  only: `kingdom:<n>` for every account of a kingdom, from any server) with the ones that need
  attention: those the game refuses, with **Switch codes off for these**, and those with codes
  off. **Find a player** searches by name or ID and shows each match with **Switch codes on /
  off** and **Remove**; an empty search lists every account page by page. **All accounts** opens
  the table on the site.

Gift-code redemption normally uses each Governor ID's kingdom cached in the database.
If Century Games rejects that player/kingdom pair after a transfer, the bot refreshes the
player through Jeabslist and retries once with the new kingdom. When that lookup cannot be
answered, the account is tried again later; only an unknown player is a final failure.
It validates a code with one player before starting bounded bulk batches, so expired,
unknown, or globally exhausted codes do not produce hundreds of redundant requests.
A new code that nobody received is not announced (a manager who runs a code again always gets
the summary). Whoever enters a code is told in their language why the game refuses it: it does not
know the code, the code has expired, or its claim limit is reached. When the game refuses only
the accounts the code was tried on, the answer says it is not clear whether the code works and
links to the game's own page.
Century Games advertises a 30-request-per-minute limit, so requests are globally paced
with at least two seconds between starts. Each request is attempted once by the API
client; the only retry layer is `GiftRedemptionService.redeem_with_retries`. An
already-claimed code is reported as already claimed, not as a failed redemption.

Additional commands are provided by translation, event, player info, KVK, and database handlers.

- When the bot joins a server it posts two sentences and **Set up** (managers only; it works
  after a restart too) in the server's system channel, or the first one where it may write.
  The button opens one form: the kingdom, one channel for the codes and the events, and the chat languages. It is saved with
  the same checks as `/settings`; the gift-code panel and this week's calendar appear in the channel
  at once, and the welcome turns into one line that says what is on. A wrong kingdom, or a
  failure while saving, keeps the form as it was filled in. In a server that is set up already (the bot was added again) the
  welcome is that one line from the start (`handlers/server_setup.py`).
- `/settings` is the server managers' settings: one private message with a summary in
  sentences and three screens, each with **Back**. **Channels** has the gift codes, the daily
  event calendar, the KvK news, the alliance notices, the bot news and a button to the event
  pings; **Chat** the translation languages, the channels without translation and the AI
  replies; **General** the kingdom, the time zone and the manager role (only members with
  Manage Server can change that one). A channel in a menu means on, an empty menu means off.
  Channels closed to the bot are named together at the top, with the permissions that are
  missing. While there is no kingdom the summary has **Set up**, the form of the welcome. A
  button opens the same settings on the site.
- A command that needs a kingdom in a server without one offers a manager **Set the kingdom**
  and goes on with it once it is saved; everyone else is told to name one, for example
  `/kvk kingdom:830`.
- `/player [governor_id]` takes a Governor ID or a name, and shows the caller's own account (the
  first of the gift-code list) when left empty. For somebody who added none, the accounts they
  asked about in `/gift`, added by somebody else, count as their own here and on `/leaderboard`.
  While somebody types it suggests their own accounts and then the players named in the rankings
  of the server's kingdom that the bot has in memory (`handlers/player_search.py`): after a
  restart, until a ranking is opened, that is their own accounts only. The post shows the player's alliance and kingdom, power and kills,
  Town Center and VIP levels, the stages of the Mystic Trial with the place when it is in the
  kingdom's top 100, and the Governor ID, above a picture of their heroes (portraits, stars,
  levels, weapons, and gear with its quality, enhancement and mastery). The heroes are the last
  ones Jeabslist has stored, and the message says of which day. What is hidden or unknown is left
  out. The governor gear row is drawn when the bot has a
  picture of at least one item worn, which it has for the lowest levels only; the other slots
  are silhouettes. When Jeabslist is unavailable the bot says so instead of reporting the
  player as not found.
- `/scout [kingdom] [top]` posts the top Mystic Trial players of a kingdom as picture cards:
  rank, alliance tag and name, Town Center level, power and trial stages, and under each
  player the five heroes Jeabslist has stored, with stars, the exclusive weapon with its level
  and the hero gear with its quality and enhancement level. The message says how old
  the oldest of them is and lists the Governor IDs. `top` is 1 to 10 players and 5 when left empty; a picture holds three
  players at most, so a top 5 is two pictures in one message. It has no controls; `/player` opens a
  profile and `/leaderboard` the full ranking. Town Center, power and the heroes come from one profile
  request per player (started together, 8 seconds at most). When one does not load, the power is
  the ranking's, and a player without heroes says so. Governor gear is not shown.
- `/leaderboard` shows a kingdom's rankings as a picture card: Personal Power, Kill Count,
  Alliance Power, Town Center Level, Transfer Score, the power of troops, heroes, hero gear,
  governor gear, governor charms, pets and masters, Island Prosperity, Rebel Conquest, Mystic
  Trial and the six trial towers. `board` picks the ranking (Personal Power by default): it
  suggests the running events first and then the rankings, 25 in all, and finds the rest and the
  ended events by the text typed, in English or Ukrainian. Text that fits one of them works
  without picking it. `kingdom` is the kingdom (this server's kingdom when left empty). The panel
  holds the top 100 in pages of 15, and a menu switches the ranking in the same public message. A
  second menu, **Choose an event**, has the rankings of the special events that run now or ended
  lately, with the time they were read and the score of the 200th place where it is known; it is
  left out when there are none. The caller is told privately where their own accounts stand, three
  at most. Anyone else who presses a control gets a private copy at the same ranking and page, in
  their language. When the panel expires, its menus and buttons are removed. In a server, an
  **Open on the site** link follows the ranking shown, for the server's own kingdom (the site shows
  no other kingdom). Jeabslist reads a ranking in the game once a day at most: the line under the card says
  when, and the bot keeps an answer for 30 minutes. Tower scores are shown without the game's
  tower offset and Town Center levels above 30 as Truegold levels (`TG8`). A player whose name is
  unknown or cannot be drawn is shown by Governor ID, and an alliance without a name by its ID.
- `/kvk [kingdom] [opponent]` is one command. With one kingdom it posts the history card: the
  castle and preparation records, the castle streak, the latest matches, ten at most (won,
  lost, or a dash when the result is not known) and how many castles were taken and held. The
  title and the text above it are about what goes on now:
  - an opponent is drawn: who it is, when the preparation starts and when the battle is;
  - the preparation: its day, both kingdoms' points, who won which days, the kingdom's first
    players of the last day, and when the battle is;
  - the castle battle: who attacks, who defends and until when (nobody is called the attacker
    before the game names the host), and the points of the preparation; once its winner is known,
    who won, also before the battle's time is up;
  - between two KvKs: when the next opponent is drawn, the preparation and the battle after it, the
    five kingdoms closest in strength, and how the last KvK ended. While the next one cannot be
    foretold, the last KvK is the title.

  These come from Jeabslist, and the worker keeps them for the servers' kingdoms
  ([KvK details](docs/game-data-api.md#kvk-details)); without them one sentence tells the last
  match, or the day of a castle battle still ahead. For a kingdom without recorded matches the
  title says so, over the empty card.

  With an opponent the text says how often the two met before (a KvK that is drawn or running does
  not count), who won the castle and the preparation, and how the last meeting ended, and the
  comparison card compares their whole records by the share won: castle battles, preparation,
  castles captured and castles defended. While the option is typed, the opponent of the running or
  next KvK is offered first ("K914, this KvK"). The button **Top alliances and players** posts two cards for both kingdoms, the top alliances by power and the top players by
  power and kills, with the castles each kingdom took and lost in KvK. It works for as long as its
  message, also after a restart; pressed by someone else, it answers privately in their language. A
  part that failed says that it did not load, and when no ranking did, that is said privately and
  nothing is posted; results are cached for 10 minutes. For the server's
  own kingdom, the history and the comparison carry an **Open on the site** link to the server's
  KvK page (with the opponent filled in for a comparison).
- `/player`, `/kvk` with its button, `/scout` and `/leaderboard` say what went wrong (a wrong
  kingdom number, a player not found, an empty ranking, a source that is down) privately to
  whoever asked; only results are posted in the channel.
- `kingdom` is optional in `/scout`, `/kvk`, `/leaderboard` and `/calendar`: left empty,
  the server's kingdom from `/settings` is used.
- `/status` tells everyone in one sentence whether everything works or which features do
  not. A server manager also reads which of the server's channels the bot cannot post in, and
  why. The bot owners also read why a feature is down (the database, the game data API, the
  worker's background loops from the report it writes to Redis), which AI provider answers,
  what it cost since the start, and the three commands used most in the last 30 days.
  Usage is stored as one counter per command, server and UTC day (`command_usage_daily`,
  kept 180 days), without user data.
- The bot owners (`ADMIN_USER_IDS`) get a private message when something stays broken, and
  another when it is over (`handlers/owner_alerts.py`, checked every 5 minutes): the worker
  is gone or one of its loops stopped (10 minutes), the game data API is down, refuses the
  token or the plan, or has no requests left for the day (1 hour), kingshot.net has not given the
  list of codes for 2 hours, or a gift code is still not redeemed for everyone after 3 hours. A
  restart does not repeat a message. When the bot itself is down nobody is told.

After an update, apply the database migrations before starting the bot. For Docker:

```bash
docker compose build translator-bot-local
docker compose run --rm --no-deps translator-bot-local alembic upgrade head
docker compose up -d translator-bot-local worker
```

### Interactive workflows

- The whole surface: `/gift` for everyone, `/giftadmin redeem|import|roster` for
  server managers (hidden from members, because Discord hides whole commands, not
  subcommands), `/kvk`, `/player`, `/scout`, `/leaderboard`, `/calendar`, `/reminders`,
  `/settings`, `/status`, `/help`.
- `/kvk` draws a kingdom's history as a card and a comparison as a card with one row per
  metric and the better side highlighted; the button under a comparison draws top alliances, top
  power and top kills of both kingdoms in two columns; `/scout` draws its
  report with the players' heroes (`services/scout_card_renderer.py`) and
  `/leaderboard` any ranking or event.
  Player and alliance names are drawn in Latin, Cyrillic, Greek, Chinese, Japanese,
  Korean and Thai; characters outside those (emoji, Arabic and other scripts that need
  shaping) are left out, and a name with none left gives way to the alliance tag and the
  player's ID.
- `/help` is one private screen: a line for each command, as a clickable mention that opens
  the real command (plain text when Discord's command IDs are not known yet), what the bot
  does in the chat as far as it is on in this server (answers to a mention, the translation
  languages), and a button that opens the site. Manager commands are listed for server managers only, and it is in
  Ukrainian for a Ukrainian Discord client. The old prefix `!help` only points to `/help`. Links to the site use `WEB_PUBLIC_URL` when the bot has
  it, else https://kingshot.anyoneclown.com.
- `/calendar [kingdom]` posts what is on today in the kingdom (data: kingshot.net) as picture
  cards, with today's starts and ends on each reader's clock and the countdowns to the KvK and the
  transfer, whose group and power limit it names (data: Jeabslist). Without a kingdom it uses the
  server's kingdom. The buttons **This week** and **Next week** under it open a private copy in the
  reader's language and never expire, like those under the daily post. Under
  `/settings` → **Channels**, pick a channel for the **daily event calendar** (it needs the server's
  kingdom) to have this week's timeline posted every day at 08:00 UTC, in place of the post of the
  day before; the first one is posted right away. The bot needs **Attach Files** in that channel for
  the pictures (without it the post is text). See [event calendar](docs/event-calendar.md).
- `/reminders` is the one reminders command. It answers privately, in the reader's language, with the
  selected reminder: its whole text, the exact time in the reader's own zone, whom it mentions and what
  went wrong the last time. Beside it is a picture of the channel's reminders, also when there is only
  one: a strip of the next seven days with a mark per reminder and up to eight rows around the
  selected one, with times in UTC and the repeat; it is redrawn when another reminder is selected.
  Server managers get **Create reminder**, **Edit reminder** and **Cancel reminder** (with
  confirmation); a channel without reminders still offers **Create reminder**. A ping before a
  calendar event is named by its events and says where it is set: here a manager can only cancel this
  one ping. In a server the panel also has **Event pings**.
- The reminder form has the date and time, the message, up to five roles to mention and an optional
  repeat of 1 to 365 days. Without a role nobody is mentioned; @everyone is in the same menu. The time
  is typed as people write it, in the server's timezone from `/settings` (a city from its menu, or one typed as a
  city, `Europe/Kyiv` or `UTC+2`; UTC until one is set):
  `20:00` (the next one), `31.12 20:00`, `31.12.2026 20:00` or `2026-12-31 20:00`. A day without a year
  is this year's, or the next year's when it is more than 30 days ago. When something cannot be saved,
  a private message says what, with one button that opens the form again as it was filled in.
- The preview is the post as the channel will read it, with the date, the repeat and any warning under
  it. Nothing is saved until **Save reminder**. A channel where the bot or the author cannot post is
  refused. The mentions follow the author's own rights: a role or @everyone they may not mention in
  the channel is left out, also when they edit somebody else's reminder, and the preview says so. It
  also warns when the bot may not mention them there (without **Mention @everyone, @here and All
  Roles** it can only mention roles that anyone may). Recurring reminders keep the same UTC time;
  local time may change with daylight saving. Ambiguous or nonexistent local times must be corrected
  before saving.

Reminder delivery: the scheduler runs every minute and survives errors (a failing
channel or a database hiccup no longer stops all reminders). A reminder is consumed only
after its send is attempted; temporary Discord errors are retried for up to 30 minutes
(an answer that was lost on the way does not ping twice: every attempt carries the same
nonce), missing channels or permissions are recorded and skipped. A pass runs right after
each full minute. Reminders of a server the bot was removed from wait until it is added
again. After downtime, one-time
reminders more than 30 minutes overdue are marked missed instead of firing late, and
recurring ones skip to their next occurrence. The roles of a reminder are stored by ID, so a renamed one
keeps working. A reminder stored without any choice, from before the form had one, mentions
`@everyone`. The post of an event ping is removed when its events are over; a reminder somebody
wrote stays.

Interactive panels belong to the person who opened them; anyone else who presses a
control on a public panel (`/leaderboard`) gets their own private copy of it in the same state
instead of a refusal. Panels stay active for 15 minutes; then the controls of a public one are
removed, those of a private one disabled, and a link to the site keeps working. Rerun the
command to open a fresh panel. Missing data is labeled unavailable,
and status messages use both text and color.

## Project Layout

```text
config/      Runtime configuration and logging setup
db/          SQLAlchemy models and session management
handlers/    Discord command/event handlers
services/    Service layer and API integrations
alembic/     Database migrations
images/      Game artwork for rendered cards (heroes, gear, event icons)
assets/      Fonts for rendered cards
main.py      The bot: the Discord connection and commands
worker.py    The worker: gift codes, reminders, the daily calendar, alliance notices, KvK news, update news
```

Gift codes are one handler, `GiftCodeHandler`, written as five modules in `handlers/`:

| Module | What it holds |
|---|---|
| `gift_code_handler.py` | the commands, code polling and the automatic redemption runs (run by the worker) |
| `gift_announcements.py` | the run summaries posted in the servers' channels |
| `gift_members.py` | the `/gift` panel, "My accounts", active codes, entering a code |
| `gift_roster.py` | adding accounts, `/giftadmin roster`, removing, switching codes on and off |
| `gift_alliances.py` | `/giftadmin import`: the alliance directory and the import |

`gift_common.py` has their shared constants and `gift_panel.py` the panel's buttons.
The worker runs the polling and the runs; the bot's handler asks it through Redis
(`gift_runs.py`) for whatever touches a run: a code entered in Discord, a code run again,
the active codes for accounts added just now.

## Notes

- OCR functionality has been removed from this project.
- Keep AUTO_REDEEM_CHANNELS empty if you do not want the global announcement; servers
  choose their own gift-code channel in `/settings`.
- Stored translation text (`translation_logs`) is purged daily after
  `TRANSLATION_LOG_RETENTION_DAYS` (default 30).
- `/settings` can turn contextual AI replies on or off for a server: the bot answers mentions and
  replies, and joins the chat by itself only when `RANDOM_REPLY_CHANCE` is above 0.
- Banned Discord users (`BANNED_PLAYERS`) are ignored by slash commands, buttons, translation and AI replies.

With `ANTHROPIC_API_KEY` set, translation uses `ANTHROPIC_MODEL` (default
`claude-haiku-5-5`) and replies to mentions use `ANTHROPIC_CHAT_MODEL` (default
`claude-sonnet-5-5`, with the same read-only tools). When Claude's credit is used up, its
key or model is rejected, or it keeps failing, the NVIDIA models below answer instead and
Claude is tried again later; `/status` tells the bot owners which provider is answering and
what it cost. See [AI providers](docs/ai-providers.md). Embeddings for the
knowledge base always use NVIDIA.

On NVIDIA, contextual replies use the OpenAI SDK against the NIM endpoint, streaming
`NVIDIA_CHAT_MODEL` (default `nvidia/nemotron-3.5-super-vl-120b-a12b`) with thinking
enabled via `chat_template_kwargs`, temperature `1`, top-p `0.95`, seed `42` and a
4,096-token ceiling. Internal reasoning is discarded; only final answer content is
posted to Discord. Direct mentions may use read-only, server-scoped tools through
`NVIDIA_MODEL` (parallel tool calls enabled); if the API rejects tool calls the bot falls
back to a plain reply. Direct mentions and replies retry with thinking disabled if
generation fails or returns no usable answer. Temporary provider errors (timeouts,
connection errors, 429, 5xx) allow up to four attempts with 2-, 4- and 8-second backoff;
empty or malformed answers allow two attempts; permanent HTTP errors are not retried.
Each stream is limited to 30 seconds and the complete reply to 60 seconds. If all
attempts fail, the bot says so in the language of the question.
Stream summaries log stop reasons and token usage for diagnosis. See
[contextual chat recovery](docs/contextual-chat.md) for details. Random replies first
pass a cheap yes/no check on `NVIDIA_MODEL` and get a single attempt. A member's next
question waits until `CHAT_USER_COOLDOWN_SECONDS` (default 10) have passed since the last
one, and at most two model requests run at once. `NVIDIA_MODEL` controls translation and KingShot RAG requests
and defaults to the same Nemotron 3.5 Super VL model; these short requests (and the
random-reply check) disable thinking to reserve their completion budget for the answer.
The chat persona favors concise, context-specific dry humor and playful sarcasm while
avoiding hostile teasing, sensitive topics, and generic bot-like filler.
Discord user, role, and channel mentions are resolved to readable names before the current
message, reply target, and recent conversation history are sent to the chat model.

## License

MIT
