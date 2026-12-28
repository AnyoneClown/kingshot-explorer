# Redeeming gift codes

How the bot talks to the game's gift-code service: which kingdom it sends, what the answers
mean, and how the requests are spread over proxies. Where codes come from and what people see
is in [README.md](../README.md).

## The kingdom of an account

Gift-code redemption uses the in-game Governor ID as `fid`, but the Century Games
redemption API also requires the player's current kingdom. The bot normally reads `kid`
from the player's `registered_players` database record and asks nobody. If no kingdom is
stored, it reads the player's profile from the [game data API](game-data-api.md) before
redemption.

Players can transfer kingdoms, making the database value stale. When Century Games
returns `USER INFO ERROR`/`40020` for a request made with a cached kingdom, the bot
reads the player's profile again. If it names another kingdom, the bot retries the
redemption once with that kingdom and updates the stored name, kingdom and Town Center
level. It does not retry when the kingdom is the same or the lookup fails, preventing a
lookup/retry loop.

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

## Gift-code proxies

The pool assumes the 30-requests-per-minute limit is counted per address, so redemption
can be spread over HTTP proxies. `GIFT_PROXY_URLS` lists proxy URLs; `GIFT_PROXY_LIST_URL` points to a
downloadable list with one `ip:port:user:pass` (or `ip:port`) per line, the format of
Webshare's download link. The list is read when the bot is ready and again every hour,
because the provider replaces proxies; when a download fails, the current proxies stay.

- One `KingshotAPIClient` per proxy, plus one direct client that is always in the pool.
  Each client has its own two-second limiter; requests take the clients in turn.
- As many players are in flight as there are usable clients, but never more than
  `MAX_REDEEM_CONCURRENCY` (8): a player without a stored kingdom also costs a profile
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
result is the summary card in the server's gift-code channel. A result has a category
(`categorize_result`); an account without an answer (an outage, a rate limit, a failed
lookup) is `unanswered`, which is not a refusal and is tried again. Pending codes are stored
in the database and resume after a bot restart.
