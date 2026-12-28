# Game data API (Jeabslist)

Players, alliances, kingdoms, rankings and KvK come from the public API of
[jeabslist.com](https://jeabslist.com), version 1. It replaced the old KingShot Data API
(`ks.jeab.dev`) on 2026-12-23. The API's own contract is in
[jeabslist/api-v1.md](jeabslist/api-v1.md); this page says how the project uses it, what the
answers really look like, and [where each old address went](#from-the-old-api-to-the-new-one).

The client is `services/jeabslist_service.py` (`JeabslistService`). In the code it is called
`kingshot_data_service` wherever a handler or a service takes it.

## Setup

```env
JEABSLIST_API_TOKEN=...            # required; from the account page on jeabslist.com
JEABSLIST_API_BASE_URL=https://jeabslist.com   # optional
JEABSLIST_TIMEOUT_SECONDS=30                   # optional
```

The bot and the worker need the token; the site does not (it never asks the game, see
[web.md](web.md)). It is sent as `Authorization: Bearer`, never in an address and never
logged. The API refuses the default names of HTTP libraries, so the client gives its own
`User-Agent`.

The plan must be **Premium**: rankings, stored heroes, preparation boards, a player's history
and the kingdoms of a transfer group answer `402 premium_required` on a smaller one. `/status`
and the message to the owners say so in those words.

## The request budget

10 requests a second, 100 a minute, 8,000 a day, all for one token. The bot, the worker,
a local copy of the bot and any script or connector with the same account share them.

- Each process starts at most 5 requests a second and 50 a minute (`Pace`). Lists of players
  (`get_player(..., bulk=True)`: the public sign-up, more than four Governor IDs at once, photos)
  take 25 of these at most, so that somebody's `/player` need not wait for a list.
- A `429` or `503` that asks for at most 10 seconds is waited out. After a longer `429` the client
  answers `RATE_LIMITED` at once until the time is over; a longer `503` is `GATEWAY_ERROR`, and the
  next call asks again.
- When the day is used up the code is `DAILY_LIMIT`, and one request in 30 minutes looks whether
  that is over. Nobody waits in the line then: those in it leave at once.
- Work nobody is waiting for (photos, KvK details), and a player's history on the site, asks
  `has_spare_budget()` first and stops when 1,500 requests are left for the day. The count comes
  from `X-RateLimit-Remaining-Day`; one older than an hour is dropped, or a process that does
  only background work would never start again.
- Every answer counts, also a stored one (`?cached=1`) and a 404.

There is no health address. `get_health()` takes any answer of the last 15 minutes as proof and
otherwise makes one small read (`/kvk/matchups?kid=1`). A refused token or plan (401, 402, 403)
is reported for an hour or until the same address answers again: most addresses still work on a
smaller plan, so a success elsewhere proves nothing.

## What the answers mean

- **Players are Governor IDs.** The internal `uid` that some rows carry cannot be looked up.
  Never send one: both are plain numbers of the same size, so a uid can be somebody else's
  Governor ID and the answer would be a stranger.
- **Only 404 means "does not exist".** Everything else that fails means "could not be read".
  With `cached=1` a 404 says only that nothing is stored, so an ID is never checked that way.
  A 404 without the API's own `error` in it is a proxy's page and is treated as an outage.
- **0 and "" often mean "not collected yet"**: Town Center level, kingdom, VIP, kills, Mystic
  Trial, Transfer Score, a member count, a tag, a name.
- `level` was 1 on every profile we read. The Town Center level is `town_hall_level`, on the
  same scale as before (30 and below plain, 35 is TG1, 70 is TG8).
- Alliance tags are case-sensitive: `KOR`, `kor` and `Kor` are three alliances of one kingdom.
- **Heroes are a stored snapshot** (`hero_gear`, inside the profile), with its date in
  `fetched_at`. A player without one has no `hero_gear`. A hero in the training camp has `lv: 1`
  and the real level in `training_lev`.
- **An alliance nobody has asked about before** answers with member rows whose `id` is `""`. The
  IDs arrive over the next 2.5 to 4 minutes. `updated_at` of the year 1 with no members means the
  roster was never read, not that the alliance is empty.
- **Tower rankings** (types 21 to 26) still carry the tower in the score:
  `(type - 20) * 10000 + stages`.
- A transfer event without `event=` is the **last** one, not the next, and the groups are cut
  anew for each event: find a kingdom's group by `min_kingdom` and `max_kingdom` of that event.
- `final: true` on an event's ranking means "the last one we have". It is the final result only
  when `captured_at` is not before `end_ts`.

## Players

`PlayerInfoService` (`services/player_info_service.py`) is the lookup behind `/player`, adding
accounts and the gift codes. A 404 is "no such player". Any other failure, and an answer without
an `id`, raises `PlayerLookupUnavailable`, and people are told to try again, not that their ID is
wrong.

- **Gift codes.** An account is looked up only when its kingdom is missing or the game refused
  the stored one. A failed lookup is final only with `NOT_FOUND` or `BAD_REQUEST`; after
  anything else, and for a kingdom that was not collected yet, the account is tried again later.
  Such an account never holds up the code for the others.
  These lookups send `refresh=1`: the stored profile of an account nobody plays is days old and may
  be from before a transfer (on 2026-12-23 eight profiles up to five days old came back fresh in 1
  to 2 seconds). If the profile still names the refused kingdom, that is final.
- **A code does not wait long for a lookup.** When only accounts that could not be looked up are left,
  the code is finished after 6 passes, about an hour; its next run asks about them again.
- **Heroes** are drawn from the stored snapshot, and `/player` and `/scout` say of which day. A hero
  with `lv: 1` and no `training_lev` is drawn without a level, because the real one is not known.
- **Governor gear** is in `hero_gear.extras.lord_equipment[]`: `lords_equipment.equipid` is
  `slot * 1000 + level`, the charms are in `gems`. `lords_equip_show: false` means the player hides
  it, `gear_read: false` that it was not read. `/player` draws the row only when a worn item
  has a picture in `images/gear/`. The pictures end at level 8 and the profiles we read had 16 to
  39, so for now the row is practically never there. New pictures named by `equipid` bring it back
  without a change in the code.
- A `/scout` row without a Governor ID is drawn from the ranking alone: its `uid` cannot be
  looked up.

## KvK details

The record of every KvK comes from kingshot.net (`services/kvk_service.py`). This API adds the
pairing and the stage times from the draw on, both sides' preparation points, the top of each
preparation day, and the winner as soon as it is decided. The worker keeps them in the table
`kvk_seasons` for every kingdom a server has set (`services/kvk_tracker.py`), one pass every
15 minutes. Each read asks `has_spare_budget()` first.

| Read | When |
|---|---|
| `/kvk/matchups`, one for all kingdoms | Every 6 hours; hourly from the draw to the end of the event (9 of 28 days). After a failure the next pass asks again |
| `/kvk/matchups?kid=` | Only for a followed kingdom that is missing from the full list, once in 24 hours |
| `/kvk/matchups?season=` | An older season a followed kingdom lacks, once per start of the worker |
| `/kingdoms/{kid}/kvk/prep?season=&board=` with today's day | Hourly during the preparation: the points, the days and the running day's top in one answer |
| The same for a finished day | Until its top is final: hourly on the first day, then daily. The last day also until the final points and the attacker are known, and in the first 3 hours at every pass until its points are decided: the post that the battle is on waits for them |
| `/kingdoms/{kid}/kvk` | From the end of the battle until it is decided: hourly on the first day, then daily |

What is still missing 7 days after the event is asked for once more and then left until the
worker restarts. A day of preparation costs about 26 requests per kingdom and 24 shared by all.

**Times.** `stage_ts` holds seven boundaries. The same distances from the start of the battle
were found in seasons 22 and 24, so an answer that has only the battle's time gives them all. A KvK
comes every 28 days.

| Index | What starts or ends | From the battle's start |
|---|---|---|
| 2 | The draw | −554,400 s |
| 3 | The preparation starts | −468,000 s (5 days 10 hours) |
| 4 | The castle battle starts | 0 |
| 5 | The castle battle ends | +43,200 s (12 hours) |
| 6 | The event ends | +223,200 s |

**`/kvk/matchups`** has the season only at the top level. `kingdoms` is the pair; a single kingdom
in it sits this KvK out. `prep` has totals by kingdom and no days. It names no attacker, and a
winner only while `results_published` is true (it was false for season 24).

**`/kingdoms/{kid}/kvk/prep`** answers from the side of the kingdom asked about: `totals` and
`days[].points` are `{kid, opponent}`, `days[].closes_at` is the end of the day.

- The attacker is the kingdom of the pair that is not `battle_host_kid`. The winner of the
  preparation attacks, so it is taken over only once the preparation has ended; until then nobody is
  called the attacker. If the host never comes, `prep_winner` of the record decides.
- `board=1` to `5` is a day's top with both sides mixed: 200 rows in season 24, 100 in season 21. It
  becomes final 5 to 45 minutes after the day closes. We keep every player of our own kingdom
  (for the sums by alliance in the KvK news) and the first ten of the opponent; `/kvk` and the
  site get ten of each side. Tops kept before 24 December 2026 have ten of each.
- 0 points on both sides mean "not read yet". A day that is running, or was last read before it
  closed, has no leader.
- Without `season` it answers for the newest season **with preparation data**. Between the draw and
  the preparation that is the KvK before.

**`/kingdoms/{kid}/kvk`** is the record. `battle_winner` counts only when `decided` is true. `ts` is
the start of the battle, midnight of that day or the moment the castle fell, depending on where
the row came from, so only the day is compared. `castle_taken_from` is the kingdom that lost its
castle and `conquering_king` who became king there; some rows lack both. Nothing says who holds a
castle now.

**Seasons** have the game's own numbers, 3 above kingshot.net's. The code does not rely on that: a
season is matched to a row of kingshot.net by the day of the battle (one day off is allowed) and
the opponent.

For a kingdom no server has set, `/kvk` and the site ask the API: the preparation, and the pairs
too when a newer draw may be out. The answer is kept 10 minutes, a failure 1 minute. `/kvk` waits 5
seconds for it, the site's job 30, and both do without it after that. Such a kingdom has the
days and the attacker, but no daily tops.

The button **Top alliances and players** under a `/kvk` comparison makes three requests per kingdom
(`services/kvk_dossier_service.py`): the kingdom (its alliances and players by power), ranking 4 and
the record. They are kept 10 minutes, or 1 minute when a part failed. The kingdom's `grade` is not
shown: nobody in the game knows that scale.

## KvK news

Added 2026-12-24. A server manager picks a channel under `/settings` → **Channels** or on
the site's settings page; the worker (`handlers/kvk_posts.py`) posts the news of the KvK of the
server's kingdom there. There are seven in a KvK:

| News | Posted when | What it says |
|---|---|---|
| `draw` | The opponent is known | When the preparation and the battle are, earlier meetings, each kingdom's record, a card with the top alliances and players by power |
| `day1` to `day4` | The day's points are decided and its top is final, usually within an hour of the day's end | Who won the day and by how much (the title), who leads the preparation, days won, our three first alliances in the day's top, a card with the top five of each side |
| `day5` | The day's points are decided, usually within half an hour of the battle's start | The castle battle is on: who attacks and who defends, until when, who won the preparation, the day's score, a card with the top five of each side |
| `result` | The winner of the battle is known | Who took or held the castle, how the preparation ended, when the next draw is |

All of it is read from `kvk_seasons`, so it costs no requests. Only `draw` asks for the
kingdoms' tops and records: six requests, once per KvK and kingdom. The worker looks every 5
minutes, and every 30 between two KvKs.

Decisions:

- **One piece of news is fresh at a time**, until the next stage ends (`fresh_news`). A server
  that picks a channel on day 3, or a worker that was down for two days, gets the newest one and
  no pile of old ones. One that picks it when the castle has already fallen gets the winner, not
  the battle, also before the battle's time is up. The winner stays news for 4 days.
- `guild_configurations.kvk_post_last` (migration `20261223200000`) holds
  `kingdom:season:news` of the last post. It is claimed before posting and given back when the
  post fails, as for the alliance notices. A new channel clears it, so during a KvK the fresh
  news appears there at once and shows that the channel works. A new kingdom needs no clearing:
  its marker differs.
- A day whose top is not final 3 hours after its end is posted with the top as it is, or without
  one. The fifth day does not wait for its top at all, because the battle is on by then; the card
  says when the top was read before the day ended. A day whose points are not decided is not posted.
- The attacker is named only when the game has named the host. Until then the title is "The castle
  battle is on: K830 against K914", and it is not corrected afterwards.
- The text is in the server's language (`post_locale`: English or Ukrainian). The pictures and
  the names of kingdoms, alliances and players stay as they are.
- A comparison that did not load is asked for again twice, 10 minutes apart, then the opponent is
  posted with what there is.
- The shares by alliance cover only our players in the API's list for the day (200 rows with both
  kingdoms mixed), and the post says so. They are not the alliance's whole contribution.
- Off until a channel is picked. Nobody is pinged: event pings before a KvK are in `/reminders`.

Known limits:

- The pairs are read hourly after the draw, so the opponent can be up to an hour late. A winner
  the API learns later than a day after the battle is noticed once a day.
- A kingdom that sits the KvK out gets no post.
- A channel where the bot may not attach files gets the card's rankings as text.

Verification (2026-12-24): `tests/test_kvk_posts.py` runs a whole KvK (season 24 of kingdom 830)
through SQLite with a fake Discord: each stage once, across restarts, failed posts, late data, a
new channel; `tests/test_guild_config_handler.py`, `tests/test_api_manager.py` and
`web/tests/pages.test.tsx` cover the setting. Not verified: a post in a real Discord server.

## The next KvK

`/kingdoms/{kid}/kvk/forecast` (`get_kvk_forecast`, `services/kvk_forecast_service.py`) is `ready`
only between two KvKs. It gives the expected draw and battle and two ranges of kingdoms the opponent
comes from: `bracket` is right about 97% of the time, `group` is certain. The site shows
`bracket`, and `group` when it is missing; `/kvk` names only the five kingdoms closest in
strength. The start of the preparation is not in the answer: it is 468,000 s before the battle.

It is shown until the expected time of the draw, and not while a KvK is drawn or running. An answer,
also "not ready", is kept 6 hours and a failure 5 minutes. `/kvk` waits 5 seconds for it, the site's
job 30.

Kingdom 830 on 2026-12-23: the draw on 2026-12-27 at 00:00 UTC, the preparation from 2026-12-28 at
00:00, the battle on 2027-01-02 at 10:00, `bracket` 588–927, `group` 588–1086.

## Transfers

kingshot.net counts down to the transfer; `services/transfer_service.py` adds the kingdoms of the
group, the power limit, the kingdom's place in the group by Transfer Score and its chance to be a
Leading kingdom (`get_transfer_groups`, `get_transfer_group`). The two sources name no common event,
so they are joined by the date:

- **Counting down:** the first event marked `upcoming` (a field the contract does not mention;
  without it the first future date), and only when its date is at most one day from kingshot.net's.
- **Running:** the event that started last, at most 14 days ago. It stays until kingshot.net
  counts down again.

Reading the groups:

- `power_cap` has `ordinary`, and `predicted: true` when the number is the API's guess. Groups that
  are not `announced` are a guess as well. Both are shown as expected.
- The newest group is open-ended (`max_kingdom: 99999`) and has no limit.
- `transfer_group_rank: 0` means no reading. "84th of 169" counts only the kingdoms that have a
  place.
- `leading` (0 or null is "not known"), `transfers_in` and `transfers_out` are not read.

The groups are kept 12 hours for all kingdoms and the places 24 hours per group. After a failure
the next try is in 10 minutes and the last good answer stays in use. `/calendar` shows the group and
the limit only, so it asks for the groups alone and waits 5 seconds. The site's job waits 20; when
only the places are late, the site shows the group and the limit without them. What `/calendar` says
with it: [event-calendar.md](event-calendar.md#the-transfer-group).

## A player over time

The site's player drawer shows the power and kills of the last 90 days and the last five KvK
preparations (`services/player_history_service.py`): `/players/{id}/history` with up to 250 readings
(`get_player_history`) and `/players/{id}/prep` (`get_player_prep`). If one of the two fails,
nothing is saved, so that half a history is not kept for a day as if it were whole.

- Readings are stored when something changed: hours, days or weeks apart. A reading without its
  power or kills, or with a 0, is unknown.
- A change is told over about 30 days (25 to 40), with the number of days it really took. Power that
  drops for a day while troops are away is never the start or the end of one.
- Points marked `partial` or `limited`, or of a season that is not final, are shown as "at least".
- The preparation answer has no date. The day of the battle is the Saturday of the week in which the
  player's points last changed.
- The rating, tier, badges, missed preparations and deductions are never read or saved.

## Rankings

`services/leaderboard_service.py` offers 22 rankings of a kingdom, each its top 100. Left out are
the power of buildings (10), of technology (11) and of heroes without gear (12), because a
Discord menu holds 25 entries, and 27 and 28, which are empty outside their season.

- **Alliance Power** (1) is made from the kingdom's list of alliances, because the API ranks only
  players. It has no time of reading.
- A ranking is read in the game once a day at most; `fetched_at` says when. `entries: []` with a
  `fetched_at` is an empty ranking, without one it was never collected.
- A 404 means that the kingdom is not known, except `unknown_board_type`.
- An answer is kept 30 minutes in the bot, and the site's copy an hour.
- Rows carry the Governor ID and the name, so the rankings in memory also find a player by name for
  `/player` (`known_players`, `EventBoardsService.kept_boards`), whatever their age. No request is
  made for it: a name that no opened ranking has is not found, and there is no search over a whole
  kingdom.

**Events.** `services/event_boards_service.py` reads `/kingdoms/{kid}/events` (`get_kingdom_events`)
once per kingdom for all events and keeps the top 100 of those that run or ended lately.

- A run is known by the event's number and its start: an event of two days comes back under another
  number, and the same number comes back later.
- The results are final only when `captured_at` is not before the end, whatever `final` says.
- With `scope` `group` or `match` the game ranks several kingdoms together. Rows of other kingdoms
  (`kingdom_id`) are left out and the places counted anew. The Strongest Governor has rows without a
  kingdom that are the kingdom's own top, so they stay.
- A row may lack its Governor ID, name or tag. Its `uid` is not a Governor ID and is not read.

## Alliances and the import

`/kingdoms/{kid}` lists the kingdom's 100 strongest alliances in one request. The list behind
`/giftadmin import`, the import on the site and the menu of the alliance notices is kept 10 minutes
(`handlers/gift_alliances.py`); after a failed or empty answer the kingdom is not asked about for 30
seconds.

- **Only the alliance ID identifies an alliance.** In kingdom 1201 the tag LGD is there three times.
  A tag typed by a person must match exactly, letter case included, because the list may lack the
  alliance they mean; a tag that several share is refused.
- **Many have no name yet:** 73 of the 100 in kingdom 1201 on 2026-12-23, the first of them 10th by
  power. They are left out of the lists unless no alliance of the kingdom has a name.
- The IDs are the same numbers as in the old API, so a choice saved for the notices stays right.

The import reads `/alliances/{aid}?kid=`, always with `kid` and never with `cached=1`, which answers
404 for an alliance nobody has asked about. `id` must be the alliance asked for and `kingdom` the
right one or 0. A member row has `id`, `name`, `power`, `town_hall_level` and `rank`, and no
photo. Who has an ID is put on the list at once. While rows come without IDs the bot reads again
every 20 seconds for up to 5 minutes, adds those whose ID has come, and says how many had none.

## Photos

`avatar_url` of a profile is `https://jeabslist.com/avatars/…` for a photo the player uploaded and
`https://jeabslist.com/assets/preset_avatars/<number>.png` for one of the game's portraits, which
counts as no photo. An empty address means unknown, and the stored photo stays.

`services/player_avatar_service.py` checks 10 players every 30 minutes, those never checked or
checked more than a week ago, and once a minute up to 20 whose drawer someone opened on the site. It
stops at a failure that would be the same for everyone (a refused token, a limit), after
three unreadable players in a row, and when `has_spare_budget()` is false. A player who cannot be
read is asked about again an hour later. Addresses saved before the move name the game's host (`got-global-avatar.akamaized.net`);
they still load, and each photo is downloaded once more when its new address comes.

## Requests per feature

| Feature | Requests | An answer is kept |
|---|---|---|
| `/player`, a player card in chat | 1, and ranking 20 of the kingdom for the place | the ranking 30 minutes |
| `/scout` | 1, and 1 per player shown (11 at most) | not kept |
| Adding accounts | 1 per Governor ID | not kept |
| Gift codes | 1 per account whose kingdom is missing or was refused | the kingdom, in the database |
| Alliance list and import | 1 and 1; up to 16 for an alliance never read before | the list 10 minutes |
| Rankings | 1 per ranking and kingdom | 30 minutes, on the site an hour |
| Rankings of events (the menu and the suggestions of `/leaderboard`) | 1 per kingdom, for all its events | an hour in the bot, 3 hours on the site; a failure 5 minutes |
| KvK details | see [the table above](#kvk-details); none on opening `/kvk` for a followed kingdom | in the database |
| KvK details of another kingdom | 1 or 2 | 10 minutes |
| Top alliances and players, under a `/kvk` comparison | 3 per kingdom | 10 minutes |
| The next KvK | 1 per kingdom | 6 hours |
| Transfers | about 4 a day for all kingdoms and 1 a day per group | 12 and 24 hours |
| A player over time | 2 per player | an hour in the bot, a day on the site |
| Photos | 480 a day at most, and 1 per player opened on the site | a week, a day for a player opened on the site |
| `/status` and the owners' alerts | 1 when nothing was asked in the last 15 minutes | 15 minutes |

## From the old API to the new one

| What | Old (`ks.jeab.dev`) | New (`/api/v1`) | Client |
|---|---|---|---|
| Profile | `/v1/players/by-fid/{fid}`, `/v1/players/{uid}` | `/players/{fid}` | `get_player` |
| Fifty profiles by uid | `POST /v1/players/resolve` | none needed: rows carry Governor IDs and names | |
| Heroes | `/v1/arena/{uid}` | `hero_gear` inside `/players/{fid}`, or `/players/{fid}/hero-gear` | `get_player`, `get_hero_gear` |
| Alliance and members | `/v1/alliances/{aid}`, `/{aid}/full` | `/alliances/{aid}?kid=` | `get_alliance` |
| Alliances of a kingdom | ranking 1 plus one read per alliance (or MightPulse) | `/kingdoms/{kid}` | `get_ranked_alliances` |
| Ranking of a kingdom | `/v1/leaderboards/kingdom/{type}` | `/kingdoms/{kid}/leaderboards/{type}` | `get_kingdom_board` |
| A player's place in a ranking | `/v1/leaderboards/search` | the same ranking, by `player_id` (top 100) | `get_kingdom_board` |
| Ranking of all kingdoms | `/v1/leaderboards/global/{type}` | **none** | |
| Alliance Kills (ranking 2) | `/v1/leaderboards/kingdom/2` | **none** (`400 not_a_player_board`) | |
| King, reigns | `/v1/kingdoms/{kid}/castle`, `/kings`, `/v1/players/{uid}/reigns` | **none**; castles taken and lost in KvK are in `/kingdoms/{kid}/kvk` | `get_kvk_record` |
| KvK pairs | `/v1/kvk/matchups` | `/kvk/matchups` | `get_kvk_matchups` |
| KvK of a kingdom | `/v1/kingdoms/{kid}/kvk` | `/kingdoms/{kid}/kvk` | `get_kvk_record` |
| Preparation points and each day's top | `/kvk/prep`, `/kvk/leaderboard` | `/kingdoms/{kid}/kvk/prep?season=&board=` | `get_kvk_prep` |
| Health | `/healthz` | **none**, see above | `get_health` |
| Alliance notice | `/v1/alliances/{aid}/notice` | **none** for an alliance of one's choice (the paid Alliance Tracker has them for the alliance it follows) | `AllianceNoticeSource` |

Because of that last row the old API is still asked for one thing.
`services/alliance_notice_source.py` is all that is left of the old client; it needs
`KS_DATA_API_KEY`, and without the key only the notices stop. See
[the old page](kingshot-data-api.md#alliance-notices).

## What else the API offers

Looked at on 2026-12-23 with live reads for kingdom 830.

| Address | Used | Why |
|---|---|---|
| `/kingdoms/{kid}/kvk/forecast` | yes, `/kvk` and the KvK page | Dates of the next KvK and the range the opponent comes from. The chance of a single opponent is about 2% at best, so no percentages are shown. |
| `/transfers/groups`, `/transfers/groups/{group}` | yes, `/calendar` and the Calendar page | Who may move where, the power limit, the kingdom's place in its group. `transfers_in` and `transfers_out` are always equal and mean nothing. |
| `/players/{id}/history`, `/players/{id}/prep` | yes, the player drawer on the site | Power and kills over time, preparation results. The rating, tier and badges are the API's own judgement of a person and are left out. |
| `/kingdoms/{kid}/events` | yes, `/leaderboard` and the Rankings page | One answer holds all events (about 150 KB). |
| `/kingdoms/{kid}/events/{id}`, `/stages` | no | History of one event and the winners of each closed day. Worth adding if people ask for it. |
| `/players/{id}/standings` | no | The dates of single places can be months old, and every read costs a request per player. |
| `/kingdoms/{kid}/calendar` | no | Has no KvK or transfer entry and no names our pictures and pings go by; kingshot.net has both ([event-calendar.md](event-calendar.md)). |
| `/tyrant`, `/tyrant/groups/{gid}`, `/tyrant/kingdom/{kid}` | later | Good data, but the event is over until about 8 February 2027. |
| `/battle-sim/simulate`, `/battle-sim/catalog` | later | Needs a long form, so only the site could offer it. See [jeabslist/battle-sim-api.md](jeabslist/battle-sim-api.md). |
| `/players/{id}/island…`, `/islands/leaderboard` | no | Visits are days old and cover few islands (46 in kingdom 830). Island Prosperity is ranking 18. See [jeabslist/island-api.md](jeabslist/island-api.md). |
| `/kingdoms/{kid}/map` | no | 40 scans a day, and only banners without `kinds=`. |
| `/me/trackers`, `/alliances/{aid}/tracker…` | no | Alliance Boost: Premium, the plan of our token, includes it for one alliance, and it is switched on at jeabslist.com. Not switched on as of 2026-12-24 (`/me/trackers` answered an empty list). Another booster can share a tracker with our account. Bear Hunt damage, attendance, time online, troops, rallies and chat are only there: a "tracker character" in the game reads them. The contract does not say whether an alliance has to let that character in. Members, ranks, names and power are in `/alliances/{aid}` too, so daily copies of it would show who joined, left, was promoted or grew, from the first copy on. |
