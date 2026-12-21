# Local Project Instructions

## Project knowledge base

Project documentation lives in the repo-local `docs/` folder:

- `docs/kingshot-data-api.md` — bot-facing KingShot Data API usage, examples, and command integration notes.
- `docs/API.md` — full KingShot Data Service endpoint contract.
- `docs/SCHEMAS.md` — field-level response dictionary and normalization notes.
- `docs/INTEGRATION.md` — sibling-service integration guidance and API client examples.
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
