# The web site: decisions, history and checks

Why the site is the way it is and what was verified when. How it works now:
[web.md](web.md); its API: [web-api.md](web-api.md).

## Decisions of the UI/UX overhaul (2026-12-13)

Taken with the owner before the audit's findings were implemented:

| # | Decision | Why |
|---|---|---|
| 1 | "My accounts": a member of a server adds with **Add to {server}** (that server's `players?add=1`); **Add without a server** is secondary, only while the public sign-up is open, with its conditions in one line | The public sign-up's accounts get codes last and must pass its checks; a member's accounts belong with their server |
| 2 | *Replaced on 2026-12-28, see below.* KvK comparison: `kvk_service`'s score is not changed; the page shows the two missing rows | The score was right, the page showed six of its eight categories |
| 3 | The bot is bilingual for what one person sees (`interaction.locale`); command descriptions through `app_commands.Translator`; what a channel sees stays English | The site already speaks Ukrainian and the bot did not; a channel message cannot follow each reader's language, and the cards are drawn for English text |
| 4 | One glossary for the site and the bot ([The site and the bot in two languages](web.md#the-site-and-the-bot-in-two-languages)) | The same thing had several names (player ID, castle level, operators) |
| 5 | "Already had it" is its own neutral outcome, counted per account with the best outcome per code | It is how the bot's result card counts; the site showed a code everyone had as failing |
| 6 | The bot marks a code the game refused for everyone as `rejected`; the site says "No longer valid", and an unknown expiry "not stated" | A code without an expiry looked valid forever |
| 7 | The site opens in Ukrainian for a browser that lists Ukrainian, unless a choice is stored | Visitors should not have to find the switch |
| 8 | The web router becomes a data router around the existing `<Routes>` | `useBlocker` and `ScrollRestoration` exist only there |
| 9 | Paused accounts: the gift-code channel's post mentions who added each one (`AllowedMentions(users=True)`); someone whose accounts no channel was told about gets a DM with a link to `/me/players` | The fix (correct the ID, press **Switch codes on**) is theirs, and nobody was telling them |
| 10 | The gift-code panel's **Web site** button opens that server's players page (replaced on 2026-12-23: the panel has no link to the site; "My accounts" links to `/me/players`, because it lists a person's accounts from every server) | The panel is in a server; that is where its accounts are added and seen |
| 11 | Owners: closing the public sign-up asks first; the move dialog names each server's kingdom; a player's drawer has **Move to a server** | Closing affects everyone; a server is chosen by its kingdom |
| 12 | Event pings have one place on the site, the Reminders page (`#event-pings`); the Calendar page keeps a manager-only link | Two copies of one form; managers look for pings with the reminders |
| 13 | Someone else's press on a user's panel gets a private copy of it in the same state, as `/calendar` did, not a refusal. The `/leaderboard` browser and **Prep dossier** stay | A refusal left the presser with nothing |
| 14 | `/giftadmin panel` is removed; the `/settings` button is **Post the gift-code panel**; `/help` says so | One place per action: the panel goes to the server's gift-code channel |
| 15 | The "FKA" brand is not renamed | — |

## Decisions of the second look over the site and the bot (2026-12-23)

The owner asked for both to adapt to any screen and not to look machine-made. Taken while
the audit's findings were implemented; the owner has not gone through them one by one:

| # | Decision | Why |
|---|---|---|
| 1 | A phone gets a list where a wide screen gets a table; no table is dragged sideways there | Dragging hid the state of a row, the thing the list is opened for |
| 2 | On a wider screen a table leaves out columns by measure (`roomFor.ts`), not by breakpoints | How wide the columns are depends on the language, the names and an open drawer |
| 3 | The phone's sections are four tabs at the foot of the window and **More**; the strip under the bar is gone | The strip showed three of nine sections and hid the rest behind a scroll |
| 4 | An overview answers "is there a code to redeem, what is on today" first, and has no tiles of totals | The totals were the first thing on the page and nobody acts on them |
| 5 | The identity stays: the winter palette, Ysabeau Office, one amber action, flat rows without boxes | It was the site's own; what looked machine-made was the layout and the wording on top of it |
| 6 | *Undone on 2026-12-28.* The bot's **classic** cards take the site's night colors, the Christmas ones keep pine and gold; both take the site's typeface | A card and the page about the same thing should look like one product, but the Christmas look was chosen and announced |
| 7 | *Undone on 2026-12-28.* On the Christmas cards the decoration stays in the header | Snow and candy stripes on the data made numbers harder to read |
| 8 | *Undone on 2026-12-28.* No picture is taller than about 330 points and no text on one is under 11.5 pt; longer lists go on in another picture (`/scout`: three players each, `/leaderboard`: 12 rows) | Discord scales a tall picture down until it can't be read on a phone |
| 9 | *Undone on 2026-12-28.* A picture does not count down and does not repeat the message above it; what must stay true is in the message as a Discord time | A picture is never redrawn after it is posted |
| 10 | `/settings`, News & notices and "My accounts" are messages made of components: every setting or account beside its own button | With an embed on top and all controls under it, one had to look up which control belongs to what |
| 11 | The game's and the bot's own technical words (health fields, raw error answers) are for the bot owners; everyone else gets a sentence | Members can't act on them |
| 12 | `/giftadmin import` takes the alliance first; the kingdom is optional | The server's kingdom is nearly always the one meant |

Decisions 6 to 9 changed the bot's pictures without the owner's approval. The owner rejected
them, and the pictures went back to what they were before 2026-12-23.

## Decisions about the pictures (2026-12-28)

The owner looked at the current and the proposed version of every picture and chose. What they
show now: [event-calendar.md, "Pictures"](event-calendar.md#pictures).

| # | Decision | Why |
|---|---|---|
| 1 | The KvK comparison is four rows, on the bot's card and on the site: castle battles, preparation, castles captured, castles defended, compared by the share won. No score of categories led | Five of the eight categories were the same castle results, so a few more battles won read as "ahead on 8 of 8" |
| 2 | Hero gear has the color of its quality; past level 100 it is red and counts from zero (159 is a red 59) | It is how the game shows it |
| 3 | A picture names the last day of an event and has no countdown | A picture is not redrawn after it is posted |
| 4 | Snow only in the header band, the lights only on a message's first picture, stripes only for estimated dates | Snow and candy stripes on the data made it harder to read |
| 5 | The Christmas look lasts from 1 December to 7 January and changes by itself | Nobody has to remember to change a setting |
| 6 | `/scout` has three players to a picture | Five made the numbers too small for a phone |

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

### The move to the Jeabslist API (2026-12-23)

Players, alliances, kingdoms, rankings and the KvK details now come from the public API of
jeabslist.com, for the bot, the worker and the copies the site shows. Until this day they came from
the old game-data API (`ks.jeab.dev`), with MightPulse for the names of alliances. How the new one
is used: [game-data-api.md](game-data-api.md).

What spoke for it: its rows carry Governor IDs, while the old rankings and member lists mostly had
internal UIDs, which the import looked up one member at a time; most answers say when their numbers
were read; and it knows things the old one did not (the range of the next KvK's opponents, the
transfer groups, a player over time). The price is a limit of 8,000 requests a day for everything
together, so each feature keeps its answers for a time of its own
([requests per feature](game-data-api.md#requests-per-feature)).

What was dropped, and why:

| Gone | Why |
|---|---|
| Rankings of all kingdoms (`scope: All kingdoms`, the site's switch) | The new API ranks only within a kingdom |
| The Alliance Kills ranking | It has no ranking of alliances. Alliance Power is made from the kingdom's list, which has power and no kills |
| The current king and the reigns in the prep dossier | It does not say who holds a castle. The dossier tells the castles taken and lost in KvK, and who became king then |
| `/player` by the internal UID | A UID cannot be looked up, and it may be the Governor ID of somebody else, so the card would be a stranger's |
| MightPulse and its key | It was there for names, tags and Governor IDs of alliances, which the kingdom's list and the member list now have |

The old API is still asked for one thing, the
[alliance notices](kingshot-data-api.md#alliance-notices), because the new one has them only for
an alliance with a paid tracker.

Checked:

- **The answers** were looked at on 2026-12-23 with live reads through the API's connector for AI
  assistants, for kingdoms 830 and 1201 above all. The code was written and tested against copies
  of those shapes and the contract in [jeabslist/api-v1.md](jeabslist/api-v1.md). The same day the
  finished code read the real API with the bot's own token, in a container on the Raspberry Pi: a
  profile, rankings, rankings of events, the KvK pairs, points and tops, the forecast, the transfer,
  a player's history, an alliance's members and, from the old API, its notice.
- **Tests:** the whole Python suite (2,014 passed, 8 skipped), with new files for the client, the
  import, the forecast, the transfers, a player's history, the rankings of events and the notices.
- **Not checked:** the running preparation of a KvK (the next begins on 2026-12-28), and any of it
  in Discord itself.
- **The site** with made-up data: the rankings, the transfer block and the player's history were
  looked at in a browser, not each of them in both languages and both themes. The import dialog
  was only tested, not looked at.

Not checked:

- **Nothing has run with the real token yet**: no command, no worker pass, no site job. The shapes
  come from the connector, which may differ from the API in details.
- **A KvK preparation that is running has not been seen**, nor a real answer for a kingdom that sits
  a KvK out. The first chances, with what to look at in the worker's log and in `/kvk`:
  - 2026-12-27 after 00:00 UTC: the pairs of the draw;
  - 2026-12-28 after 00:00 UTC: the points and the first day's top;
  - 2027-01-02 after 10:00 UTC: who attacks, then the winner.
- The transfer groups while a transfer runs, and an import of an alliance the API has never read.
- Real Discord: the changed commands, cards and menus.

### The second look over the site and the bot (2026-12-23)

The owner asked for a site and a bot that adapt to any screen and do not look machine-made.
What changed is in [web.md](web.md) ("On every screen", the pages) and in the decisions above;
the bot's messages are described in the README and in the files of its features.

Checked over a made-up database and a stand-in for Discord (no production data):

- **The site in a browser**, as an owner, a manager and a member, in Ukrainian and English, the
  light and the dark theme, at widths from 320 to 1920px: no page scrolls sideways, nothing is
  cut, no errors in the console. The twelve lists and one with an open drawer fit their place at
  nine widths from 641 to 1366px in both languages. A phone held sideways (with a cut-out) and
  turned while a drawer is open.
- **The bot's messages** were built by the real code and drawn as Discord shows them; the picture
  cards were looked at in both themes at a phone's size (340 points).
- **Tests:** the whole Python suite (1,764 passed, 8 skipped), the card, calendar and KvK tests
  once more with `BOT_THEME=classic`, the site's 44 tests (new: `lists`, `phone`, `game` and
  `dialogs.test.tsx`), Ruff, the type check and the build.
- **Two independent reviews** of the finished change, each finding checked by a second reader:
  what was lost against the version before, the shared parts, the pages seen with fresh eyes,
  Discord's limits and the wording. What they confirmed is fixed.

Not checked: real Discord (the app on a phone above all), the on-screen keyboard of a real
phone, a real screen reader, live game data, and how long the Pi takes to draw the new cards.

### Shifted event pictures and a look over every page (2026-12-23)

The owner saw event pictures lying outside their tiles. Cause: the tile of an alliance
event had the class `alliance`, which was also the class of a row in the alliance picker;
its padding and columns moved the picture by 10px. Both classes now have names of their own.
The rest of the change came from going through the pages: the event pings form regrouped,
with its own save bar; cut-off tables fade and drop detail columns; two-line rows keep off
the lines; the KvK record and the comparison share two equal columns, and the history fits
in one of them on a laptop; quieter removing buttons; the legal links line up with the page.

Checked in a browser over a made-up database (no production data): Ukrainian and English,
the dark and the light theme, 390, 900, 1100, 1440 and 1920px, as an owner and as a member.
The light theme was checked on three pages only (overview, calendar, reminders). Saving and
turning off the pings ran against a stand-in for the bot, not against Discord. Tests:
`web/tests/pages.test.tsx` (events by category, saving and discarding, the tiles' class
names; it fails with the old class).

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
  then sees no **Add** button and why; the owner's filter [Public sign-up](web.md#public-sign-up) lists the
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
