"""What the bot and the site write to their logs."""

import logging

import pytest

from config.logging_config import describe_error, setup_logging
from tests.test_api import ANNA, FROM_SITE, client, database


def test_an_exception_without_text_is_still_named():
    assert describe_error(TimeoutError()) == "TimeoutError"
    assert describe_error(ValueError("bad kingdom")) == "ValueError: bad kingdom"


def test_the_site_log_file_gets_uvicorn_errors_too(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root = logging.getLogger()
    uvicorn_error = logging.getLogger("uvicorn.error")
    saved = (list(root.handlers), root.level, list(uvicorn_error.handlers), uvicorn_error.propagate)
    uvicorn_error.handlers[:] = [logging.StreamHandler()]
    uvicorn_error.propagate = False
    uvicorn_access = logging.getLogger("uvicorn.access")
    access_saved = (list(uvicorn_access.handlers), uvicorn_access.propagate)
    uvicorn_access.handlers[:] = []  # as uvicorn leaves it with --no-access-log
    uvicorn_access.propagate = False
    try:
        setup_logging("INFO", instance="web")
        uvicorn_error.error("Exception in ASGI application")
        for handler in root.handlers:
            handler.flush()
        text = (tmp_path / "logs" / "web.log").read_text()
        assert "| web | uvicorn.error:" in text
        assert "Exception in ASGI application" in text
        # uvicorn writes its access log only while that logger has a handler up its chain.
        assert not logging.getLogger("uvicorn.access").hasHandlers()
    finally:
        for handler in root.handlers:
            handler.close()
        root.handlers[:], level, uvicorn_error.handlers[:], uvicorn_error.propagate = saved
        root.setLevel(level)
        uvicorn_access.handlers[:], uvicorn_access.propagate = access_saved


@pytest.mark.asyncio
async def test_the_site_logs_changes_but_not_ordinary_reads(caplog):
    db = database()
    caplog.set_level(logging.INFO, logger="api.app")
    async with client(db, ANNA) as browser:
        await browser.get("/api/me")
        await browser.post("/auth/logout", headers=FROM_SITE)

    lines = [record.getMessage() for record in caplog.records if record.name == "api.app"]
    assert not any("/api/me" in line for line in lines)
    assert any(line.startswith("Site POST /auth/logout -> ") and f"(user {ANNA})" in line for line in lines)
