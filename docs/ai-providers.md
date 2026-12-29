# AI providers: Claude first, NVIDIA as the fallback

The bot uses language models for chat translation and for chat replies. Since
2026-11-27 it can use two providers:

| Job | With `ANTHROPIC_API_KEY` | Fallback, and the only provider without a key |
| --- | --- | --- |
| Chat translation, `!t`, `!en`, Translate menu, update-news translation | `ANTHROPIC_MODEL` (`claude-haiku-5-5`) | `NVIDIA_MODEL` |
| Replies to mentions, with tools | `ANTHROPIC_CHAT_MODEL` (`claude-sonnet-5-5`) | `NVIDIA_MODEL` (tools), `NVIDIA_CHAT_MODEL` (plain reply) |
| Yes/no check before a random reply | `ANTHROPIC_MODEL` | `NVIDIA_MODEL` |
| Random reply itself | `ANTHROPIC_CHAT_MODEL` | `NVIDIA_CHAT_MODEL` |
| Knowledge-base embeddings | NVIDIA only (`NVIDIA_EMBEDDING_MODEL`) | NVIDIA |

`NVIDIA_API_KEY` stays required: Anthropic has no embedding model, and NVIDIA is what
answers when Claude cannot.

## Why

Claude Max, Ultra and Team plans include monthly Claude API credits ($100 on Max, $200
on Ultra) since 2026-10-07. They are claimed once, on claude.ai under Settings >
Billing > API credits, by linking a Claude Console organization; an API key of that
organization then spends them. Credits expire at the end of each billing cycle, and
when they are gone (and no purchased credits or auto-reload exist) the API answers
`Your credit balance is too low to access the Anthropic API` until the next cycle.
Source: <https://platform.claude.com/docs/en/about-claude/api-credits-for-subscribers>.

So Claude is used while the credit lasts and the free NVIDIA model covers the rest of
the month.

## The fallback

`services/llm_client.py` holds one `ProviderHealth` for Claude, shared by translation
and chat because every key of an organization draws from the same balance.

| Claude failure | What happens |
| --- | --- |
| No credit, spend limit, organization on hold (HTTP 402, `billing_error`, spend-limit 429s, or the credit-balance message on a 400) | That request is answered by NVIDIA and Claude is paused for 1 hour |
| Key or model rejected (401, 403, 404) | Same: NVIDIA answers, Claude is paused for 1 hour |
| Rate limit (429) | NVIDIA answers; Claude is paused for the `retry-after` time (30 s if absent, at most 5 minutes) |
| Timeout, connection error, 5xx, overloaded, empty or (translation) unreadable answer | NVIDIA answers that request; after 3 failures in a row Claude is paused for 2 minutes |
| Other rejected request (400, 422) | NVIDIA answers that request; after 3 in a row Claude is paused for 10 minutes |
| Claude declines a message (`stop_reason: "refusal"`) | NVIDIA answers that one message; Claude's health is not affected |

While Claude is paused it is not called at all, so a spent credit costs no latency.
When a pause ends, the next real request goes to Claude: a success clears the state, a
failure pauses it again. With no credit this is one quickly rejected request per hour.
A successful request resets the failure count, unless it began before the last failure: a
slow answer must not end a pause that started meanwhile. An unreadable translation goes to
NVIDIA without counting as a failure, and so does a mention that found every Claude slot
taken for 30 seconds.

The Anthropic client makes no retries of its own (`max_retries=0`): the SDK sleeps for as
long as a rate limit asks, up to a minute, while NVIDIA can answer at once. A translation
has `LLM_TIMEOUT_SECONDS` in all on Claude. A Claude chat reply, lookups included, has 45 seconds; after
that the NVIDIA path (its limits are in [contextual-chat.md](contextual-chat.md)) takes
over.

Server-side refusal fallback (`fallbacks`, a beta of the Messages API) is not used: a
declined message is rare here and already has a fallback, and the beta would add a
second response shape to the tool loop.

`/status` tells the bot owners whether Claude is answering or paused (with the reason and
the remaining time), how many requests the models had since the bot started, and Claude's
estimated cost. The estimate uses list prices from `_CLAUDE_PRICES`; the Console's Cost page
is the source of truth.

## Claude request settings

- **Translation and the yes/no check** (`ClaudeLLM`): `effort: "low"` and thinking
  switched off in the way the model accepts (`disabled` on Haiku, `between_tools` on
  Sonnet 5.5; Opus 5.5 and Fable always think, so the field is left out and the token
  budget gets 2,048 tokens of headroom). Structured outputs are not used here: measured
  on 2026-11-27 with `claude-haiku-5-5`, they raised the median time of a short
  translation from 0.73 s to 1.6 s (one request took 8.9 s). The prompt asks for the JSON
  shape and the parser accepts a fenced or prefixed object.
- **Chat replies** (`ClaudeChatbotService`): adaptive thinking (the default) at
  `effort: "low"`, `max_tokens` 4,096 because thinking counts toward it. A direct reply
  is plain text. Tools are called in a manual loop of at most 3 rounds, up to 4 calls
  per round, executed concurrently; all results of a round go back in one user message
  and the assistant turn is passed back unchanged, thinking blocks included. On the
  last round the tool list stays in the request and `tool_choice` is `none`.
- No `temperature`, `top_p` or `top_k`: current Claude models reject them.
- Random replies answer in JSON (`should_reply`, `reply`, `language`) through structured
  outputs and never get tools.

## Prompts

Prompts are shared by both providers.

- `services/translation_service.py`: one system prompt for every translation request.
  The user turn is only a JSON object, `{"target_languages": [...], "text": "..."}`.
  The answer is `{"language", "translations": [{"language", "text"}], "unknown_languages"}`;
  an empty `text` means "already in that language".
- `services/chat_prompts.py`: the system prompt says who the bot is, how it answers,
  the reply length limit (`MAX_CHAT_RESPONSE_CHARS`) and the output format. There is one
  fixed text per kind of reply (direct with tools, direct without, random). The user
  turn holds the conversation as data: `<recent_chat>`, `<replied_to>`,
  `<latest_message from='name'>` and the current time. Chat text cannot open or close
  those tags.

What changed against the earlier prompts, and why:

- Instructions moved from the user turn to the system turn and are stated once (the
  reply rules used to appear in both). The system prompt no longer depends on the
  request, which is what makes it cacheable.
- The chat model is told who wrote the latest message (it used to be `User:`) and what
  time it is. History timestamps are `MM-DD HH:MM` in UTC instead of full ISO strings.
- The model is told the character limit instead of only being cut off at it.
- For game questions the prompt says to search the knowledge base first, with the
  reason (models do not know Kingshot; see the 2026-11 benchmark).
- A direct reply from Claude is plain text; the NVIDIA path keeps its JSON reply and its
  recovery code.
- `Reasoning: low.` was removed from the yes/no check: it was a setting of the retired
  gpt-oss model.

## Chat translation

`handlers/chat_translation.py` decides when a translation is posted and what happens to it
later, `handlers/translation_text.py` how it looks. Only typed or forwarded text is read.

- **One post for a run.** The translations of what a member writes in a row are posted
  together, 3 seconds after the last message, at most 8 after the first, or when somebody
  else writes. The model is asked as soon as a message arrives. The posts of a channel keep
  the order of its messages, but a finished run waits at most 8 seconds for the posts before it and
  for its own slowest line. After that every line is posted once it is ready, as a reply to its message.
- **A reply only when it is needed.** The post stands right under the messages it translates;
  when something was written in between, it replies to the last of them. A later line of the same
  member that got no translation counts too, unless it has no words (an emoji, a picture, a link).
- **How it looks.** Every line starts with `>`. The flag of the language is in the line when
  the post has more than one language. Links get no second preview.
- **Long messages.** When a translation is longer than 600 characters, the post has about the
  first 200 of each language and a button per language that opens the whole text privately. Bold
  text, code or a spoiler that the cut leaves open is closed. The button carries the message and the
  language, so it works after a restart; the text comes from the translation cache, or from the
  model again. A run that does not fit into one post is split between its messages.
- **Deleted and edited messages.** The last 500 translated messages are remembered. When one is
  deleted, also in bulk, its part of the post goes, or the whole post. When one is edited, only its
  part is translated again, 2 seconds after the last edit; if that fails, the old translation is
  removed, since a wrong time is worse than none. What `!en` and `!t` posted is deleted with
  the original too. The memory is lost on restart, and older posts then stay as they are.
- **What is left out.** Channels a manager left out in `/settings` and their threads, emoji, links
  and commands of other bots, and words every player knows ("ok", "thanks", "gm": `_UNIVERSAL_WORDS`).
  A message with any other word is translated.
- **Many messages at once.** Three requests run at a time and the rest wait. A message that waited
  60 seconds gets the reaction ⏳ instead of a translation, if the model answered any request
  meanwhile. When the model fails or hangs, chat translation is silent.
- **By hand.** **Apps → Translate** (5 uses in 30 seconds) and a reply with `!en` or `!t <language>`
  also read the title, text and fields of embeds and the question and answers of polls, and work in
  channels that are left out. The commands answer the translated message; what they say about a
  mistake is deleted after 15 seconds, and is in both languages where the server's languages
  include Ukrainian.

Questions to the bot are different: see [contextual-chat.md](contextual-chat.md).

## Pictures in chat

When the bot answers a mention or a reply (not a random reply), it looks at pictures
from the conversation: image attachments, GIFs, and PNG, APNG or GIF stickers.

- **Which ones:** at most `CHAT_MAX_IMAGES` (default 4, `0` switches this off) per
  reply, newest first: pictures in the message being answered, then in the message it
  replies to, then in the recent history. The bot's own picture cards are not re-read.
- **How:** `ChatImageLoader` (`services/chat_images.py`) downloads the file, shrinks it
  (1280 px on the long side for the first two groups, 768 px for history) and sends it as
  JPEG; a 1280 x 720 picture is about 1,200 input tokens on Claude. An animated GIF
  becomes one picture with its first, middle and last frame side by side. A GIF from
  Discord's picker is a link with a video, so its preview frame is used.
- **In the prompt:** each message line carries a marker where the picture was posted,
  `[image 2]` for one the model can see (sent under the same number) and
  `[image, not shown]`, `[video, not shown]`, `[file plan.pdf, not shown]` for what it
  cannot. A message with only a picture is now part of the history; it used to be dropped.
- **Both providers** get the pictures (the NVIDIA model is a vision model too).
- **Safety:** only `https` addresses on `discordapp.com` and `discordapp.net` are
  downloaded, and redirects are not followed: the bot runs on a home network and must not
  fetch an address a chat member chose. For link embeds Discord's proxy address is used.
  Files over 12 MB are skipped, and pictures over 16 megapixels, or 50 for an ordinary
  (not progressive) JPEG, which is decoded at a fraction of its size. A phone's photo is
  turned the way it was taken. The last 48 prepared pictures are kept in
  memory, because the same picture stays in the history of the next replies.
- **Privacy:** a picture is sent to the AI provider only as part of answering a mention
  in a server that has AI replies switched on; nothing is stored by the bot.
- **Not covered:** videos, audio, Lottie stickers, custom emoji, and text inside pictures
  for translation (**Apps → Translate** on a screenshot says so, and points to a mention of
  the bot where AI replies are on). A random-reply
  candidate is told that a picture was posted but does not see it.

## Tools that do what a command does

Since 2026-12-06 a mention can ask the bot to do what a slash command does, in any
language, and the bot posts the command's card under its reply. The tools are in
`handlers/chat_actions.py`; the read-only lookups stay in `services/chat_tools.py`.

| Tool | Same as | Who | What is posted |
| --- | --- | --- | --- |
| `show_player_profile` | `/player` | everyone | the player card; the lookup is recorded like `/player` (site listing, photo) |
| `create_reminder` | `/reminders` → Create | server managers | a preview with **Save reminder** and **Discard**; only the member who asked can press them |
| `show_event_calendar` | `/calendar` | everyone | today's calendar cards with the buttons **This week** and **Next week** |

How it works: a tool builds the same embed, picture and buttons as the command
(`PlayerInfoHandler.build_player_card`, `EventHandler.build_draft`,
`CalendarHandler.build_message`) and adds them to the request's `ChatOutbox`. The
chat handler replies with the model's text and the first card in one message; more
cards follow as further replies. The model is told to keep its text to one line next
to a card.

Decisions:

- **A reminder is never saved by the model.** The tool only posts a preview: the text, when it
  comes, whom it mentions (@everyone when the member may), in the language of the request (the
  tool's `language`). The reminder is saved when the member presses **Save reminder**, with
  the same permission checks as the form (manager, may post here, may mention
  @everyone); the preview then turns into one line that says when it comes. Unanswered for 14
  minutes, it says that nothing was saved. A misread time or a request planted in someone else's message cannot
  schedule a post. Times are in the server's timezone (`/settings`): `time` with an
  optional `date` (without one, the next time that clock time comes), or `in_minutes`.
- **Nothing is posted twice.** A card is keyed by what it shows, so the NVIDIA
  fallback repeating a call after Claude failed adds nothing. One reply carries at
  most three cards.
- **Errors post nothing.** An unknown player, a member who is not a manager or a time
  in the past comes back to the model as an error it explains.
- Where the bot may not attach files, a card goes out without its picture. If Discord
  refuses a card all the same, the text is still sent. When the model fails after a card was
  prepared, the card is sent without the sentence about the failure.
- A tool result longer than 9,000 characters loses the last entries of its longest lists
  and is marked `truncated`; it is never cut in the middle.
- `show_player_profile` may take 30 seconds and `show_event_calendar` 25 (other tools
  15): they draw a picture.

To add another command, give its handler a method that returns the message without
an interaction, and write a tool in `handlers/chat_actions.py` that puts it in the
outbox; register it in `register_chat_actions`.

Not covered yet: `/kvk`, `/leaderboard`, `/scout`, `/gift`, editing or cancelling
reminders from chat.

Verification (2026-12-06): `tests/test_chat_actions.py` with fake Discord objects, and
ten Ukrainian and English requests sent to the live `claude-sonnet-5-5` and
`nvidia/nemotron-3.5-super-vl-120b-a12b` from the bot container with stand-in tools
(nothing posted or saved). Both picked the card for "show player", "set a reminder" and
"what's on the calendar", the plain lookup for "how much power" and "when is KvK", and
no tool for thanks; a non-manager's reminder was refused and explained. NVIDIA
sometimes answers "find player N" with the plain lookup instead of the card.

Found on the live run: asked for "20:00" when it was already 20:14 server time, both
models first sent today's date, and NVIDIA then "fixed" the error with an `in_minutes`
it counted from UTC, so the preview said 22:00 while the reply said 20:00. The
past-time error now gives the server's clock and says to leave out the date; after
that both sent `time: 20:00` without a date (tomorrow). The reminder text is now asked
for as read at the moment it is posted ("starts now!"), not "tomorrow at 13:30".

## Reactions

In servers with AI replies on (**Turn on** beside **AI replies** in `/settings`), the bot can put
an emoji under a message. `REACTIONS_ENABLED=false` switches all of it off.

- **Answering a mention or a reply.** The chat model may react instead of, or in
  addition to, writing: thanks or praise gets an emoji and no text. Claude starts its
  answer with a `REACTION: <emoji>` line, the NVIDIA model fills a `"reaction"` field of
  its JSON answer. No extra request.
- **A message that names the bot** without mentioning it ("clown carried us", "клоуна
  не зупинити"): the bot's Discord names plus `BOT_NAMES` (default `clown,клоун`), as
  whole words with up to two letters of case ending.
- **A random share of ordinary messages** (`REACTION_CHANCE`, default 0.15).

For the last two, the small model (`ANTHROPIC_MODEL`, fallback `NVIDIA_MODEL`) gets the
last six chat lines and answers `NO`, `REACT <emoji>` or, when the message was also
picked as a random-reply candidate, `REPLY`. It is the same request that used to be the
yes/no check before a random reply, about 400 input tokens ($0.00004 on Haiku). The
prompt tells it to stay out of announcements, arguments, bad news and sensitive moments.

Limits: one such reaction per channel in `REACTION_COOLDOWN_SECONDS` (default 120); a
candidate that gets no reaction does not use up the pause. Messages without words,
commands for other bots and messages from bots are never candidates. Reactions to a
mention are not limited beyond the per-user pause between questions.

Only an emoji from the list in `services/chat_reactions.py` (20 standard ones) is ever
sent to Discord; anything else a model proposes is dropped. Without the Add Reactions
permission a reaction to a mention is written as a reply, and any other is only logged.

Not covered: custom server emoji, and reacting to a picture (the small model is told
that a picture was posted but does not see it).

## Caching

**Translation cache** (in memory, `TranslationService`): one entry per target language
and text (after mentions, emoji and links are replaced by placeholders), 2,048 entries,
24 hours. Before 2026-11-27 an entry was keyed by the whole set of target languages and
by the command, so servers with different language sets, `!t`, `!en` and the Translate
menu never shared a translation. Now they do, and a request asks the model only for the
languages that are not cached yet. "Already in this language" is cached too. A target
the model skipped, an unknown language and a failed request are not cached. The cache
is lost on restart.

**Prompt cache** (Claude): the system prompt is sent as a block with `cache_control`,
which caches tools and system prompt together for 5 minutes. A direct reply with tools
also sets top-level `cache_control`, so the second and third request of one reply read
the conversation written by the first. Cached input costs a tenth (on Sonnet 5.5 a
twentieth) of normal input; the `Claude chat summary` log lines show `cache_read_tokens`.

Limits of this: the translation system prompt (about 430 tokens) is below the 512-token
cache minimum, so translation requests are not cached; at Haiku prices that is about
$0.05 per thousand translations. A chat entry lives 5 minutes after its last use, and a
chat reply without a lookup pays the 25% write surcharge on its conversation without a
later reader. Check `cache_read_tokens` in the log after a few days; if it stays near zero,
remove the top-level `cache_control` in `_converse`.

## Checking a key, a model or a prompt

```bash
uv run --frozen python scripts/check_ai_providers.py                    # all configured providers
uv run --frozen python scripts/check_ai_providers.py --provider claude
uv run --frozen python scripts/check_ai_providers.py --env-file .env.prod
```

The script sends the bot's real prompts (four translations, two mentions with a
stand-in knowledge tool, a question about a drawn screenshot, a question about a drawn
GIF in the history, four reaction cases, one random-reply candidate) to each provider directly, without
the fallback, and prints answers, timings and token usage. It exits with 1 if anything
failed. A Claude run costs well under one cent.

## New dependency

`anthropic==2.14.0` (the official SDK; it brings `httpx2`). The NVIDIA path keeps the
OpenAI SDK.

## Known limitations

- Usage counters and the provider's health live in memory: a restart resets them, and a
  restarted bot tries Claude again immediately.
- The cost in `/status` is an estimate and knows only four Claude models.
- A random-reply candidate that Claude's check rejects is not sent to NVIDIA; one that
  fails on Claude is.
- Thinking cannot be switched off on Opus 5.5 or Fable; with one of them as
  `ANTHROPIC_MODEL` each translation takes seconds instead of a fraction of a second.

## Verification (2026-11-27)

- `uv run --frozen ruff check .` and `uv run --frozen pytest -q` pass.
- `scripts/check_ai_providers.py --provider nvidia` against the live
  `nvidia/nemotron-3.5-super-vl-120b-a12b` with the new prompts: all translations
  correct with mentions and links intact, the Truegold question answered from the tool
  result, the random candidate declined.
- Pictures, both live providers: each read the time and the name written on the test
  screenshot. Claude described the test GIF correctly as a ball moving left to right;
  the NVIDIA model saw the three frames but did not read them as movement.
- Reactions, both live providers: thanks to the bot got an emoji and no text, a funny
  message got 💀, a message naming the bot got an emoji, an argument got nothing.
- `scripts/check_ai_providers.py --provider claude` against the live API
  (`claude-haiku-5-5` and `claude-sonnet-5-5`): all translations correct, including the
  injection-style text, which was translated and not obeyed; the Truegold question
  answered from the tool result in 1.7 s; the random candidate declined; cache reads on
  the chat model. A translation takes 0.8 to 1.1 s, about the same as the NVIDIA model.
