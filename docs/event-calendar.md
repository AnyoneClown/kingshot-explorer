# Event calendar (kingshot.net)

The bot shows a kingdom's in-game event calendar with `/calendar`, posts this week's calendar every
day to servers that asked for it, and lets the chat model answer calendar questions. The data comes
from the public kingshot.net API, the same source as <https://kingshot.net/calendar>. Only the
[transfer group](#the-transfer-group) comes from Jeabslist.

## Source API

`GET https://kingshot.net/api/events?kingdom=<n>&week=<1-4>`
(specification: <https://kingshot.net/api-docs/openapi.json>, operation `getEvents`)

- No API key. Limited per IP address: 120 requests per window, reported in the
  `X-RateLimit-*` headers; `429` carries `Retry-After`. Responses are cached upstream for 60 s.
- `kingdom` defaults to 1. `400` means an invalid number, `404` a kingdom the site does not track.
- `week` is a week of the four-week cycle that started on 2025-12-08. It defaults to the
  current week; values above 4 are treated as 4. **There is no way to ask for a calendar date**:
  the site's own pages use `?week=YYYY-MM-DD`, the API does not.
- The response is not wrapped in the `status`/`data` envelope the other kingshot.net endpoints use.

Fields the bot reads:

| Field | Meaning |
| --- | --- |
| `timestamp` | Server time of the response (UTC). |
| `kvk`, `transfer` | The running or next KvK / transfer: `phase`, `phaseName`, `eventNumber`, `icon`, `timeLeft.total` (milliseconds). KvK phases: `preparation`, `battle`, `countdown`; transfer phases: `pre-transfer`, `invitational`, `open`, `countdown`. |
| `calendar.currentWeek` | Current week of the cycle (1–4). |
| `calendar.events[]` | `title`, `event` (stable id), `type`, `startUtc`, `endUtc`, `isMainEvent`, `confidence`, `phase`, `precision`. |

Normalization (`services/kingshot_calendar_service.py`):

- `endUtc` is inclusive (`…T23:59:59.999Z`). It is rounded up to the boundary, so `end` is
  exclusive and an event that "ends Friday" has `end` = Saturday 00:00 UTC.
- `type` is one of `WAR`, `ALLIANCE`, `GROWTH`, `DEALS`, `SPECIAL`, `PACK`. The specification
  omits `PACK`, the API returns it. Unknown types are shown as `SPECIAL`.
- `confidence: "probable"` marks a date that follows the usual rotation but is not confirmed;
  the bot says "estimated" in text and marks it on the pictures (**EST.** on Today, a hatched bar on
  a week).
- `phase: "battle"` is the fighting window of a longer event (KvK, Tri-Alliance Clash); it is
  shown as "<title> battle". `precision: "day"` means the hour is unknown.
- `kvk`/`transfer` carry only a remaining time, so the moment the phase changes is computed as
  `timestamp + timeLeft.total`.
- Long events appear in every week they touch; weeks are merged and duplicates dropped by
  (`event`, `phase`, start, end).

## Loading and caching

`KingshotCalendarService.get_calendar(kingdom)` loads the current week and the one after it
(two requests) and merges them into one `KingdomCalendar`.

- Cached per kingdom for 10 minutes; concurrent requests for a kingdom share one load; at most
  three requests run at once; at most 256 kingdoms are kept.
- If next week fails to load, this week is still returned (`includes_next_week=False`) and the
  Next week tab says so.
- If the site is unavailable, a cached calendar up to 6 hours old is served instead of an
  error. Event times are absolute, so an older copy stays correct unless the site changed a date.
- Errors: `KingdomNotTrackedError` (400/404 or a number outside 1–99999) and
  `CalendarUnavailableError` (timeout, network error, other status, unreadable body).

Known limitation: the API only knows the running cycle. In week 4 the "next week" request asks
for week 1 and gets the one that already passed (checked on 2026-12-21, in week 3: `week=1`
was 7–13 December), so the Next week tab is empty ("no dates for this week yet") until Monday
00:00 UTC, and a ping due before then for an event that starts right at Monday 00:00 is not
sent. The views select events by time, so stale weeks never show as current.

## `/calendar`

`/calendar [kingdom]` posts what is on today: the Today pictures, in English like every command's
public answer. Without `kingdom` it uses the server's kingdom from `/settings`; without either it
says privately how to give one. Works in direct messages with an explicit kingdom. Cooldown:
4 uses per 30 s per user.

Under it, as under the daily post, stand buttons for the views it does not show (**This week**,
**Next week**) and, for the server's own kingdom, a link to its calendar on the site. The buttons are
persistent (see [Daily post](#daily-post)), so a public calendar never has dead controls. Each opens a
**private copy** with the tabs **Today**, **This week** and **Next week**, in the language of whoever
pressed (`handlers/i18n.py`), with the words of the site's Calendar page; the pictures and the
names of the events stay English. A copy's tabs work for 14 minutes after the last press and are
disabled then, since Discord does not let the bot edit a private message for longer than 15.

A problem (a kingdom kingshot.net does not have, kingshot.net down) is told privately, in the
reader's language.

The text above the pictures has only what a picture cannot show (`handlers/calendar_handler.py`):

- **Today**, `/calendar` and the daily post: first what starts or ends later today at an hour of its
  own, on each reader's clock ("**Fishing Tournament** starts at 14:00, **Officer Project** ends at
  22:00."). What starts or ends at the reset, packs and events whose hour is not announced are left
  out; with nothing to say the line is not there. Then the KvK and the transfer ahead, with live
  countdowns.
- **This week** and **Next week** in a private copy: the title only.
- A footer only when a picture has an estimated date, to say what its mark means.
- Every picture has a description for screen readers: the events on it.

The pictures:

- **Today** — a *Running now* card (two-column grid: artwork, the last day of the event, a
  progress bar in the category color, and **NEW** / **LAST DAY** / **EST.** marks), and a
  second card with *Up next* (the next three days and anything that starts later today) and
  *Packs*.
- **This week** / **Next week** — a timeline, Monday to Sunday in game time (UTC): one row
  per event, one bar per run, today's column and the current moment marked, and a legend of
  the colors under it. Hatched bars are estimated dates, dim bars are over, hours are written
  only when an event does not run reset to reset. Packs get a timeline of their own.

### The transfer group

kingshot.net only counts down to the transfer. After that countdown the Today view adds, in one
sentence, what Jeabslist knows about the same transfer (`services/transfer_service.py`): the kingdoms
of the group and the power limit. For example: "Kingdoms 759 to 927, up to 585M power (expected)."
The newest group is open-ended ("Kingdoms from 2429 on.") and has no limit. "Expected" marks a number
that is worked out, not published by the game. The kingdom's place in the group by Transfer Score and
its chance to become a Leading kingdom are on the site's Calendar page; the place is also in
`/leaderboard`.

- While the transfer is counted down, the sentence appears only when the dates of the two sources are at
  most one day apart, so the group of another transfer is never shown. While it runs, it is
  that of the transfer that started last, within the last 14 days.
- `/calendar` waits at most 5 seconds for it and is posted without it otherwise.
- The daily post and the week tabs leave it out: it would be the same for weeks.

What is asked, how often, and what the answers mean:
[game-data-api.md, "Transfers"](game-data-api.md#transfers).

## Pictures

**The look of the pictures is the owner's decision.** Nothing that changes a picture (layout, font,
colors, size, what is on it, whether it is posted) is done without a before/after shown to the
owner and their yes. The redesign of 2026-12-23 was done without it and was undone on 2026-12-28.
The cards of today are the ones the owner approved that day, picture by picture.

`services/calendar_card_renderer.py` draws the cards with Pillow, styled after the calendar on
kingshot.net (its dark theme colors and its heading font, Space Grotesk). The canvas, fonts and
colors live in `services/card_drawing.py`, shared with the other cards the bot draws: gift-code
results (`gift_card_renderer.py`), KvK history and comparison (`kvk_card_renderer.py`), the
`/leaderboard` and prep-dossier rankings (`ranking_card_renderer.py`), the scout report
(`scout_card_renderer.py`), the heroes and gear of `/player` (`player_card_renderer.py`), the
event pings (`ping_card_renderer.py`), and the reminders dashboard
(`reminder_card_renderer.py`). `services/card_heroes.py` has what `/scout` and `/player` share:
how a hero is read from a profile, and how its picture, stars and gear are drawn.

- **One card per embed.** Discord fits an embed image into a small box (about 400 × 300
  points, not confirmed against a current client). One tall picture with everything on it is
  scaled down until the text is unreadable, so each card is its own image in its own embed,
  wider than tall where the content allows. The footer sits under the last card.
- Cards are laid out 440 points wide and drawn at 2.5× (1100 px), so they stay sharp on
  high-density screens and when opened full size. A card takes 10 to 50 ms to draw on a Mac,
  most of it for packing the PNG.
- Lists are capped (14 running, 6 upcoming, 6 packs, 20 timeline rows) with an "and N more" note, so a card cannot grow without bound.
- **No text under 10 pt** (`MIN_TEXT_SIZE` in `services/card_drawing.py`), with two exceptions:
  9.5 pt for the words around a value (the note of a header, "power" after a number, the level
  under a piece of gear) and 9 pt for the badges and the place numbers of the prep dossier.
  Discord on a phone shows an embed image about 340 dp wide, so a 440-point card comes out at
  about 0.77 and 10 pt at about 8 dp. A line that does not fit is cut or left out rather than
  drawn smaller. `tests/test_card_text_sizes.py` draws every card with awkward data and fails
  on smaller text, on text over other text and on text that leaves the card.
- **No picture counts down.** A post is drawn once and read for hours, so a card names the last
  day of an event, as the game does: one that ends at the reset (00:00 UTC) ends on the day
  before. An hour is given only for an event that ends at another time. The KvK and transfer
  lines in the embed text stay live.
- **Diagonal stripes mean an estimated date** and nothing else. A win and a loss, and a running
  and an ended event, differ in shape or brightness too, not in color alone.
- **Hero gear** has a frame in the color of its quality, the fifth digit of its item id (1 grey,
  2 green, 3 blue, 4 purple, 5 gold; any other id is grey). Gold gear past level 100 is in its red
  stage: it is drawn in red and counted from zero again, so a stored 159 is a red 59. Mastery is on
  `/player` only, in blue.
- **Two looks** (`services/card_theme.py`): Christmas from 1 December to 7 January, both
  included, in UTC, and the classic one for the rest of the year. The date is looked at when a card
  or an embed is made, so nothing has to be restarted; `BOT_THEME` (`christmas` or `classic`) fixes
  one instead. Snow stays in the header band, and only the first picture of a message has the
  lights.
- **Artwork** is bundled in `images/events/<event id>.png` (57 events and the Bear Trap paw; the events copied from
  `https://kingshot.net/images/events/<event id>.png`; the API's `event` id is the file
  name). For an event that is not bundled, the bot downloads the picture from that address
  once and keeps it in memory (misses are retried after 6 hours); with no picture at all the
  event gets a lettered tile in its category color. To bundle a new one, save the PNG under
  the event id.
- **Font:** `assets/fonts/SpaceGrotesk.ttf` (variable weight, SIL Open Font License, see
  `assets/fonts/OFL.txt`). It covers Latin only; event titles come from the API in English.
  Cards that print player or alliance names fall back, character by character, to the Noto
  fonts in `assets/fonts/fallback/` (Latin/Cyrillic/Greek, Chinese/Japanese/Korean, Thai,
  symbols; about 17 MB, OFL). Emoji and scripts that need shaping (Arabic, Indic) are left out,
  because the Pillow wheels have no shaping engine (`raqm` is unavailable on macOS and the Pi).
- Drawing runs in a worker thread behind a lock (FreeType fonts are not thread-safe) and
  results are cached per calendar, view and minute, so a daily post for many
  servers of one kingdom draws once.
- **Fallback to text:** if a card cannot be drawn, or the bot lacks **Attach Files** in the
  calendar channel, the same information is posted as embed fields (`build_today_embed` /
  `build_week_embed`). `/settings` warns about the missing permission.

New dependency: `pillow` (wheels exist for the Raspberry Pi's aarch64).

The posts carry no link or credit to the source: no button, no footer line, no title link.
Only error messages name kingshot.net, so a manager can tell where a problem comes from.

## Daily post

A server gets this week's pictures every day at **08:00 UTC** once a manager picked both a
**daily event calendar** channel and set the server's **kingdom** in `/settings`, or filled in
the setup form of the welcome, which does both at once. Picking a channel before a kingdom opens a
form for the kingdom and saves both. The post is titled by its day, since the text above the
pictures is about today, and it is in the server's language: Ukrainian when its chat languages
include Ukrainian and not English, English otherwise (`services/translation_languages.py`,
`post_locale`). The pictures are English.

- Settings live in `guild_configurations`: `kingdom_id` (the kingdom the server plays in, one
  per server; a general setting shown as **Kingdom** in `/settings`, so other features can
  default to it later), `calendar_channel_id`, `calendar_last_posted_on`
  (migration `20261112120000`), and where the last post is: `calendar_post_channel_id` and
  `calendar_post_message_id` (migration `20261228210000`).
- **One post in the channel.** When the new post is sent and saved, the one before it is deleted, also
  from another channel when the calendar's channel was changed. A new post that fails leaves the old
  one. A post that cannot be deleted (the bot does not see the channel any more) is logged and left;
  when Discord does not answer, it is deleted later.
- **Two processes post**: the bot after a change of the settings and the worker every day.
  `GuildConfigurationService.record_calendar_post` saves a post with the row locked and says which
  post is remembered now; the process whose post it is not deletes its own. The day's post for the
  current settings is not replaced by one for settings that changed while it was on its way, and no
  message by an older one: saved late, that one may have been deleted already.
- **A post the database could not save** is not posted again that day. The process keeps it in memory
  with the ones it replaces and saves it as soon as it can: before each pass of the worker, by itself
  after 30 seconds and then at growing intervals (10 minutes at most), and once more when it stops
  (`CalendarHandler._settle`). Only a process that is killed at that moment, or gets no answer from
  Discord twice in a row, and posts again after Discord has forgotten the nonce (a few minutes),
  leaves a first post that nothing knows. One killed between saving a post and deleting the one
  before leaves that one.
- The loop runs in the worker (`worker.py`; the bot until 2026-12-09), which posts over
  Discord's HTTP API with the bot's token ("Background work: the worker and Redis" in
  [web.md](web.md)). It wakes every ten minutes on the clock (so exactly at 08:00) and
  posts for every server the bot is in whose `calendar_last_posted_on` is not today. This
  is what makes it restart-safe: a worker that was down at 08:00 posts when it is back the
  same UTC day, and a restart never posts a day twice. The first pass also runs right
  after start-up. Each server's settings are read again just before its turn, because the bot may
  have posted meanwhile. Every attempt to put a day's calendar in the place of the same earlier post
  carries the same nonce, in the bot and in the worker, so a request repeated within a few minutes,
  because Discord's answer was lost, gives the first message and not a second one. After a lost
  connection it is repeated once at once.
- Changing the channel or kingdom in `/settings` (or on the site) posts the calendar immediately,
  from the bot, in place of the last post. It is a visible check and counts as that day's post; the
  panel reports the result or the problem (missing permissions, deleted channel, unknown kingdom).
- A failed post is retried on the next ten-minute mark. The reason is logged once per change,
  not every ten minutes.
- Posts are sent without mentions.
- The buttons under a post (**Today**, **Next week**) are persistent `DynamicItem`s with
  the kingdom in the `custom_id` (`calendar:<tab>:<kingdom>`), so buttons of old posts keep
  opening the right kingdom after restarts. They open a private copy for whoever presses them.
  A post made by the worker is the bot's own message, so its buttons reach the bot.
- `/status` names the daily calendar when the loop is stopped, from the worker's report in
  Redis, and tells a server manager when the bot cannot post in the calendar's channel.

The post time is the constant `DAILY_POST_TIME` in `handlers/calendar_handler.py`.

## Event pings

A manager picks calendar events (the KvK phases, Castle Battle and the other events
kingshot.net lists, and the alliance's two Bear Traps), a channel, how early (5, 10, 15, 30
or 60 minutes) and whom to mention (a role, @everyone or nobody); before each start of those
events the bot posts a ping there. Events that start at the same moment share one ping.

What a ping posts (`handlers/calendar_ping_post.py`, `services/ping_card_renderer.py`): a plain
message with a picture, in the server's language (Ukrainian when its chat languages include
Ukrainian and not English, English otherwise).

- **First line**: the mention, then `**Castle Battle** starts in 10 min` (several events:
  `**A**, **B** and 1 more start in 10 min`). Phone notifications show this line, so it names the
  events and how soon; the minutes are counted when the ping is sent. An event whose hour is not
  announced has its date and no countdown: `**Castle Battle** is on Jan 2`. The picture's description
  for screen readers is the same line.
- **Second line**: the time on each reader's own clock with a countdown
  (`<t:…:t> to <t:…:t> your time (<t:…:R>)`). It leaves out the end of an event that runs over days
  to a reset, because the picture names its last game day, and is not there when the hour is not
  announced, because the picture says so. One more line when the game has not confirmed the date.
- **Picture**: one card like the calendar's, in English, the day and hour of the start in its header
  and a row per event with its artwork on a tile in its category color, when it ends and how long it
  runs (`until 22:00 UTC, 12 hours`); a single event gets a larger row. Up to 8 rows, then
  "and N more". Artwork that is not bundled is downloaded as for the calendar's pictures; the ping
  waits for it 3 seconds at most (`ARTWORK_WAIT_SECONDS`), and then the tile has the event's letter.
- Without **Attach Files** in the channel the post fails with `403`, nothing is posted, and
  the bot posts once more without the picture, with the game time (UTC), the list of the events and
  whatever else the picture would say in the text, and records "Posted without the picture" as the
  reminder's warning. If the picture cannot be drawn the same text is posted. A ping without stored details (written before 2026-12-10)
  is posted as its plain text, as before.
- **The post is removed when it is over**: after the last of its events ended, and 24 hours after the
  start at the latest, because the start of an event of several days is no news by then. The scheduler
  in the worker does it, a few posts a minute (`EventHandler._remove_old_pings`); the message is kept in
  `scheduled_reminders.post_message_id` and the moment in `delete_post_at`. A post that is already gone,
  or in a channel the bot no longer sees, is forgotten; when Discord does not answer it is tried again
  for a day. Reminders that somebody wrote are never removed.
- **A ping that was posted while the database did not answer** is kept in memory and recorded at the
  start of the next passes, also after its event started, and once more when the worker stops. Until
  then it is neither posted again nor counted as missed.

### Bear Trap

The alliance's Bear Hunt has two traps; an R4/R5 opens each one, it lasts 30 minutes and
can be opened again two days later. kingshot.net does not publish them, so a manager gives
the **next opening of each trap in game time (UTC)**, as the game shows it: `19:30` (the
next 19:30), `11.12 19:30` or `2026-12-11 19:30`; empty means not set. The bot repeats each opening every
48 hours (`BEAR_TRAP_EVERY`) and treats it as a 30-minute event (`BEAR_TRAP_LENGTH`) in the
Alliance category. Times are kept in UTC, so daylight saving never moves them.

- The traps are slots `bear-trap-1` and `bear-trap-2`, chosen like any event and sharing
  the lead time, channel and mention. A trap with a time is offered first; one without a time
  is not offered. Their pings need no calendar, so they go out even when kingshot.net is
  down or no other event is chosen.
- Stored in `calendar_ping_settings.bear_traps_json` (`[{"trap": 1, "start": ISO}]`). A
  save without traps (Turn off, the site's older form) keeps them.
- Artwork: `images/events/bear-trap.png` (a paw drawn with Pillow for this bot, 140 px);
  the renderer still draws a paw itself if the file is missing.
- Limitation: if the alliance opens a trap at another time, or skips a day, the manager has
  to give the new time; the bot cannot see when a trap is opened.

Where:

- **Discord**: the **Event pings** button on the `/reminders` panel (in a server; managers look
  for the pings with the reminders, and `/help` lists them there). A manager gets a private panel
  made of components (`handlers/calendar_pings.py`), with a heading above each control: whether the
  pings are on and which comes next, the Bear Traps' times, the events (up to 25, Bear Traps and war
  events first, each with its next start on the server's clock), the channel, the minutes, whom to
  mention, and **Save**, **Preview** and **Turn off**. A "Not saved yet" line stands above the buttons
  only while the controls differ from what is saved.
  - **Whom to mention** is a role menu that holds @everyone too; left empty it means nobody. Pings
    saved without a role, before the menu said so, mention @everyone, and the menu shows it picked.
  - The Bear Trap form takes both traps' next opening in game time; its hint says how the server's
    clock stands to UTC (`Europe/Kyiv = UTC+2`). It only fills the panel (a trap that gets a time is
    picked, one that loses it is dropped): nothing is saved until **Save**. A time it cannot read is
    explained with a button that opens the form again as it was filled in.
  - **Preview** posts privately what the next ping of the chosen events will look like, drawn as it
    will be at the lead time and in the language of the server's posts.
  - Anyone else sees what is set and the next ping, read-only. `/settings` → **Channels** says in one line where
    the pings go and has a button to this panel: its menus would take that message over Discord's
    limit of 40 components.
- **Site**: the Reminders page of a server (managers), section **Event pings**
  (`web/src/pages/EventPings.tsx`, `GET`/`PUT /api/servers/{id}/calendar-pings`), the only
  place on the site since 2026-12-13: `…/reminders#event-pings` scrolls to it, and the
  Calendar page keeps only a manager-only link there (decided with the owner: the form used
  to be on both pages). Saving is a `calendar_pings.save` job: the bot runs the same checks
  as the Discord panel. **Save** is enabled only for a change (it reads "Turn the pings on"
  while they are off), **Turn off** asks first and keeps the picks in the form, and leaving
  the page with unsaved picks asks too. The Bear Trap block has a time field and a checkbox
  per trap; typing a time ticks the trap, and the time is checked while it is typed and
  shown on the server's clock. `GET` returns `bearTraps` (`trap`, `nextStart`, `value`),
  `PUT` takes `bearTraps` (`[{trap, start}]`, the same formats; null keeps them); a time the
  API cannot read is refused with `422 invalid_bear_trap`, whose `trap` names the field and
  `reason` says why (`format`: it cannot be read; `too_far`: more than 60 days away).

How (`services/calendar_ping_service.py`):

- The setting is one row per server in `calendar_ping_settings` (channel, lead, the role's id,
  whom the pings mention: a role, `everyone` or `nobody`; the chosen event slots, who set it). An event slot is the event's key, with the
  phase for events with several phases (`<key>:<phase>`), so the choice survives from week
  to week.
- **The pings are ordinary reminders.** `CalendarPingService.sync` is registered as a
  *feeder* of `EventSchedulerService` (`add_feeder`) in the worker (`worker.py`), which runs
  the reminder scheduler; the bot only saves a server's choice. The scheduler calls it at the start of
  each `claim_due_events`, before it picks what is due, and waits for it 3 seconds
  (`FEED_WAIT_SECONDS`): when kingshot.net hangs, the due reminders go out and the feeder goes
  on in the background. It writes a one-time row in
  `scheduled_reminders` for each start within the next 24 hours; the existing loop posts it,
  with the same delivery, retry, `@everyone` and channel rules as any reminder. There is no
  second loop. A server is re-synced when its setting, kingdom or timezone changed, and
  otherwise every 5 minutes; one whose pings are off, or that the bot was removed from, is
  not. The feeder has 30 seconds and its failure never stops the scheduler.
- **kingshot.net down.** A failed load is remembered for a minute (`retry_seconds`), so the
  servers of a kingdom do not each wait out the timeout. Bear Trap pings are written all the
  same. When only next week cannot be loaded, the calendar keeps next week as it was read up
  to 6 hours ago; without that, waiting pings for starts the calendar does not show stay as
  they are (`_write(complete=False)`), since it may only be their week that is missing.
- **One writer at a time.** `_write` locks the server's `calendar_ping_settings` row and stops
  when the choice was changed since it was read, so the bot (a manager presses **Save** or
  **Turn off**) and the worker's pass cannot write one ping twice or bring a removed one back.
- **Never twice, also across restarts.** Each row records the occurrences it covers in
  `scheduled_reminders.calendar_events` (`"<slot>@<start, UTC>"`). A row that was sent,
  cancelled, or is due now is never rewritten or written again, so a restart, a re-sync or a
  changed calendar cannot post an occurrence again. Rows still waiting follow the calendar
  (a moved start moves the ping, an event no longer chosen loses its ping).
- **Never late.** `scheduled_reminders.expires_at` is the event's start: a ping the bot could
  not post before that (the bot was down) is marked missed instead of posted; up to that
  moment it is posted however late it is. Starts that are already past are never written.
- **Who may ping whom.** Saving checks, as for `/reminders`, that the manager may post in
  the channel and that the bot can; the role or `@everyone` is
  kept only when the manager may mention it there, otherwise the pings go without a mention
  and the panel says so. The role is stored by name and refreshed on every sync, so a
  renamed role keeps working.
- A manager can cancel one ping in `/reminders` or on the site; it stays cancelled, and the next
  ones go out as usual. A single ping cannot be edited (the panel has no button for it, the site
  answers `409 calendar_ping`): change the setting instead. A repeat interval that an older bot let someone set on a ping is ignored.
- **Turn off** keeps the channel, lead and role for next time and deletes the pings still
  waiting. The rows of sent and cancelled pings are deleted after 30 days.
- Each reminder also stores what its post shows in `scheduled_reminders.calendar_details`
  (`{"tz": …, "events": [{slot, title, category, art, start, end, est, day}]}`), so the
  picture is drawn at send time without asking the calendar.
- Migration `20261209130000` adds the table and the two columns; `20261210130000` adds
  `calendar_ping_settings.bear_traps_json` and `scheduled_reminders.calendar_details`;
  `20261228210000` adds `scheduled_reminders.post_message_id` and `delete_post_at`.

Limits: two roles with the same name are ambiguous; events that kingshot.net does not publish
cannot be picked; the menu holds 25 events (the chosen ones are always among them).

## Chat tool

`get_event_calendar` (`services/chat_tools.py`) lets a direct mention answer questions such as
"when is the next KvK?". It returns the KvK and transfer status, events running now and events
starting within 14 days (packs left out), for the server's kingdom or a kingdom number
given in the question.

## Verification

- The transfer group: `tests/test_transfer_service.py`, `tests/test_calendar_handler.py` and
  `web/tests/calendar.test.tsx`, over answers like the live ones of 2026-12-23. Not seen yet: the
  sentence in a real Discord server, and the API's answer while a transfer runs.
- Not tried in a real Discord server: the daily week post taking the place of the one before it, and
  the persistent buttons under `/calendar`.
- `tests/test_kingshot_calendar_service.py`, `tests/test_calendar_card_renderer.py`,
  `tests/test_calendar_handler.py`, and the calendar cases in
  `tests/test_guild_config_handler.py` and `tests/test_chat_tools.py`.
- `tests/test_reminder_edges.py`: kingshot.net down or hanging, a lost answer from Discord, an
  old `/reminders` panel, a server the bot left. `tests/test_calendar_post_orders.py`: the daily
  post with the bot and the worker posting at once, a database that does not save, a restart.
  `tests/test_cockroachdb.py`: the bot and the worker writing one ping, or saving two posts, at once.
- The cards were drawn from made-up data (long names, several scripts, full and almost empty
  lists) in both themes and checked by eye at full size and 340 px wide, as a phone shows
  them. They have not been checked inside a real Discord client.
- Checked against the live API for kingdom 795 on 2026-11-11: the Today view listed the same
  running events as the site's "Running now" block.
- Event pings: `tests/test_calendar_ping_service.py` (planning, grouping, the feeder, no
  second ping after a restart or a cancel, no late ping, permissions),
  `tests/test_calendar_pings_panel.py` (the Discord panel, the Bear Trap form, Preview),
  `tests/test_calendar_ping_post.py` (the post in both languages, the fallback without Attach Files,
  older pings as text, removing the post) and the `calendar_pings.save` cases in
  `tests/test_game_site_jobs.py` and `tests/test_api_game_data.py`. The ping cards were
  rendered and checked by eye. Pings have not been tried in a real Discord server.
- `tests/test_card_text_sizes.py` (the text of every card, above) and
  `tests/test_api_redemption_outcomes.py` (`invalid_bear_trap` names its trap); the card
  renderer tests and `tests/test_card_theme.py` pass with both themes (`BOT_THEME=classic`
  too). The Event pings button of `/reminders` and the site's single Event pings section were
  not tried in a real server or browser.
