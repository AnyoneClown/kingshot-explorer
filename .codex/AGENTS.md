# Local Project Instructions

## Project knowledge base

Project documentation lives in the repo-local `docs/` folder:

- `docs/game-data-api.md` — the game data API in use (Jeabslist): what the bot and the site read from it, the rules of the client, the request budget, and the map from the old API's addresses to the new ones.
- `docs/jeabslist/` — the API's own contract as downloaded on 2026-12-23: `api-v1.md` (players, alliances, kingdoms, rankings, KvK, events, transfers, tracker), `island-api.md`, `battle-sim-api.md`. Do not edit; replace with a newer download.
- `docs/gift-codes.md` — redeeming gift codes: the kingdom of an account, the answers, the proxies.
- `docs/kingshot-data-api.md`, `docs/API.md`, `docs/SCHEMAS.md`, `docs/INTEGRATION.md` — the old game-data API (`ks.jeab.dev`), replaced on 2026-12-23. Only the alliance notices still come from it.
- `docs/event-calendar.md` — kingshot.net events API, `/calendar` and the daily calendar post.
- `docs/ai-providers.md` — Claude and NVIDIA: which model does what, the fallback, prompts, caching and the provider check script.
- `docs/contextual-chat.md` — retries and diagnostics of the NVIDIA chat path.
- `docs/web.md` — the web site (`web/`) and its HTTP API (`api/`): the roles (owner, manager, member) and what each sees, sign-in, the jobs the bot runs for the site, settings, local run and deploy.
- `docs/web-api.md` — the API reference of the site: addresses, shapes, jobs and error codes.
- `docs/web-history.md` — past decisions about the site and what was verified when; new entries of either go there.
- `docs/database.md` — the copies of the database and how to get data back.

When changing behavior, API integration, data shapes, or operational assumptions, update the relevant file in `docs/` with:

- Behavioral and architectural changes
- Decisions and their rationale
- New dependencies
- Important debugging discoveries
- Known limitations
- Verification performed

Never copy secrets, credentials, customer data, or large source-code excerpts into documentation.
