# KingShot Data API

This project uses the KingShot Data API as a read-only gateway for live player, alliance, arena, leaderboard, and map data.

Do not hardcode the API key in source code. Configure it with:

```env
KS_DATA_API_KEY=your_kingshot_data_api_key
KS_DATA_API_BASE_URL=https://ks.jeab.dev
KS_DATA_TIMEOUT_SECONDS=30
```

The service client sends the key as:

```http
X-API-Key: <KS_DATA_API_KEY>
```

`Authorization: Bearer <KS_DATA_API_KEY>` is also supported by the API, but this bot uses `X-API-Key`.

## Base URL

```text
https://ks.jeab.dev
```

## Health Check

No auth is required:

```bash
curl "https://ks.jeab.dev/healthz?summary=1"
```

Always ask for the summary. Without it the answer lists every game account behind the API:
2.4 MB on 2026-12-23, which took 4 to 15 seconds, so `/status` (5 s at most) could call a
healthy API unavailable. The summary is 133 bytes and has the fields the bot reads
(`status`, `connected`, `login`).

`KingshotDataService.get_health()` calls this endpoint without requiring an API key. The
bot's private `/status` response uses it to distinguish a reachable gateway from
a degraded or unavailable one. This integration is verified with a mocked HTTP
transport and status-handler tests covering healthy and degraded responses.

## Player Endpoints

Use `fid` for the Governor ID shown in game. Use `uid` only when the API has already returned it.

```text
GET /v1/players/by-fid/{fid}
GET /v1/players/{uid}
POST /v1/players/resolve          {"uids": [ … ]}, at most 50
```

Example:

```bash
curl -H "X-API-Key: $KS_DATA_API_KEY" \
  "https://ks.jeab.dev/v1/players/by-fid/125685742"
```

Important response behavior:

- Unknown `fid` returns HTTP 200 with `{"error":"fid not found"}`.
- Unknown `uid` can return a profile object with null fields.
- A valid ID sometimes gets the same answer for a moment: only `uid` is set. The bot asks
  again (three times in all, by UID) and otherwise treats the player as unavailable. It never
  stores anything from such an answer, so a name or photo on record stays; the photo job asks
  again an hour later.
- Privacy settings can hide fields such as VIP, gear, or profile details.
- Power may appear as top-level `power`, or in `stats["8"]` for sparse responses.

`/player` and **Add my ID** on the gift-code panel resolve the in-game Governor ID with
`GET /v1/players/by-fid/{fid}`. The old Century Games `/api/player` lookup has been
removed, so it is not used for profiles. `/player` reuses that modern profile for power,
alliance, and arena lookups. An explicit `fid not found` is reported as missing; a
gateway failure is reported as a temporary lookup problem.

### Many players at once

`POST /v1/players/resolve` answers `{"requested": n, "players": [profile, …]}`, each profile
as from `/v1/players/{uid}` but without `raw`. More than 50 uids are refused with 422. A uid
the game does not know is absent from `players`. A refusal of the game comes as HTTP 200
with `error` and `code` beside the list. `KingshotDataService.resolve_players` splits a
longer list into pages, leaves out what could not be read, and raises `DataUnavailable` only
when no page could be read.

Used since 2026-12-23 where the bot asked for profiles one by one:

- the alliance import, for members without a Governor ID (100 members: 2 requests, not 100);
- the names in a KvK preparation day's top (`services/kvk_tracker.py`);
- the weekly photo check (`services/player_avatar_service.py`), for accounts whose uid is on
  record. One that is missing from the answer counts as an empty profile: its photo stays and
  it is asked about again in an hour. Accounts without a uid are still asked about one by one
  by Governor ID.

### Gift-code kingdom resolution

Gift-code redemption uses the in-game Governor ID as `fid`, but the Century Games
redemption API also requires the player's current kingdom. The bot normally reads `kid`
from the player's `registered_players` database record and does not call Jeab. If no
kingdom is stored, it calls `GET /v1/players/by-fid/{fid}` before redemption.

Players can transfer kingdoms, making the database value stale. When Century Games
returns `USER INFO ERROR`/`40020` for a request made with a cached kingdom, the bot
refreshes the player through Jeab. If Jeab reports a different `kid`, the bot retries the
redemption once with that kingdom and updates cached `uid`, name, kingdom, and Town
Center metadata. It does not retry when Jeab returns the same kingdom or the refresh
fails, preventing a lookup/retry loop.

The current Century Games redemption request is a signed form POST to
`https://kingshot-giftcode.centurygame.com/api/gift_code` with `fid`, `kid`, `cdk`, and a
10-digit Unix-seconds `time`. The former `/api/player` login call no longer exists, and
`captcha_code` is no longer part of this request. The endpoint advertises a limit of 30
requests per 60-second window. A client-side limiter therefore keeps the start of every
Century Games HTTP request of one client at least two seconds after its previous request,
including requests of players redeemed at the same time and transport retries.

Bulk redemption first resolves and probes one usable player. These code-wide responses
stop the run immediately and mark every untouched player as skipped without another
Century Games request:

| API status | Bot result |
|---|---|
| `TIME ERROR` | gift code expired |
| `CDK NOT FOUND` | gift code missing or incorrect |
| `USED` | global claim limit reached |

Other current statuses are handled per player: `SAME TYPE EXCHANGE` is success,
`RECEIVED` is already claimed, `USER INFO ERROR` is a kingdom mismatch, `ROLE NOT EXIST`
is an invalid player, and `TOO FREQUENT` is a bounded rate-limit retry. After the probe,
up to three players are in flight at once (more with proxies, see below) in a sliding
window: the next player starts as soon as one finishes, so a player stuck in timeouts
or in a rate-limit wait holds up only its own slot. A global code error found later
starts no more players; the ones in flight finish and the rest are marked skipped.

### Gift-code proxies

The pool assumes the 30-requests-per-minute limit is counted per address, so redemption
can be spread over HTTP proxies. `GIFT_PROXY_URLS` lists proxy URLs; `GIFT_PROXY_LIST_URL` points to a
downloadable list with one `ip:port:user:pass` (or `ip:port`) per line, the format of
Webshare's download link. The list is read when the bot is ready and again every hour,
because the provider replaces proxies; when a download fails, the current proxies stay.

- One `KingshotAPIClient` per proxy, plus one direct client that is always in the pool.
  Each client has its own two-second limiter; requests take the clients in turn.
- As many players are in flight as there are usable clients, but never more than
  `MAX_REDEEM_CONCURRENCY` (8): a player without a stored kingdom also costs a Jeab
  lookup, which does not go through the proxies, and every result a database connection
  (15 in the pool).
- How long a run takes is estimated in one place, `GiftRedemptionService.estimate_seconds`:
  the live announcement's finish time (until 20 players were tried, then the run's own
  speed), the minutes a manager is told after running a code again, and whether a run is
  long enough for a live announcement. Without proxies the request limit sets the pace
  (about 2.5 s a player, retries included); with them it is the players in flight, each
  holding its place for about `PLAYER_SLOT_SECONDS` (2.5 s). For a re-run the worker sends its estimate with the
  answer (`CodeRerun.run_seconds`), because only the worker downloads the proxy list.
- A proxied request that gets a non-API HTTP answer (a 403 page of a firewall that blocks
  the proxy's address, a 407 of the proxy) or a transport error is `PROXY_ERROR`, which is
  retried, so the next attempt goes through another client.
- A 429 limits one address, and the request it answers did nothing. That client rests until
  its window is over (`Retry-After`, at most 60 s) and the request goes on through the next
  client at once. Only when every client rests does a player wait, until the first of them
  is back. The proxies' addresses are shared with other customers of the provider, so a
  429 comes even though each client keeps to its own pace. Until 2026-12-21 the limited
  client stayed in the rotation and the player waited 60 s: within seconds all eight
  players in flight stood waiting, about once every two minutes. That was 351 s of the
  690 s of the run for WINTER1220. In a simulation of the real `run_bulk` and client pool
  that reproduces that run (1,362 players, 10 proxies, 48 answers of 429), the time falls
  from 11.3 to 6.5 minutes.
- A proxy that fails three requests in a row is left out of the rotation for ten
  minutes. The direct client is never left out.
- Proxy user names and passwords never reach the logs: lines of the list are logged by
  number, proxies by `host:port`, and a failed download by the error's type only (the
  URL holds the list's token).

Known limitations: aiohttp supports `http://` proxies only; a request still running on a
proxy that a refresh removed fails and is retried on another client.

Verification (2026-12-07): `tests/test_gift_proxy_pool.py` covers list parsing, the
retry and leave-out rules, refreshes and the cap on players in flight;
`tests/test_gift_redemption_service.py` covers the sliding window (a slow player holds
up only its slot, a run of temporary failures ends an automatic pass, cancelling a run
cancels its players in flight). Timing from the home network with 10 Webshare proxies
plus the direct address, 6 requests per client (a made-up player per request, a made-up
code): 66 answers in 12 s, about 327 requests per minute (11 x 30); median 0.21 s direct
and 0.20-0.25 s through a proxy, the first request of a proxy up to 1 s (connection
setup); no `TOO FREQUENT` and no errors. The same test from the Pi's bot container:
350 requests per minute. `TOO FREQUENT` seen in earlier tests came from sending the same
player again and again: that limit is per player, not per address.

Production before the pool (gift_code_redemptions): a full run of ~1120 players took
~46 min of requests, plus the 15-minute wait (then; now 2 minutes first, growing to 15,
`AUTO_RETRY_DELAYS_AFTER_TRANSIENT_SECONDS`) before the pass that retries temporary
failures. A simulation of the real `run_bulk`
and client pool (fake network and database: measured latencies, 10 players that always
time out, 0.6% `TOO FREQUENT` answers; it gives 56 min for fixed batches without
proxies, a little slower than production) for 1169 players:

| Clients | Fixed batches | Sliding window |
|---|---|---|
| direct only | 56 min | 41 min |
| 5 proxies + direct | 21 min | 7 min |
| 10 proxies + direct | 17.5 min | 5 min |
| 100 proxies + direct | 16 min | 4 min |

With fixed batches every batch waited for its slowest player (a timeout costs ~33 s, a
rate-limit wait 60 s), which is why more proxies hardly helped.

Every redemption is an automatic run of a `pending` code: a code found by polling, a
code entered by a member (**Submit a code** on the gift-code panel) or a manager
(`/giftadmin redeem`), and a finished code that is queued again for accounts added
later or by a manager. The person who entered a code gets a private answer at once; the
result is the summary card in the server's gift-code channel. Pending codes are stored
in the database and resume after a bot restart.

## Alliance Endpoints

```text
GET /v1/alliances/{aid}?kid={kid}
GET /v1/alliances/{aid}/full?kid={kid}
GET /v1/alliances/{aid}/notice?kid={kid}
```

Use `/v1/alliances/{aid}` for alliance summary plus lean roster.

Use `/v1/alliances/{aid}/full` when full member profiles are needed. This is preferred over firing many individual player requests because the API paces the member fetches.

`/v1/alliances/{aid}/notice` gives any alliance's current notice with its tag and name, in
one request and without membership (see [Alliance notices](#alliance-notices)).

Example:

```bash
curl -H "X-API-Key: $KS_DATA_API_KEY" \
  "https://ks.jeab.dev/v1/alliances/83900009?kid=830"
```

Current lean roster entries may contain only:

```json
{"uid":30669791,"rank":4}
```

Future responses may include `fid`; `/giftadmin import` should use `fid` when present because gift code redemption needs Governor ID, not internal `uid`.

As observed for kingdom 830 on 2026-09-25, the alliance board returned 15 AIDs, while
the alliance summary had null `abbr` and `name`, and a member lookup by UID had null
`fid`. AID-only autocomplete lets users select a record but does not identify the
alliance. The bot now reads the [public MightPulse kingdom view](https://mightpulse.com/kingdom/830)
through its `/api/kingdoms/{kid}?players=1&alliances=100` JSON endpoint. The public
view requires no API key. Every returned alliance row must match the requested kingdom
and have a positive AID and nonempty name. Autocomplete shows `[TAG] Name` and retains
the AID as the Discord choice value. The selected roster's AID is checked before import.
The public directory may lag the game, so an alliance can have an older name or rank;
the AID keeps the selected identity stable. The bot caches named choices for ten minutes.

If the public directory fails, the bot falls back to the KingShot alliance board and
retains its AIDs as autocomplete choices even when names or tags are null. Those fallback
choices display the AID. It returns the choices as soon as the leaderboard arrives while
metadata resolution continues in the background. Waiting for metadata after the board
previously consumed Discord's autocomplete response window and caused an empty selector.
If the leaderboard itself takes longer than the response window, the selector displays a
loading choice; reopen the alliance field shortly after the shared lookup finishes.

The public directory supplies alliance names, not a Governor-ID roster. For uncached
roster UIDs without `fid`, the bot can optionally use
[MightPulse's API](https://api.mightpulse.com/) for a Governor-ID-bearing roster.
Configure `MIGHTPULSE_API_KEY` (and optionally `MIGHTPULSE_API_BASE_URL`). The bot finds
the AID in MightPulse's kingdom alliance-power ranks, fetches that alliance's tagged
roster, verifies the returned AID and kingdom, then joins members **only by UID** to the
current KingShot Data API roster. MightPulse's documented data may be up to one hour old;
stale extra members cannot be imported because their UIDs are absent from the current
roster. Unmatched current members are tried through the local UID cache and KingShot
profile endpoint. When no source yields Governor IDs, `/giftadmin import` reports that no
members were imported instead of claiming success. Without a MightPulse key, imports
still work for members whose FIDs are already in the local cache or supplied by the
KingShot Data API.

## Arena Endpoint

Arena uses internal `uid`.

```text
GET /v1/arena/{uid}
```

If the user only provides `fid`, resolve it first:

```text
GET /v1/players/by-fid/{fid}
GET /v1/arena/{uid}
```

## Leaderboard Endpoints

The kingdom leaderboard path uses board type in the URL and kingdom ID as a query param:

```text
GET /v1/leaderboards/kingdom/{type}?kid={kid}&limit={limit}&key={key}&aid={aid}&rank_id={rank_id}
GET /v1/leaderboards/global/{type}?limit={limit}&key={key}
GET /v1/leaderboards/search?type={type}&uid={uid}&kid={kid}
```

Kingdom boards require `kid`. `aid` and `rank_id` scope alliance or season boards when the game board supports that. Global boards are cross-kingdom. Search returns one player's position for a given `type`, `uid`, and `kid`.

Leaderboard board types:

| Type | Name | Entries | Score unit |
|---:|---|---|---|
| 1 | Alliance Power | alliance | Power |
| 2 | Alliance Kills | alliance | Kills |
| 3 | Personal Power | player | Power |
| 4 | Kill Count | player | Kills |
| 5 | Town Center Level | player | Level |
| 6 | Rebel Conquest Stage | player | Stage |
| 7 | Hero Power | player | Hero Power |
| 8 | Hero's Total Power | player | Hero's Total Power |
| 16 | Total Pet Power | player | Pet Power |
| 18 | Island Prosperity | player | Prosperity |
| 20 | Mystic Trial | player | Total Stages |
| 21 | Coliseum | player | tier-banded |
| 22 | Forest of Life | player | tier-banded |
| 23 | Crystal Cave | player | tier-banded |
| 24 | Knowledge Nexus | player | tier-banded |
| 25 | Molten Fort | player | tier-banded |
| 26 | Radiant Spire | player | tier-banded |
| 27 | Stage Leaderboard | player | Stage |
| 28 | Star Leaderboard | player | Star Rating |
| 29 | Master Total Power | player | Master Total Power |

Types `9` through `15`, `17`, and `19` have no in-game board.

The Climb Tower trial family is type `20` plus `21` through `26`. Type `20` is Mystic Trial with band `0`. For types `21` through `26`, scores are tier-encoded as:

```text
score = (type - 20) * 10000 + points
```

Strip the band offset to read actual progress. For example, Radiant Spire score `60753` means `753`.

Example: personal power in kingdom 830:

```bash
curl -H "X-API-Key: $KS_DATA_API_KEY" \
  "https://ks.jeab.dev/v1/leaderboards/kingdom/3?kid=830&limit=20"
```

This returns entries ordered from best to lowest, usually by `rank` ascending and `score` descending.

To enrich entries with Governor ID, name, and alliance info:

```bash
curl -H "X-API-Key: $KS_DATA_API_KEY" \
  "https://ks.jeab.dev/v1/leaderboards/kingdom/3?kid=830&limit=20&resolve=true"
```

Do not call `/v1/leaderboards/kingdom/830` expecting kingdom 830. That treats `830` as the board type and fails unless `kid` is also provided.

Example response for Mystic Trial:

```json
{
  "type": 20,
  "kid": 777,
  "scope": "kingdom",
  "count": 100,
  "entries": [
    {
      "rank": 1,
      "uid": 28928146,
      "score": 3013,
      "score_decimal": 301.3,
      "update_ts": 1780994960
    }
  ],
  "self": {
    "rank": 12,
    "uid": 12345678,
    "score": 2500
  }
}
```

`self` is present only if the gateway returns the current account's ranked entry. It is absent when the account is not ranked in that kingdom.

Cross-kingdom lookups work for any `kid`; there is no transfer-group or event gating on the gateway. A board returning `0` entries means the board is off-season for that kingdom, not that access was denied.

Use `score` as the game-displayed raw integer. `score_decimal` is included only for boards that are genuinely decimal. Integer-score boards such as Mystic Trial should use `score`. `update_ts` is a Unix timestamp.

### `/leaderboard` integration notes

`/leaderboard` (`services/leaderboard_service.py`, `handlers/leaderboard_handler.py`) shows
every board above except `27` and `28`, for one kingdom or for all kingdoms. Checked
against the live API on 2026-11-11:

- `limit` is capped at 100 entries by the server; a larger value still returns 100. A
  resolved board of 100 takes about 1.5 s.
- Types `27` and `28` returned no entries for a kingdom or globally (off-season), so the
  command does not offer them.
- A kingdom that does not exist answers `200` with no entries and
  `"error": "gateway refusal"`. The command reports it as a wrong kingdom number; an empty
  board without that field is reported as off-season.
- Alliance boards (`1`, `2`) carry the alliance id in `uid`. Do not pass `resolve=true`
  for them: the id is then looked up as a player and comes back as `lord<number>`.
- `/v1/alliances/{aid}?kid=` returned the roster without the alliance's `name` and `abbr`.
  `KingshotDataService.get_alliance_identity` reads them from `/v1/alliances/{aid}/notice`
  (since 2026-12-23; before, from the roster and up to three members' profiles). The lookup
  needs the right `kid`: another kingdom answers 404.
- Alliance names for a board page come from two places. Resolved player boards carry each
  player's alliance (`aid`, `abbr`, `name`), so the Personal Power and Kill Count boards of
  the same scope name the strongest alliances with two requests. The rest are looked up
  one by one, six at a time; all of it takes at most 12 s per page. An alliance whose lookup
  failed is tried again the next time the page is opened; found names are remembered for
  the life of the process.
- A global alliance board has no kingdom to look alliances up in. Alliance ids follow
  `(kingdom + 9) * 100000 + n` for kingdoms 240, 271, 555 and 830, so the kingdom is
  guessed from the id. This is an observation, not a documented rule; when the guess is
  wrong the answer is 404 and the alliance is shown by its id.
- The Town Center board's score is the profile's `stove_lv`. Levels above 30 are shown as
  Truegold levels: every fifth level is a `TG` level (35 = TG1, 70 = TG8) and the four
  between are its steps (`TG7-3`).
- Boards are cached for 120 s per board and scope. Paging does not call the API again.
  People who open the same board at once share one request; a board that has not come in 35 s
  is reported as unavailable.

Verification: all 18 offered boards were fetched for kingdom 830 and globally, and the
cards for Personal Power, Alliance Power, Alliance Kills, Town Center Level and Radiant
Spire were drawn from live data with every alliance on the checked pages named.

## Raw Passthrough Endpoint

`POST /v1/call` is a raw passthrough endpoint for first-party debugging. It encodes any of the game gateway `req_*` protocols and returns the decoded response body.

This endpoint is disabled by default and returns `404` unless `KS_API_ALLOW_RAW=1`.

Example payload:

```json
{"name":"req_heartbeat","args":{}}
```

## Map Endpoints

```text
GET /v1/map/tile?kid={kid}&x={x}&y={y}
GET /v1/map/find?type={type}&...
POST /v1/map/scan
```

Targeted map calls are intended for normal use. Avoid large sweeps from bot commands.

Example tile lookup:

```bash
curl -H "X-API-Key: $KS_DATA_API_KEY" \
  "https://ks.jeab.dev/v1/map/tile?kid=830&x=500&y=500"
```

## Error Handling

| Status | Meaning | Bot behavior |
|---:|---|---|
| 200 | Success, including some not-found bodies | Check body fields like `error` or `name` |
| 401 | Bad or missing key | Do not retry; fix config |
| 404 | Raw passthrough disabled | Do not use `/v1/call` unless explicitly enabled |
| 422 | Invalid request | Fix required params or types |
| 502 | Gateway error | Retry with backoff |
| 503 | Gateway unavailable, connect or login failed | Retry shortly; server session may need repair |
| 504 | Gateway timeout | Retry with backoff |

Errors use FastAPI's shape:

```json
{"detail":"<message>"}
```

## Server Configuration

These are server-side variables for the API service itself. The bot normally only needs `KS_DATA_API_KEY`, `KS_DATA_API_BASE_URL`, and `KS_DATA_TIMEOUT_SECONDS`.

| Env var | Default | Purpose |
|---|---|---|
| `KS_API_HOST` | `127.0.0.1` | HTTP bind address |
| `KS_API_PORT` | `8080` | HTTP bind port |
| `KS_API_KEYS` | none | Comma-separated keys; each entry can be `key` or `key:label` |
| `KS_API_KEYS_FILE` | none | JSON `{key: label}` or `[key, ...]`; loaded before `KS_API_KEYS` |
| `KS_API_NO_AUTH` | `0` | `1` runs open with no key; use only behind a trusted network |
| `KS_API_ALLOW_RAW` | `0` | `1` enables `POST /v1/call` |
| `KS_API_MAX_CONCURRENCY` | `4` | Maximum simultaneous in-flight gateway calls |

`KS_HOST` and `KS_PORT` configure the game gateway. `KS_API_HOST` and `KS_API_PORT` configure this HTTP API server. With auth required by default and no keys configured, the server refuses to start so it fails closed.

## Bot Integration Notes

Current project usage:

- Governor ID validation and `/player` use `GET /v1/players/by-fid/{fid}` through `PlayerInfoService` (the gift-code API is reserved for redemptions and its 30 requests/minute budget). `by-fid` answers unknown IDs with `{"fid": …, "error": "fid not found"}` ("not found"); transport, auth and gateway errors and incomplete profiles raise `PlayerLookupUnavailable` (alias `PlayerInfoUnavailableError`), so users see "Player Lookup Unavailable" instead of "player not found". Since 2026-12-13 both are said privately to whoever asked (the command is acknowledged privately), and only a found player's card is posted in the channel; `/kvk`, `/scout` and the prep dossier report their problems the same way. When a Governor ID is unknown, `/player` also accepts an internal player UID through `GET /v1/players/{uid}`. The lookup's profile is reused for the stats card (no second profile request); Mystic Trial and Arena load concurrently and renders a hero strip (with hero level) plus a governor gear strip off the event loop. Gear and charm IDs are mapped to `images/gear/{equipid}.png` (`equipid = slot * 1000 + tier`, files 1001–6008) and `images/charms/{charm}.png` (`troop * 100 + level`: 1xx shield, 2xx horse, 3xx bow). The mapping is inferred from the shipped artwork and the SCHEMAS.md examples (1005, 201), not from an official table; unknown IDs fall back to slot silhouettes.
- `/scout [kingdom] [top]` uses `GET /v1/leaderboards/kingdom/20?kid={kid}&limit={top}&resolve=true` for the top of the Mystic Trial board (`top` is 1–10, 5 by default), then per player one `GET /v1/players/{uid}` (or `GET /v1/players/by-fid/{fid}` when only a Governor ID is available) for Town Center level and power, and one `GET /v1/arena/{uid}` for the Arena defense. All of them run together with an 8-second cap, and a profile and a lineup are independent: what a player's profile did not give is left out, a player without a lineup gets a one-line note instead of the heroes. The UID for the Arena request is the board's; when an entry has none, it is taken from the player's profile. The result is one picture per three players (a top 10 is four pictures, each in its own embed of one message; five players per picture until 2026-12-23), without controls. A hero is drawn with its stars, the level of its exclusive weapon and the enhancement of up to four pieces of hero gear (`slv` as `+N`, shown red from 101 as on `/player`); mastery (`rlv`) and the pictures of the items are on `/player` only. Artwork is `images/heroes/{id}.png` and `images/exclusive_weapons/{id}.png`; an id without artwork is drawn as a `?` tile.
- **Hero level.** A hero in the training camp reports `lv: 1` (or 2) and its real level in `training_lev`; other heroes have `training_lev: null`. `/scout` and `/player` show the higher of the two. Seen on 2026-11-29 for the top players of kingdom 830, where whole lineups had `lv: 1, training_lev: 80`.
- **Governor gear is not available (known limitation).** Since 2026-09-18 a profile is served without `gear`, `stats` and `life_tree_level` unless the request passes `full=true`, and the API's own description of that parameter says each such read gets the serving game account banned. The bot never sends `full`, so `/scout` does not draw governor gear and `/player` does not mention it, because trying again would not bring it (its gear strip appears only when a profile carries `gear`; an empty list there means the player hides it). On 2026-11-29 a probe that did pass `full=true` for the ten top players of kingdom 830 got `gear: []` for every one of them and no `lords_equipments` in the raw detail, so the flag would not bring the gear back either. Do not repeat that probe.

Verification of `/scout` (2026-11-29): a live read-only run for kingdom 830 loaded the board in 0.8 s and ten profiles plus ten lineups in 2.4 s (all 20 succeeded, five heroes each); the two pictures of that top 10 took 0.33 s to draw and are about 570 KB each (1100 × 980 px). Two end-to-end runs of the handler for that top 10 (21 requests each, none with `full`) took 3.9 s and 8.6 s: the service's response time varies, which is what the 8-second cap is for. Mocked tests cover the `top` option, the split into pictures, lookups that fail or run past the cap, an entry without a UID and the text fallback.
- `/giftadmin import alliance:<choice> [kingdom:<number>]` loads the public MightPulse kingdom directory for named top-15 alliances. The AID is the choice value; labels use `[TAG] Name - N members`. If the directory fails, it uses KingShot alliance-power leaderboard type `1` and displays AID fallback labels for missing names. A slow fallback leaderboard shows a temporary loading choice and keeps the lookup running. After selection, the bot loads `/v1/alliances/{aid}?kid={kid}` and resolves Governor IDs from direct roster fields, the local UID cache, the optional key-protected MightPulse roster, or player profiles.

Verification: mocked tests cover the 15-AID/null-tag response, AID autocomplete and
selection, the modern Governor-ID profile, cross-source UID joining and alliance
identity validation, and truthful zero-import reporting. A live read-only probe of
kingdom 830 confirmed 15 board entries, null alliance tag/name, and null `fid` on a
member's UID profile; a by-fid profile lookup returned full identity fields. The
autocomplete regression test blocks metadata beyond Discord's response window and
checks that all 15 AID choices return after the leaderboard. The bot log also showed
a 2.40-second autocomplete timeout on a cold lookup before this timing fix. The
deployed handler returned all 15 kingdom 830 choices in 0.58 seconds in a live
read-only probe. A separate slow-board probe returned the temporary loading choice
at 2.40 seconds while its lookup continued. The MightPulse integration was tested
against its published contract with mock responses;
no MightPulse key is configured in this workspace for a live end-to-end import.

On 2026-09-25, the public MightPulse kingdom endpoint returned names and tags for all
15 AIDs in the KingShot kingdom 830 board, in the same order. A live read-only directory
probe returned `[KOR] Serendipity`, `[FFL] FireLeague`, and `[FKA] FateKillsAll` among
the choices in 0.46 seconds. Mocked tests cover source identity checks, named choice
labels, and fallback to the KingShot board when the directory fails.

- The **Prep dossier** button of a `/kvk` comparison uses `GET /v1/kingdoms/{kid}/castle?kvk=true&resolve=true` (retried once without `kvk` on a 500/502), kingdom board `1` through the ranked-alliance resolver, and boards `3`/`4` with `resolve=true&limit=5`, plus kingshot.net KvK history. A cold dossier costs about 4 Data API calls plus roughly 5 alliance-resolution calls per kingdom; results are cached 10 minutes (60 s when a section failed), concurrent requests share one load, and at most 3 Data API calls run at once. The button has a 2-per-minute per-user cooldown. `get_kingdom_kings` and `get_player_reigns` are available in the client but not used by the dossier, because the castle response already includes reign history.

## KvK details

Added 2026-12-10. The bot takes the full KvK history and its results from kingshot.net
(`services/kvk_service.py`); this API adds what kingshot.net does not have:
- both sides' preparation points per day and in total;
- the times of all seven stages;
- the personal top of each preparation day.

The worker keeps them for every kingdom a server has set, in the table `kvk_seasons`
(`services/kvk_tracker.py`, migration `20261210120000`).

| Endpoint | What it gives | Login in the game |
|---|---|---|
| `GET /v1/kvk/matchups?kid=&season=` | Every pairing of a season on record (the newest season without `season`): the pair, `attack_side_kid`, `winner_kid` (often empty), `stage_ts`, and `prep` with `totals` and `per_stage` keyed by kingdom; `seasons` lists the seasons the API has (21–24 on 2026-12-10) | No: the API's ledger |
| `GET /v1/kingdoms/{kid}/kvk?refresh=` | The kingdom's pairing this season | From the ledger while the event runs, otherwise (or with `refresh`) live |
| `GET /v1/kingdoms/{kid}/kvk/prep?refresh=` | `points`, `opponent_points`, `per_stage` | As above; `prep` is absent outside the preparation days |
| `GET /v1/kingdoms/{kid}/kvk/leaderboard?rtype=&limit=` | One board with both kingdoms' players: `rank`, `uid`, `kid`, `score`, no names | Always live; never kept by the API |

How the fields map:

- `stage_ts` holds seven times:
  - indexes 0–2: matchmaking;
  - index 3: preparation starts;
  - index 4: castle battle starts;
  - index 5: castle battle ends;
  - index 6: the event ends.
- `sub_stage_ts` holds when each of the five preparation days ends. Day 5 ends when the battle starts.
- `rtype` 1–5 are the boards of preparation days 1–5. On 2026-12-09 they were still served after the event had ended. `rtype` 6 and 7 hold much larger scores and their meaning is unknown, so they are not used.
- The API's season number is kingshot.net's plus three: API 24 is kingshot.net 21, the battle of 2026-12-05.
  - The bot does not rely on that offset.
  - It matches a kept season to a kingshot.net row by the day of the castle battle (±1 day) and the opponent.

When the worker calls (one pass every 15 minutes; "live" means the call logs a character in):

| Call | When |
|---|---|
| Ledger, the newest season | Every pass while the kingdom's KvK runs, otherwise every 6 hours |
| Ledger, each older season | Once per worker start, for seasons not on record yet; one that could not be read is asked for with the next reading |
| A new pairing (`/kvk`, live off-season) | Only while kingshot.net's calendar says KvK is in preparation or battle (hourly), or starts within 4 days (every 6 hours). Every 24 hours when the calendar cannot be read. Never otherwise. |
| Preparation points (`/kvk/prep?refresh=true`, live) | During preparation, when the ledger's points are 2 hours old or more, at most every 2 hours |
| The running day's top (`/kvk/leaderboard`, live) | During preparation, every 2 hours, kept as not final |
| A finished day's top (live) | Once after the day ends; retried every 6 hours until it is kept, for at most 7 days after the event |
| The result (`/kvk?refresh=true`, live) | Every 6 hours from the end of the battle until a day after the event, while the winner is unknown |

What is kept:
- A report that the API observed earlier than the one on record only fills empty fields. A missing value (the winner, the points) never clears one on record.
- Boards keep the top 50. Each side's first 10 players are named with one `POST /v1/players/resolve`, with names cached in memory. A finished day saved without names (the profiles were unavailable) gets them later, at most every 6 hours for 7 days after the event; the day itself is not read again.

Who reads it:
- `/kvk` in Discord: under the history, a field for the running, next or last KvK (up to 21 days after it ended). It shows the sides, the battle time (Discord's own timestamp), preparation by day and the kingdom's first players on the last day with a board. History lines also get both sides' points.
- The site's KvK page, the same, from the `kvk:<kingdom>` copy ([web.md](web.md#game-data-on-the-site)).
- For a kingdom no server has set, or whose newest kept KvK ended more than 14 days ago, the bot reads the ledger (no login) and keeps the answer 10 minutes in memory, a failure 1 minute. `/kvk` and the site wait for it 5 seconds at most and are shown without it otherwise.

Verification (2026-12-10):
- Mocked tests cover parsing both shapes of the points, keeping older reports from overwriting, each timing rule above, matching to kingshot.net and the `/kvk` field (`tests/test_kvk_tracker.py`, `tests/test_kvk_handler_ui.py`, `tests/test_kvk_seasons_migration.py`).
- One pass against the real API for kingdom 830 on SQLite kept:
  - seasons 21–24 with points per day;
  - for season 24 against K914, the five day tops, 50 each, with names and alliance tags.
- No live pairing call was made: the calendar said the next KvK starts on 2026-12-28.
- Not verified: a pass during preparation against the real API (none ran on 2026-12-10), and how long day boards stay available after an event.

## Alliance notices

Added 2026-12-23. A server manager picks one alliance of the server's kingdom and a channel
under `/settings` → **News & notices** or on the site's settings page; the worker (`handlers/alliance_notices.py`) posts that
alliance's in-game notice there each time it changes, in the server's chat languages.

`GET /v1/alliances/{aid}/notice?kid=` answers `{aid, kid, name, abbr, notice, notice_uid,
notice_time, manifesto}`: only the current notice, who wrote it and when. It took 1 to 4 s. A
wrong kingdom or an unknown alliance answers 404. The eleven notices read on 2026-12-23 were
plain text of 1 to 291 characters, one of them a single emoji; none had game markup.

When the worker calls:

| What | When |
|---|---|
| The servers' choices (database) | Every 2 minutes, so a new choice is posted soon |
| One alliance's notice | Every 10 minutes, once for all servers that chose it; 3 requests at a time; 5 minutes after a failed read |
| The author's name | Once per post, with `resolve_players`; the post is made without it if that fails |

What is posted:

- One embed per language of the server, in the server's order. A language the notice is
  written in shows the original; when it is in none of them, the original comes last under
  `Original · <language>`. A server without chat translation gets English. A notice with
  nothing to translate (an emoji) is posted as it is.
- The text is a player's, so its Markdown is escaped and nothing in it can ping.
- An empty notice is not posted. The same words published again are a new notice.

What is kept: four columns of `guild_configurations` (migration `20261223120000`), the
alliance's id and name, the channel, and `alliance_notice_last`, the time and a digest of the
notice posted last. Decisions:

- The marker is claimed in the database before posting and given back when the post fails, as
  for the update news, so two workers cannot post the same notice and a restart does not
  repeat it.
- Choosing another alliance or channel clears the marker: the current notice is then posted
  within a few minutes, which shows the manager that it works.
- A new kingdom clears the alliance, because the ids belong to a kingdom. `/settings` and the
  site both say so. The channel stays.
- The rules are in `services/server_settings.py` for both. The site sends only the alliance's
  id: the bot finds it in the kingdom's list, which also gives its name, and refuses one that
  is not there. The site loads that list with the job the alliance import uses, on a button,
  so opening the page asks the game nothing.
- After three failed translations a notice is posted as it was written.

Known limits:

- A notice that was replaced within the same 10 minutes is never seen.
- The menu offers the kingdom's 15 strongest alliances, the list the alliance import uses.
- An alliance that was disbanded or moved to another kingdom answers 404. The worker writes
  that to its log and posts nothing; the manager is not told.

Verification (2026-12-23): mocked tests cover the order of languages, posting once across
restarts, failed reads, translations and posts, a closed channel, the menus, the site's form
and the migration (`tests/test_alliance_notices.py`, `tests/test_guild_config_handler.py`,
`tests/test_server_settings.py`, `web/tests/pages.test.tsx`). A read-only run
against the real API and NVIDIA read the notice of `[KOR] Serendipity` in kingdom 830 and
translated it into English and Ukrainian in 2 s. Not verified: a post in a real Discord server.

## Client Etiquette

The API sits in front of a real game gateway session. Keep usage modest:

- Avoid tight polling loops.
- Cache repeated reads on your side when practical.
- Prefer `POST /v1/players/resolve` over many parallel player calls.
- Avoid heavy map sweeps from public Discord commands.
- Add cooldowns or admin gates for expensive bot commands.
