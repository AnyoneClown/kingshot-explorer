# DS Translator Bot — Agent Guide

Python Discord bot for translation, scheduling, player lookup, KvK tracking and gift-code automation, with a web site (`web/`) and its HTTP API (`api/`) over the same database. Python requirements and dependencies are in [pyproject.toml](pyproject.toml).

## Project instructions

Read [local project instructions](.codex/AGENTS.md) for documentation rules and the API reference index. For setup and operation, see [README.md](README.md).

## Pictures need the owner's approval

Never change a picture the bot posts (`services/*_card_renderer.py`, `services/card_drawing.py`, `services/card_heroes.py`, `services/card_theme.py`, `assets/fonts/`, or whether and with what a handler posts it) without showing the owner the rendered before and after and getting a clear yes. This holds for side effects of refactoring and optimization too; approval of a general redesign is not approval of the pictures.

## Commands

| Task | Command |
|---|---|
| Apply database migrations | `uv run alembic upgrade head` |
| Run the bot | `uv run python main.py` |
| Run the worker (gift codes, reminders, daily calendar, update news; needs `REDIS_URL` of this project's own Redis) | `uv run python worker.py` |
| Run the web API ([docs/web.md](docs/web.md)) | `uv run uvicorn api.app:create_app --factory --port 8100` |
| Lint (CI runs it) | `uv run ruff check .` |
| Run the tests (in parallel, as CI does; drop `-n auto` for one file) | `uv run pytest -q -n auto` |
| Build and test the site (`web/`) | `npm run build --prefix web && npm test --prefix web` |

Import a service or handler from its own module (`from services.kvk_service import KVKService`), never from the package: `services/__init__.py` and `handlers/__init__.py` import nothing, so the web API does not load the chat models' SDKs (`tests/test_import_weight.py`).
