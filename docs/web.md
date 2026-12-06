# Web site and its API

A web site over the bot's data at `https://kingshot.anyoneclown.com`. Visitors sign in with
Discord; most of them may only look, the bot's operators may also change a few things. It is the
first step of splitting the repository into one backend with several clients:

- `api/` — the backend's HTTP side: a FastAPI application over the same `db/` models (and,
  as they move out of `handlers/`, the same `services/`) the bot uses.
- `web/` — the site (React, Vite), a client of that API.
- The Discord bot stays a client of the same code in-process: it imports `services/` and
  `db/` directly and does not go through HTTP.

The API and the bot are separate processes built from one Docker image. The site is built
into the image and served by the API, so one container holds the whole web side.

## What it shows

Every visitor signs in with Discord and gets one of two roles (see "Sign-in and roles").

| Section | A `user` sees | An `admin` also gets |
|---|---|---|
| Overview | Players and codes totals, redemptions per day for 30 days, newest codes | Users, servers and reminders totals, commands used, failing reminders, who was in the bot recently |
| Players (`registered_players`) | Search by name or id, kingdom and state filters, paging; detail: redemption history | Who added the player, search by that person; **switch code redemption for the player on or off** |
| Codes (`gift_codes`, `gift_code_redemptions`) | Result per code, failures by error code | Channels where the bot announced the code |
| Redemptions (`gift_code_redemptions`) | The full log with filters by code, player, result and error code | The same |
| Users (`users`) | Nothing | Everyone who used the bot; detail: added players, last translations, servers seen |
| Servers (`discord_guilds`, `discord_channels`, `guild_configurations`, `command_usage_daily`) | Nothing | Every server the bot is in, by name and icon; its settings, channels and command usage |
| Reminders (`scheduled_reminders`) | Nothing | Schedule, state and last error; **cancel a reminder** |
| Translations (`translation_logs`) | Nothing | The newest 500 entries with the original and translated text |

`Cmd/Ctrl+K` (or `/`) opens one search: over players and codes for a user, and also over
users and servers for an admin.

The rule behind the split: a user sees game data (player names, kingdoms, codes, what the
game answered), which the bot already shows to any member in Discord. Everything about
Discord accounts and servers (names, ids, who added what, settings, reminders, message
text) is for admins.

`/terms` and `/privacy` (`web/src/pages/Legal.tsx`) are open without sign-in: the Discord
application's page links to them. Their contact address `kingshot@anyoneclown.com` is a
Cloudflare Email Routing rule on the `anyoneclown.com` zone that forwards to the operator's
mailbox. The privacy text describes what `db/models.py` stores and which providers receive
data (docs/ai-providers.md): change it when that changes.

The UI is in English by default. A switch in the top bar (and on the sign-in page) changes
it to Ukrainian; the choice is remembered in the browser.

## Names and pictures

The site shows servers and channels by their Discord names, users with their Discord
avatars, servers with their icons and players with the photo they uploaded in the game. The
site never asks Discord or the game for any of it: the bot writes names into the database
and downloads pictures into a folder on the Pi (the `pictures` volume), and the API serves
them from there at the site's own address.

| What | Stored in | Written by |
|---|---|---|
| Server name, icon hash, member count, whether the bot is still there | `discord_guilds` | The bot (`services/discord_directory_service.py`): a full pass when it is ready and every 6 hours, plus `on_guild_join`/`remove`/`update` |
| Channels (no threads): name, kind, category, position | `discord_channels` | The same pass, plus `on_guild_channel_create`/`update`/`delete` |
| A user's avatar hash | `users.avatar_hash` | The same pass for users in `users` the bot can see, plus `on_user_update` |
| A player's uploaded photo | `registered_players.avatar_url`, `avatar_checked_at`, `avatar_wanted_at` | Every profile the bot fetches (adding a player, `/player`, alliance imports, a redemption lookup), and `services/player_avatar_service.py`: every 5 minutes up to 20 players opened on the site (see "Fresh photos on demand"), and every 30 minutes 40 players never checked or checked over 7 days ago; one request each, 1.5 s apart, stopping at the first 429/5xx |

- A server the bot leaves keeps its row (`bot_present` false) so old logs keep a name; its
  channels are dropped. Servers are listed when the bot is in them, even before any setting
  or command.
- Saving an avatar does not change `users.last_seen`, and saving a photo does not change
  `registered_players.updated_at`: neither is activity.
- The KingShot Data API's profile has `avatar_url` (on `got-global-avatar.akamaized.net`)
  only for a player who uploaded a photo. Everyone else has the game's own portrait, given
  only as a number (`image`); the site has no pictures for those numbers and shows the
  first letter of the name.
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
  0.2 s apart; a picture that does not download (404, not an image, over 2 MB) is tried
  again a day later.
- **A new version replaces the old file**; a user back to Discord's default avatar, a
  server without an icon, a player without a photo or a row that is gone loses its folder.
  A file is written under a temporary name and renamed, so the site never serves half of
  one.
- **Addresses come only from the database**: a Discord hash that must look like one, a
  photo URL on the game's host over https. Folder and file names must be letters, digits,
  `_` or `-`.
- **The site asks no one.** `/api/users/{id}/avatar?v={hash}`, `/api/servers/{id}/icon?v=`
  and `/api/players/{id}/photo?v=` name a file; the API answers from disk with no database
  query and no outgoing request. The browser keeps a picture for 30 days
  (`private, immutable`), since a new version is a new address. A file not yet downloaded
  is a 404 and the page shows the first letter of the name.
- **Size.** About 20 KB a picture (a game photo measured 22 KB; Discord serves avatars at
  128 px), so 10,000 pictures are about 200 MB. The folder can be deleted at any time: the
  next passes download everything again.

Discord avatars and server icons are for admins, like names; a player's photo is game data,
open to every signed-in visitor.

### Fresh photos on demand

A player changes their photo in the game whenever they like, and the weekly check would
show the old one for days. So a player someone looks at is checked sooner:

- **`/player`** fetches the profile anyway: the bot stores its photo and, for a player on
  the list, downloads it at once.
- **Opening a player on the site** sends `POST /api/players/{id}/photo-check` to the API,
  nowhere else (the page still makes no request outside the site). The API only sets
  `registered_players.avatar_wanted_at`, and only when the player was not checked in the
  last day and is not queued already; it answers `{"queued": true|false}` and 404 for a
  player not on the list. The bot's 5-minute job checks up to 20 queued players with the
  Data API, oldest request first, stores the photo, downloads it and clears the flag. The
  next time the drawer opens it shows the new photo.
- Any signed-in visitor may ask, not only admins: it changes no data anyone sees, and the
  one-day rule keeps it to one Data API request per player a day however often the page is
  opened. Like the admin actions, it needs the site's own `Origin`.

Names and pictures appear only after the bot runs with migration `20261206120000`
applied (the photo queue needs `20261206150000`): deploying only the `web` service shows
the old ids (and its new queries fail until the migration runs). The first full pass downloads every avatar and icon; photos of
existing players fill in over hours (about 1,900 players a day are checked with the Data
API).

## Layout

| File | Role |
|---|---|
| `api/app.py` | The application: sessions and roles, routes under `/api` and `/auth`, the built site, security headers |
| `api/auth.py` | Sign-in with Discord, the session cookie, who is an admin |
| `api/queries.py` | Every database read, as SQLAlchemy expressions; `private=True` adds what only an admin is told |
| `api/actions.py` | What an admin can change, through the bot's own repositories and services |
| `api/schemas.py` | Response shapes (Pydantic); camelCase on the wire |
| `api/images.py` | Serves pictures from the folder the bot fills (read-only) |
| `web/src/types.ts` | The same shapes for the page; change both files together |
| `web/src/i18n.ts` | The two languages of the page: which one is active, `t(en, uk)`, the switch |
| `web/src/` | Pages, components, styles; `components/SignIn.tsx` is the page before sign-in |

Decisions worth knowing:

- **Queries are portable.** They run on CockroachDB in production and on SQLite in tests
  (`tests/test_api.py`), so moments like "seven days ago" are computed in Python and the
  day of a timestamp goes through the small `utc_day` construct in `api/queries.py`.
- **Ids are strings in JSON.** Discord ids and CockroachDB row ids are 64-bit and do not fit
  a JavaScript number.
- **One session per read**, opened inside the route (`_read`), not as a FastAPI dependency:
  a 404 raised while a dependency session is open would be logged as a database error.
- **No cache yet.** Each request reads the database; a page costs 3–6 queries of 30–100 ms.
- **A user's answer is built without the private columns**, not filtered afterwards: the
  queries select `NULL` in their place (`private=False` is the default), so a new route
  cannot leak them by forgetting a filter. The page hides what the server would refuse, but
  the server decides.
- **Both languages of a text are written where it is used**: `t("Players", "Гравці")`, and
  `plural(n, ["player", "players"], ["гравець", "гравці", "гравців"])` for counts. There
  are no key files to keep in step, and TypeScript refuses a text with one language
  missing. The language is read once when the page loads and switching it reloads the
  page, so texts in constants (table columns, menu sections) need no special handling.
  Dates and numbers follow the language (`en-GB` or `uk-UA`).
- **Admin actions call the bot's code** (`RegisteredPlayerRepository.set_enabled_many`,
  `EventSchedulerService.cancel_event`), so "switched off" and "cancelled" mean the same on
  the site and in Discord. The bot reads players and reminders from the database on every
  pass, so a change needs no restart.

## Sign-in and roles

1. The page before sign-in links to `/auth/login`. The API sends the visitor to Discord
   (OAuth2 authorization-code flow, scope `identify`) and sets a short-lived cookie that
   remembers the random `state` and the page to return to.
2. Discord sends the visitor back to `/auth/callback`. The API checks `state` against the
   cookie, exchanges the code for a token, asks Discord who this is (id and name), revokes
   the token and keeps nothing else from Discord.
3. Unless the visitor is an operator, the API checks that the bot knows them: a row in
   `users`, which the bot writes when someone uses a command or the translator. An account
   the bot has never met is sent back with `unknown`.
4. The API sets its own session cookie: a signed token (HS256) with the Discord id and name,
   valid for `WEB_SESSION_DAYS` (30 by default). `POST /auth/logout` removes it.

The role is not stored in the session. On every request a signed-in visitor is an `admin`
when their Discord id is in the bot's `ADMIN_USER_ID` / `ADMIN_USER_IDS`, and a `user`
otherwise, so changing that list takes effect after a restart of the `web` service without
anyone signing in again. Accounts in the bot's `BANNED_PLAYERS` cannot sign in, and a
session they already hold stops working the same way.

When sign-in fails, the visitor returns to `/?signin=<code>` and the page explains it:
`unavailable` (not configured), `expired` (took over ten minutes), `mismatch` (the answer
came to another browser), `declined`, `discord` (Discord did not confirm), `unknown` (the
bot has never met this account), `refused` (banned), `busy` (the database did not answer
the check).

## Security

- Without a valid session every `/api` address answers 401; an admin-only address answers
  403 to a user. Only `/healthz` (says `ok`), the sign-in addresses and the built page
  (which holds no data) are open.
- With `WEB_DISCORD_CLIENT_ID`, `WEB_DISCORD_CLIENT_SECRET` or `WEB_PUBLIC_URL` unset nobody
  can sign in and no session is accepted, so a container started before sign-in is
  configured exposes nothing.
- Sessions are signed with a key derived from the client secret, so the site keeps one
  secret. Replacing the client secret in Discord and on the server signs everyone out; a
  single session cannot be revoked before it expires.
- Cookies are `HttpOnly`, `Secure`, `SameSite=Lax` and carry the `__Host-` prefix. A request
  that changes something (any method but GET/HEAD/OPTIONS) must also carry an `Origin`
  equal to the site's own address, or it is refused with 403: another site cannot make an
  admin's browser act.
- After sign-in the visitor lands only on a path of this site (`_local_path`), never on an
  address taken from the link.
- The process signs in to the database with the bot's own login. Reads are SELECTs in
  `api/queries.py`; the only writes are in `api/actions.py`: the two admin actions, each
  logged with the admin's id and name, and the photo-check request any visitor may make
  (it only sets `registered_players.avatar_wanted_at`, see "Fresh photos on demand").
- Responses carry a strict Content-Security-Policy, `X-Frame-Options: DENY` and
  `no-store` (hashed files under `/assets/` and pictures may be cached). Fonts are bundled
  and pictures go through the API (see "Names and pictures"), so the page makes no
  third-party requests; Vite must not inline fonts as `data:` URLs (`assetsInlineLimit: 0`),
  or the policy blocks them.
- Each visitor (a signed-in account, or else the address Cloudflare names in
  `CF-Connecting-IP`) may make 60 requests at once and 2 a second after that to `/api` and
  `/auth` (`RateLimiter` in `api/app.py`, in memory). More answer 429 with `Retry-After`.
  Pictures are not counted: a page asks for dozens and the browser caches them. Lists go
  no deeper than `offset` 10,000; past that, a filter narrows them.
- Over HTTPS every response carries `Strict-Transport-Security: max-age=31536000`.
- In `compose.yaml` the port is published on `127.0.0.1` only: the tunnel connects on the
  machine itself, nothing on the network can. The container gets only `.env.web` (the
  database URL and the site's settings, never the bot's token or API keys), runs with a
  read-only file system, no Linux capabilities and `no-new-privileges`.
- Reads go through `DatabaseManager.read_session`: a separate pool in autocommit, so a
  read is one round trip to the database, tried once more if its connection was dead.
- The translation log contains message text written by members, and the admin lists contain
  Discord names and ids. None of that may move to a route a `user` can read or to a page
  that is open without sign-in.

### Settings

| Variable | Meaning |
|---|---|
| `COCKROACHDB_URL` | The bot's database (same variable as the bot) |
| `WEB_DISCORD_CLIENT_ID` | Client ID of the Discord application (Developer Portal → OAuth2); the bot's own application works |
| `WEB_DISCORD_CLIENT_SECRET` | Its Client Secret. A secret: it also signs the sessions |
| `WEB_PUBLIC_URL` | The site's address, `https://kingshot.anyoneclown.com`. The application's OAuth2 redirects must list `<address>/auth/callback` |
| `ADMIN_USER_ID`, `ADMIN_USER_IDS` | The bot's operators (same variables as the bot): they are the site's admins |
| `BANNED_PLAYERS` | Optional, the bot's banned Discord accounts: they cannot sign in |
| `WEB_SESSION_DAYS` | Optional, 30 by default |
| `WEB_DEV_USER_ID` | Development only, see below |
| `PICTURES_DIR` | Optional: the picture folder, `pictures` by default (`/app/pictures` in the container, the `pictures` volume) |

## Run locally

Two processes: the API on port 8100 and, while working on the page, Vite on 5173, which
proxies `/api` and `/auth` to it.

```bash
WEB_DEV_USER_ID=1 ADMIN_USER_IDS=1 uv run uvicorn api.app:create_app --factory --port 8100
```

```bash
npm install --prefix web && npm run dev --prefix web
```

The API reads `COCKROACHDB_URL` from `.env`. `WEB_DEV_USER_ID` signs that Discord id in
without Discord, and only when all of these hold: Discord sign-in is not configured, the
request comes from this machine's own address, it is addressed to `localhost`, and it
carries no Cloudflare headers. Never set it on the server. With the command above the
development user is an admin; leave `ADMIN_USER_IDS=1` out to see the site as a user. As an
admin on the production database, the action buttons change real data.

To try the real sign-in locally, set the three `WEB_DISCORD_*` / `WEB_PUBLIC_URL` settings
with `WEB_PUBLIC_URL=http://localhost:8100` and add `http://localhost:8100/auth/callback`
to the application's redirects.

After `npm run build --prefix web` the API serves the built site itself at
`http://localhost:8100`, as it does in the container.

| Task | Command |
|---|---|
| API tests | `uv run pytest tests/test_api.py tests/test_api_auth.py tests/test_api_pictures.py` |
| Type-check and build the site | `npm run build --prefix web` |
| Build the image (bot + site) | `docker compose build web` |

## Deploy

The `web` service in `compose.yaml` runs the API from the bot's image on the Raspberry Pi.
To update only the site, without restarting the bot:

```bash
git pull --ff-only && docker compose up -d --build web
```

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
grep -hE '^(COCKROACHDB_URL|WEB_[A-Z_]+|ADMIN_USER_IDS?|BANNED_PLAYERS|LOG_LEVEL)=' .env .env.local > .env.web
```

A change to the database URL, the operators or the banned list then goes into both files.
Until the three sign-in settings are set the site shows the sign-in page and answers
"sign-in is not configured".

A schema change in `db/models.py` that renames or drops a column the site reads fails
`tests/test_api.py`; fix `api/queries.py`, `api/schemas.py` and `web/src/types.ts` together.

## Known limitations

- Two admin actions only: switching code redemption for a player and cancelling a
  reminder. No adding or removing players, re-running a code, or editing server settings.
- Roles are global: an admin is a bot operator. There is no per-server manager role on the
  site, and a user is not limited to their own alliance's players.
- "Known to the bot" means a row in `users`: anyone who once used a command in any server
  the bot is in. It is not a check of the server they are in now.
- The rate limit lives in the process: a restart forgets it.
- Nothing is open without sign-in.
- A session cannot be revoked on its own; see "Security".
- Role names are not stored: the manager role is shown by id.
- Players with the game's own portrait have no picture (see "Names and pictures").
- A server the bot was in only before this was added, and that has no settings, is shown
  by id until it is seen again.
- The page starts in English whatever the browser's language is; Ukrainian is chosen by
  hand. Texts that come from the data (reminder messages, the game's answers, error
  messages stored by the bot) are shown as stored.
- Charts and "30 days" windows use UTC days.
- Offset paging on the redemptions log; fine at the current size (tens of thousands of rows).
- Background work (gift-code polling, reminders, the calendar, update news) still runs
  inside the bot process.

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

## Verification performed (2026-12-05)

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
