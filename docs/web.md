# Web site and its API

A web console over the bot's data, to be served at `https://kingshot.anyoneclown.com`. It is the
first step of splitting the repository into one backend with several clients:

- `api/` — the backend's HTTP side: a FastAPI application over the same `db/` models (and,
  as they move out of `handlers/`, the same `services/`) the bot uses.
- `web/` — the site (React, Vite), a client of that API.
- The Discord bot stays a client of the same code in-process: it imports `services/` and
  `db/` directly and does not go through HTTP.

The API and the bot are separate processes built from one Docker image. The site is built
into the image and served by the API, so one container holds the whole web side.

## What it shows

| Section | Source tables | Notes |
|---|---|---|
| Overview | all | Totals, redemptions per day for 30 days, commands used, newest codes, failing reminders |
| Users | `users` + counts | Everyone who used the bot; detail: added players, last translations, servers seen |
| Servers | `guild_configurations`, `command_usage_daily` | Settings of each server and its command usage |
| Players | `registered_players` | Search, kingdom and state filters, paging; detail: redemption history |
| Codes | `gift_codes`, `gift_code_redemptions`, `gift_code_announcements` | Result per code, failures by error code |
| Redemptions | `gift_code_redemptions` | The full log with filters by code, player, result and error code |
| Reminders | `scheduled_reminders` | Schedule, state and last error |
| Translations | `translation_logs` | The newest 500 entries with the original and translated text |

`Cmd/Ctrl+K` (or `/`) opens one search over players, users, codes and servers.

The UI is in Ukrainian. The database stores no server names, so a server is shown as the
kingdom chosen in `/settings` plus its Discord id; two servers of one kingdom differ only by id.

## Layout

| File | Role |
|---|---|
| `api/app.py` | The application: sign-in gate, routes under `/api`, the built site, security headers |
| `api/auth.py` | Verifies the Cloudflare Access token |
| `api/queries.py` | Every database read (SELECT only), as SQLAlchemy expressions |
| `api/schemas.py` | Response shapes (Pydantic); camelCase on the wire |
| `web/src/types.ts` | The same shapes for the page; change both files together |
| `web/src/` | Pages, components, styles |

Decisions worth knowing:

- **Queries are portable.** They run on CockroachDB in production and on SQLite in tests
  (`tests/test_api.py`), so moments like "seven days ago" are computed in Python and the
  day of a timestamp goes through the small `utc_day` construct in `api/queries.py`.
- **Ids are strings in JSON.** Discord ids and CockroachDB row ids are 64-bit and do not fit
  a JavaScript number.
- **One session per read**, opened inside the route (`_read`), not as a FastAPI dependency:
  a 404 raised while a dependency session is open would be logged as a database error.
- **No cache yet.** Each request reads the database; a page costs 3–6 queries of 30–100 ms.

## Security

- Sign-in is Cloudflare Access in front of the site. The API does not trust that alone: on
  every request (pages and files included) it verifies the `Cf-Access-Jwt-Assertion` token
  itself: RS256 signature against the team's keys, issuer, audience, expiry. Only
  `/healthz` is open, and it says nothing but `ok`.
- With `WEB_ACCESS_TEAM_DOMAIN` or `WEB_ACCESS_AUD` unset the API answers 403 to everything,
  so a container started before Access is configured exposes nothing.
- `WEB_ALLOWED_EMAILS` is an optional second list checked after the token.
- The API only reads: every statement is a SELECT and any method but GET answers 405.
  The process signs in to the database with the bot's own login, which can write; a
  `SELECT`-only SQL user for the site is still open.
- Responses carry a strict Content-Security-Policy, `X-Frame-Options: DENY` and
  `no-store` (hashed files under `/assets/` are cached privately). Fonts are bundled, with
  no third-party requests; Vite must not inline them as `data:` URLs
  (`assetsInlineLimit: 0`), or the policy blocks them.
- In `compose.yaml` the port is published on `127.0.0.1` only: the tunnel connects on the
  machine itself, nothing on the network can.
- The translation log contains message text written by members, and the lists contain
  Discord names and ids. Access to the site is access to all of that; none of it may move
  to a page that is open without sign-in.

### Settings

| Variable | Meaning |
|---|---|
| `COCKROACHDB_URL` | The bot's database (same variable as the bot) |
| `WEB_ACCESS_TEAM_DOMAIN` | `https://<team>.cloudflareaccess.com` |
| `WEB_ACCESS_AUD` | The Access application's audience tag |
| `WEB_ALLOWED_EMAILS` | Optional, comma-separated |
| `WEB_DEV_AUTH_EMAIL` | Development only, see below |

The first three identifiers are not secrets.

## Run locally

Two processes: the API on port 8100 and, while working on the page, Vite on 5173, which
proxies `/api` to it.

```bash
WEB_DEV_AUTH_EMAIL=dev@localhost uv run uvicorn api.app:create_app --factory --port 8100
```

```bash
npm install --prefix web && npm run dev --prefix web
```

The API reads `COCKROACHDB_URL` from `.env`. `WEB_DEV_AUTH_EMAIL` signs that address in
without Access, and only when all of these hold: the Access settings are unset, the request
comes from this machine's own address, it is addressed to `localhost`, and it carries no
Cloudflare headers. Never set it on the server.

After `npm run build --prefix web` the API serves the built site itself at
`http://localhost:8100`, as it does in the container.

| Task | Command |
|---|---|
| API tests | `uv run pytest tests/test_api.py tests/test_api_auth.py` |
| Type-check and build the site | `npm run build --prefix web` |
| Build the image (bot + site) | `docker compose build web` |

## Deploy

The `web` service in `compose.yaml` runs the API from the bot's image. What is still to be
set up on the server, once:

1. A Cloudflare tunnel from the Raspberry Pi that sends `kingshot.anyoneclown.com` to
   `http://127.0.0.1:8100`.
2. A Cloudflare Access application for `kingshot.anyoneclown.com` with a policy that allows the
   owner's email; its team domain and audience tag go into `.env.local` as
   `WEB_ACCESS_TEAM_DOMAIN` and `WEB_ACCESS_AUD`.

A schema change in `db/models.py` that renames or drops a column the site reads fails
`tests/test_api.py`; fix `api/queries.py`, `api/schemas.py` and `web/src/types.ts` together.

## Known limitations

- Read-only: no actions on players, codes, reminders or settings.
- Everything is behind sign-in; there is no public part.
- No server, channel or role names (not stored); ids only.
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
belong to that version and are to be deleted once the site runs from the Pi.

## Verification performed (2026-12-05)

- Every route compared answer by answer with the Worker version on the production
  database (36 addresses: lists, details, filters, paging, search, 404s): identical apart
  from a 20-digit id, which is now a 404 instead of a failed query.
- `tests/test_api.py` (queries, filters, paging, headers, the built site, path traversal)
  and `tests/test_api_auth.py` (valid token; wrong audience, team, key, algorithm; expired;
  no email; unlisted email; key rotation; unconfigured; the development sign-in rules).
- The built site served by the API in the browser under its Content-Security-Policy:
  overview, lists, detail drawers, filters, no console errors.
- The container from `docker compose build web`: `/healthz` answers, every other address
  answers 403 from outside, data and site are served inside, the process runs unprivileged.
- Not verified: the tunnel and the real Access sign-in (neither exists yet).
