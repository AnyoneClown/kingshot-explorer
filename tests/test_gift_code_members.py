"""Member-facing gift-code features and the automatic run's reliability rules."""

import time
from datetime import datetime, timedelta, UTC
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from db.models import GiftCode, GiftCodeRedemption, RegisteredPlayer
from handlers.gift_panel import GiftPanelView, build_panel_embed
from services.gift_redemption_service import FailingPlayer, find_broken_players, is_retryable_result
from services.player_registry_service import order_redeem_targets
from tests.test_gift_code_rosters import (
    BOT_ID,
    GUILD,
    MANAGER,
    MEMBER,
    OPERATOR,
    OTHER_GUILD,
    OTHER_MEMBER,
    Channel,
    add_code,
    db,  # noqa: F401  (pytest fixture)
    interaction,
    make_handler,
    pending_codes,
    register,
)
from tests.test_gift_code_ui import accounts_text

OUTAGE = {"success": False, "error_code": "API_ERROR", "message": "Service unavailable"}
MISMATCH = {"success": False, "error_code": "KINGDOM_MISMATCH", "message": "The kingdom does not match this player."}
# ``register`` stores accounts with kingdom 830. The kingdom a server follows in its settings
# decides nothing here: a server hears about the accounts added in it.
KINGDOM, OTHER_KINGDOM = 830, 795
THIRD_GUILD = 3003


@pytest.fixture(autouse=True)
def no_retry_jitter(monkeypatch):
    """Retries add random jitter; without it the outage tests finish instantly."""
    monkeypatch.setattr("services.gift_redemption_service.random.uniform", lambda low, high: 0.0)


def no_retry_delays(handler):
    handler._redemption.REDEEM_RETRY_DELAY_SECONDS = 0
    handler._redemption.REDEEM_RETRY_MAX_DELAY_SECONDS = 0
    return handler


def server(guild_id, channel_id, kingdom):
    """A server's settings row: its gift-code channel and the kingdom it follows (None: none chosen)."""
    return SimpleNamespace(guild_id=guild_id, gift_code_channel_id=channel_id, kingdom_id=kingdom)


def add_account(db, player_id, owner):  # noqa: F811
    """Put an account on the list that belongs to no server (of the other kingdom)."""
    with Session(db.engine) as session, session.begin():
        session.add(RegisteredPlayer(
            player_id=player_id, player_name=f"Gov {player_id}", kingdom=str(OTHER_KINGDOM),
            enabled=True, added_by_user_id=owner,
        ))


# ----------------------------------------------------------------- run order


def test_self_registered_accounts_are_redeemed_before_bulk_imports():
    owners = {
        "300": MEMBER,                                   # one account of their own: self-registered
        "200": MANAGER, "400": MANAGER, "500": MANAGER,  # a manager's import
        "100": OTHER_MEMBER, "600": OTHER_MEMBER,        # two of their own: still within the limit
    }
    players = [SimpleNamespace(player_id=pid, added_by_user_id=owner) for pid, owner in sorted(owners.items())]
    ordered = order_redeem_targets(players, self_registered_max=2)
    # Own accounts (100, 300, 600), then the import (200, 400, 500).
    assert [player.player_id for player in ordered] == ["100", "300", "600", "200", "400", "500"]


@pytest.mark.asyncio
async def test_auto_targets_keep_plain_id_order_without_a_self_registration_limit(db):  # noqa: F811
    handler = make_handler(db)
    await register(handler, GUILD, MEMBER, "902")
    await register(handler, GUILD, MANAGER, "901", "903", "904")
    registry = handler._player_registry_service
    assert [p.player_id for p in await registry.get_auto_redeem_targets()] == ["901", "902", "903", "904"]
    ordered = await registry.get_auto_redeem_targets(self_registered_max=2)
    assert [p.player_id for p in ordered] == ["902", "901", "903", "904"]


# ----------------------------------------------------------- broken accounts


def test_broken_players_need_repeated_failures_including_the_current_code():
    players = [SimpleNamespace(player_id=pid, player_name=f"Gov {pid}") for pid in ("1", "2", "3", "4")]
    rows = [
        # 1: failed as invalid on three codes -> flagged.
        *(SimpleNamespace(gift_code=code, player_id="1", success=False, error_code="KINGDOM_MISMATCH")
          for code in ("C", "B", "A")),
        # 2: same failures, but one older code reached the player -> healthy.
        *(SimpleNamespace(gift_code=code, player_id="2", success=False, error_code="KINGDOM_MISMATCH")
          for code in ("C", "B", "A")),
        SimpleNamespace(gift_code="A", player_id="2", success=True, error_code=None),
        # 3: failed before, but not on the current code.
        *(SimpleNamespace(gift_code=code, player_id="3", success=False, error_code="INVALID_PLAYER_ID")
          for code in ("B", "A", "Z")),
        # 4: a spending requirement is not a broken account.
        *(SimpleNamespace(gift_code=code, player_id="4", success=False, error_code="SPEND_REQUIREMENT_NOT_MET")
          for code in ("C", "B", "A")),
    ]
    failing = find_broken_players(["C", "B", "A", "Z"], players, rows, current_code="C", min_failures=3)
    assert [(player.player_id, player.failed_codes, player.error_code) for player in failing] == [
        ("1", 3, "KINGDOM_MISMATCH")
    ]
    assert find_broken_players(["C", "B", "A"], players, rows, current_code="C", min_failures=4) == []
    assert find_broken_players([], players, rows) == []


@pytest.mark.asyncio
async def test_accounts_failing_on_three_codes_are_paused_and_reported(db):  # noqa: F811
    channel = Channel(channel_id=777, guild_id=GUILD)
    whole_list = Channel(channel_id=888, guild_id=OTHER_GUILD)
    elsewhere = Channel(channel_id=999, guild_id=THIRD_GUILD)
    operator_dm = SimpleNamespace(send=AsyncMock())
    handler = no_retry_delays(make_handler(
        db,
        responses={951: MISMATCH, 953: MISMATCH},
        guild_settings=[
            server(GUILD, 777, KINGDOM),
            server(OTHER_GUILD, 888, None),  # no kingdom chosen, and no account of its own
            server(THIRD_GUILD, 999, 111),
        ],
        channels={777: channel, 888: whole_list, 999: elsewhere},
    ))
    handler._bot.get_user = lambda user_id: operator_dm if user_id == OPERATOR else None
    await register(handler, GUILD, MEMBER, "951", "952")
    add_account(db, "953", OTHER_MEMBER)

    for index, code in enumerate(("ONE", "TWO", "THREE"), start=1):
        add_code(db, index, code)
        code_row = next(row for row in await handler._gift_code_service.list_pending_gift_codes() if row.code == code)
        assert await handler._run_auto_redemption(code_row) is True
        with Session(db.engine) as session:
            flags = dict(session.execute(select(RegisteredPlayer.player_id, RegisteredPlayer.enabled)).all())
        # Two failures are not enough; the third code pauses both broken accounts, whichever server.
        assert flags == {"951": index < 3, "953": index < 3, "952": True}

    report = channel.sent[-1]["embed"]
    assert report.title == "1 account stopped getting gift codes"
    assert "(`951`): other kingdom" in report.description
    assert "953" not in report.description  # an account that is not this server's
    # 953 belongs to no server: no server is told, the operators are.
    assert not any("stopped" in (message["embed"].title or "") for message in whole_list.sent + elsewhere.sent)
    operator_report = operator_dm.send.await_args.kwargs["embed"]
    assert operator_report.title == "2 accounts stopped getting gift codes"
    assert "`951`" in operator_report.description and "`953`" in operator_report.description
    assert "accounts of every server" in operator_report.description
    # Paused accounts are no longer redeemed for.
    targets = await handler._player_registry_service.get_auto_redeem_targets()
    assert [player.player_id for player in targets] == ["952"]


@pytest.mark.asyncio
async def test_paused_account_notices_go_to_the_server_each_account_belongs_to(db):  # noqa: F811
    channels = {
        777: Channel(777, GUILD), 888: Channel(888, OTHER_GUILD), 999: Channel(999, THIRD_GUILD),
    }
    operator_dm = SimpleNamespace(send=AsyncMock())
    handler = make_handler(
        db,
        guild_settings=[
            server(GUILD, 777, KINGDOM),
            server(OTHER_GUILD, 888, str(OTHER_KINGDOM)),
            server(THIRD_GUILD, 999, None),
            server(4004, 1111, KINGDOM),  # its channel is gone: skipped, the others still hear
        ],
        channels=channels,
    )
    handler._bot.get_user = lambda user_id: operator_dm if user_id == OPERATOR else None
    failing = [FailingPlayer(pid, f"Gov {pid}", 3, "KINGDOM_MISMATCH") for pid in ("1", "2", "3", "4")]

    # The server of each account; "3" belongs to none.
    await handler._notify_disabled_accounts(failing, {"1": GUILD, "2": OTHER_GUILD, "3": None, "4": 4004})

    def reported(channel_id):
        (message,) = channels[channel_id].sent
        return [pid for pid in ("1", "2", "3", "4") if f"`{pid}`" in message["embed"].description]

    assert reported(777) == ["1"]
    assert reported(888) == ["2"]
    # A server is told about its own accounts only: the third has none among these, and an
    # account without a server reaches no server at all.
    assert channels[999].sent == []
    operator_report = operator_dm.send.await_args.kwargs["embed"]
    assert operator_report.title == "4 accounts stopped getting gift codes"


# --------------------------------------------------- outages and retry rules


def test_only_http_style_statuses_are_temporary():
    def result(code, message="Rejected"):
        return {"success": False, "error_code": code, "message": message, "status_category": "api_rejected"}

    assert is_retryable_result(result("503")) and is_retryable_result(result("429"))
    assert is_retryable_result(result("PLAYER_LOOKUP_UNAVAILABLE"))
    # The gift-code API's own five-digit business codes say nothing about an outage.
    assert not is_retryable_result(result("40021")) and not is_retryable_result(result("40004"))


@pytest.mark.asyncio
async def test_a_code_is_not_abandoned_while_an_outage_keeps_every_pass_from_starting(db):  # noqa: F811
    responses = {player_id: OUTAGE for player_id in (961, 962, 963)}
    handler = no_retry_delays(make_handler(db, responses=responses))
    await register(handler, GUILD, MANAGER, "961", "962", "963")
    add_code(db, 1, "OUTAGE")

    for _ in range(handler.MAX_AUTO_TRANSIENT_PASSES + 2):
        code_row = (await handler._gift_code_service.list_pending_gift_codes())[0]
        assert await handler._run_auto_redemption(code_row) is False
    # Each pass stopped at the probe: nobody else was requested and the code is still pending.
    assert {player_id for player_id, _ in handler._gift_code_service.calls} == {961}
    assert pending_codes(db) == ["OUTAGE"]

    responses.clear()
    code_row = (await handler._gift_code_service.list_pending_gift_codes())[0]
    assert await handler._run_auto_redemption(code_row) is True
    with Session(db.engine) as session:
        redeemed = session.scalars(
            select(GiftCodeRedemption.player_id).where(GiftCodeRedemption.success.is_(True))
        ).all()
    assert sorted(redeemed) == ["961", "962", "963"]


@pytest.mark.asyncio
async def test_a_pending_code_without_expiry_is_given_up_after_the_time_limit(db):  # noqa: F811
    handler = no_retry_delays(make_handler(db, responses={971: OUTAGE, 972: OUTAGE}))
    await register(handler, GUILD, MANAGER, "971", "972")
    with Session(db.engine) as session, session.begin():
        session.add(GiftCode(
            id=5, code="STALE", created_at_api=datetime.now(UTC) - timedelta(days=5),
            discovered_at=datetime.now(UTC) - timedelta(hours=handler.MAX_AUTO_PENDING_HOURS + 1),
            expires_at=None, auto_redeem_status="pending",
        ))
    code_row = (await handler._gift_code_service.list_pending_gift_codes())[0]
    assert await handler._run_auto_redemption(code_row) is True
    assert pending_codes(db) == []


@pytest.mark.asyncio
async def test_an_outage_that_starts_mid_run_ends_the_pass_early(db):  # noqa: F811
    player_ids = list(range(981, 993))  # 12 players
    responses = {player_id: OUTAGE for player_id in player_ids[1:]}  # only the probe works
    handler = no_retry_delays(make_handler(db, responses=responses))
    await register(handler, GUILD, MANAGER, *(str(player_id) for player_id in player_ids))
    add_code(db, 1, "STORM")
    code_row = (await handler._gift_code_service.list_pending_gift_codes())[0]

    assert await handler._run_auto_redemption(code_row) is False
    requested = {player_id for player_id, _ in handler._gift_code_service.calls}
    # Probe + two batches of three temporary failures, then the pass ends; five players are untouched.
    assert requested == set(player_ids[:7])
    assert pending_codes(db) == ["STORM"]


# --------------------------------------------------------- live announcements


@pytest.mark.asyncio
async def test_long_runs_announce_the_code_while_redeeming_and_then_edit_the_summary(db, gift_cards):  # noqa: F811
    channel = Channel(channel_id=777, guild_id=GUILD)
    posted = SimpleNamespace(id=4242, edit=AsyncMock())

    async def send(**kwargs):
        channel.sent.append(kwargs)
        return posted

    channel.send = send
    handler = make_handler(
        db,
        guild_settings=[server(GUILD, 777, KINGDOM)],
        channels={777: channel},
    )
    handler.LIVE_ANNOUNCE_MIN_REMAINING_SECONDS = 2.0  # at least one player still to go
    handler.LIVE_ANNOUNCE_INTERVAL_SECONDS = 3600.0
    await register(handler, GUILD, MEMBER, "801", "802")
    await register(handler, GUILD, MANAGER, "803", "804")
    # Redeemed in the same run, but not this server's account: not in its counts.
    add_account(db, "805", OTHER_MEMBER)
    add_code(db, 1, "LIVE", expires_in_days=2)
    code_row = (await handler._gift_code_service.list_pending_gift_codes())[0]

    assert await handler._run_auto_redemption(code_row) is True

    # One message: posted after the first success, then edited into the summary.
    assert len(channel.sent) == 1
    live = channel.sent[0]["embed"]
    assert live.title == "New gift code" and live.fields == []
    code_line, progress = live.description.split("\n")
    assert code_line.startswith("`LIVE` · expires <t:")
    assert progress.startswith("**1 of 4** accounts done, the rest by about <t:")
    # The live message has no picture; the summary replaces the text results with the card.
    assert "files" not in channel.sent[0]
    edited = posted.edit.await_args.kwargs
    final = edited["embed"]
    assert final.title == "New gift code" and final.image.url == "attachment://gift-code.png"
    assert "**All 4 accounts** have the reward. Look in your in-game mail." in final.description
    assert [file.filename for file in edited["attachments"]] == ["gift-code.png"]
    assert gift_cards[-1].stats.counts["success"] == 4 and gift_cards[-1].title == "Gift code redeemed"
    assert gift_cards[-1].stats.total == 4
    assert await handler._gift_code_service.get_announcements("LIVE") == {777: 4242}
    assert len(handler._gift_code_service.calls) == 5


def test_the_finish_time_follows_the_runs_own_speed_once_it_is_known(db, monkeypatch):  # noqa: F811
    handler = make_handler(db)
    monkeypatch.setattr("handlers.gift_members.time.time", lambda: 10_000.0)
    done = [{"redemption_attempted": True}] * 100

    # 100 players in 50 s through the proxies: the other 1,000 take 500 s, not 35 minutes.
    assert handler._estimate_finish(1100, done, 9_950.0) == 10_500
    # Too few players to measure by: the usual speed of the clients in the pool.
    usual = handler._redemption.estimate_seconds(1095)
    assert handler._estimate_finish(1100, done[:5], 9_999.0) == int(10_000 + usual)
    assert handler._estimate_finish(100, done, 9_950.0) is None


@pytest.mark.asyncio
async def test_a_restart_edits_the_stored_announcement_instead_of_posting_again(db):  # noqa: F811
    partial = SimpleNamespace(edit=AsyncMock())
    channel = Channel(channel_id=777, guild_id=GUILD)
    channel.get_partial_message = lambda message_id: partial if message_id == 4242 else None
    other_kingdom = Channel(channel_id=888, guild_id=OTHER_GUILD)
    handler = make_handler(
        db,
        guild_settings=[server(GUILD, 777, KINGDOM), server(OTHER_GUILD, 888, OTHER_KINGDOM)],
        channels={777: channel, 888: other_kingdom},
    )
    await register(handler, GUILD, MEMBER, "811")
    # A previous process posted the first summary and stored its message ID.
    await handler._gift_code_service.save_announcement("AGAIN", 777, 4242)

    await handler._announce_auto_redemption(
        "AGAIN", [{"player_id": "811", "status_category": "success", "success": True}], final=True
    )

    assert channel.sent == []
    partial.edit.assert_awaited_once()
    # Called without the run's targets: the account's server is read from the list, so
    # the summary still counts it for its server, and only there.
    edited = partial.edit.await_args.kwargs["embed"]
    assert edited.description == "`AGAIN`\n**1 account** has the reward. Look in your in-game mail."
    # The other server has no accounts: it gets the code, not the results.
    (invitation,) = other_kingdom.sent
    assert "Nobody in this server gets codes" in invitation["embed"].description
    assert handler._auto_announcements == {} and handler._announcements_loaded == set()


@pytest.mark.asyncio
async def test_a_server_channel_that_is_also_a_legacy_channel_gets_only_the_server_summary(db, monkeypatch, gift_cards):  # noqa: F811
    monkeypatch.setattr("discord.TextChannel", Channel)
    channel = Channel(channel_id=777, guild_id=GUILD)
    handler = make_handler(
        db,
        guild_settings=[server(GUILD, 777, KINGDOM)],
        auto_channels={777},
        channels={777: channel},
    )
    await register(handler, GUILD, MEMBER, "821")
    add_account(db, "822", MEMBER)
    add_code(db, 1, "SHARED")
    code_row = (await handler._gift_code_service.list_pending_gift_codes())[0]

    assert await handler._run_auto_redemption(code_row) is True

    assert len(channel.sent) == 1
    assert "**1 account** has the reward." in channel.sent[0]["embed"].description
    # One card, of the server's own account: the summary of all 2 accounts was not drawn for this channel.
    assert [card.stats.total for card in gift_cards] == [1]


# ------------------------------------------------------------- submit a code


@pytest.mark.asyncio
async def test_a_member_submitted_code_is_checked_with_their_account_and_queued(db):  # noqa: F811
    handler = make_handler(db)
    started = []
    handler._ensure_pending_worker = lambda: started.append(True)
    await register(handler, GUILD, MANAGER, "701")
    # Their account belongs to no server; it is theirs all the same.
    add_account(db, "702", MEMBER)

    action = interaction(MEMBER)
    await handler._handle_enter_code(action, "  FOUND2026 ")

    assert action.response.deferred["ephemeral"] is True
    embed = action.followup.sent[0]["embed"]
    assert embed.title == "The code works, thank you"
    # This server has no gift-code channel, so no place for the result is named.
    assert embed.description == "Your account already has the reward from `FOUND2026`. The other accounts are next."
    # The member's own account was the test account, and its result is stored for the run.
    assert handler._gift_code_service.calls == [(702, "FOUND2026")]
    assert pending_codes(db) == ["FOUND2026"] and started == [True]
    with Session(db.engine) as session:
        stored = session.scalars(select(GiftCode).where(GiftCode.code == "FOUND2026")).one()
        assert stored.id < 0  # local ID; the upstream list uses positive ones

    # The automatic run skips the already redeemed account.
    code_row = (await handler._gift_code_service.list_pending_gift_codes())[0]
    assert await handler._run_auto_redemption(code_row) is True
    assert handler._gift_code_service.calls == [(702, "FOUND2026"), (701, "FOUND2026")]

    # When the upstream list publishes the same code later, it is the same row.
    is_new, row = await handler._gift_code_service.add_or_update_gift_code(
        code_id=77, code="FOUND2026", created_at_api=datetime.now(UTC)
    )
    assert is_new is False and row.id == stored.id

    again = interaction(OTHER_MEMBER)
    await handler._handle_enter_code(again, "FOUND2026")
    assert again.followup.sent[0]["embed"].title == "The bot already has this code"


@pytest.mark.asyncio
async def test_rejected_unverifiable_and_rate_limited_submissions_are_not_queued(db):  # noqa: F811
    handler = no_retry_delays(make_handler(db))
    responses = handler._gift_code_service.responses
    handler._ensure_pending_worker = lambda: None
    await register(handler, GUILD, MEMBER, "711")

    bad_format = interaction(MEMBER)
    await handler._handle_enter_code(bad_format, "two words")
    assert bad_format.followup.sent[0]["embed"].title == "That does not look like a gift code"
    assert handler._gift_code_service.calls == []

    responses[711] = {
        "success": False, "error_code": "GIFT_CODE_NOT_FOUND", "message": "Gift code was not found.",
        "global_code_error": True,
    }
    unknown = interaction(MEMBER)
    await handler._handle_enter_code(unknown, "NOPE")
    assert unknown.followup.sent[0]["embed"].title == "The code does not work"
    assert unknown.followup.sent[0]["embed"].description == (
        "The game does not know `NOPE`. Check the spelling and send it again."
    )

    # One submission per minute per member.
    hurried = interaction(MEMBER)
    await handler._handle_enter_code(hurried, "NOPE2")
    assert hurried.followup.sent[0]["embed"].title == "Too many codes in a row"

    responses[711] = OUTAGE
    handler._submit_cooldowns.clear()
    down = interaction(MEMBER)
    await handler._handle_enter_code(down, "LATER")
    assert down.followup.sent[0]["embed"].title == "Could not check the code"

    responses[711] = MISMATCH
    handler._submit_cooldowns.clear()
    broken = interaction(MEMBER)
    await handler._handle_enter_code(broken, "MAYBE")
    assert broken.followup.sent[0]["embed"].title == "Not clear whether the code works"
    assert "on one account and the game refused it." in broken.followup.sent[0]["embed"].description

    # A requirement the test account does not meet still proves the code exists.
    responses[711] = {
        "success": False, "error_code": "SPEND_REQUIREMENT_NOT_MET",
        "message": "The player does not meet this code's spending requirement.",
    }
    handler._submit_cooldowns.clear()
    vip = interaction(MEMBER)
    await handler._handle_enter_code(vip, "VIPONLY")
    assert vip.followup.sent[0]["embed"].title == "The code works, thank you"
    assert pending_codes(db) == ["VIPONLY"]
    assert handler._jobs.active_jobs() == []


# --------------------------------------------------------- panel, my accounts


@pytest.mark.asyncio
async def test_my_accounts_lists_own_accounts_of_every_kingdom_with_recent_results(db):  # noqa: F811
    handler = make_handler(db)
    await register(handler, GUILD, MEMBER, "601")
    add_account(db, "602", MEMBER)  # their second account plays in another kingdom
    await register(handler, GUILD, MANAGER, "603")
    assert await handler._player_registry_service.set_players_enabled(["602"], False) == 1
    add_code(db, 1, "OLD", status="completed")
    add_code(db, 2, "NEW", status="completed")
    with Session(db.engine) as session, session.begin():
        session.add_all([
            GiftCodeRedemption(user_id=BOT_ID, player_id="601", gift_code="NEW", success=True),
            GiftCodeRedemption(user_id=BOT_ID, player_id="601", gift_code="OLD", success=False,
                               error_code="ALREADY_REDEEMED_BY_API"),
            GiftCodeRedemption(user_id=BOT_ID, player_id="602", gift_code="OLD", success=False,
                               error_code="KINGDOM_MISMATCH"),
        ])

    action = interaction(MEMBER)
    await handler._handle_my_accounts(action)

    assert action.response.deferred["ephemeral"] is True
    assert action.followup.sent[0]["ephemeral"] is True
    text = accounts_text(action.followup.sent[0]["view"])
    assert text == (
        # Both places a member has are taken; the button that would be refused is off.
        "### My accounts\n2 of 2 accounts. To add another, remove one or ask a server manager.\n"
        "**Gov 601**\n`601`, kingdom 830\nReceived: `NEW`, `OLD`\n"
        "**Gov 602**\n`602`, kingdom 795\nNot received: `OLD` (kingdom does not match)\n"
        "Codes are off. If you did not switch them off, check the Governor ID in the game."
    )

    # The list is shared: the same accounts show wherever the member asks.
    elsewhere = interaction(MEMBER, guild_id=OTHER_GUILD)
    await handler._handle_my_accounts(elsewhere)
    assert accounts_text(elsewhere.followup.sent[0]["view"]) == text

    newcomer = interaction(OTHER_MEMBER)
    await handler._handle_my_accounts(newcomer)
    assert "You have not added an account yet." in accounts_text(newcomer.followup.sent[0]["view"])


@pytest.mark.asyncio
async def test_the_posted_gift_code_panel_says_what_the_bot_does_and_no_more(db):  # noqa: F811
    handler = make_handler(db)
    channel = Channel(789, GUILD)
    # /settings is the one place that posts it (handlers/guild_config_handler.py).
    await handler.post_panel(channel)
    panel = channel.sent[0]
    assert panel["embed"].title == "Gift codes" and panel["embed"].fields == []
    assert panel["embed"].description.endswith("You can add up to 2 accounts.")
    assert isinstance(panel["view"], GiftPanelView) and panel["view"].is_persistent()
    # Two in a row at most: a phone has no room for a third. The ids are those of every
    # panel posted before, or their buttons would stop working.
    assert [(item.row, item.label, item.custom_id) for item in panel["view"].children] == [
        (0, "Add my ID", "giftpanel:add"), (0, "My accounts", "giftpanel:mine"),
        (1, "Active codes", "giftpanel:codes"), (1, "Submit a code", "giftpanel:submit"),
    ]
    colored = [item.label for item in panel["view"].children if item.style is not discord.ButtonStyle.secondary]
    assert colored == ["Add my ID"]
    assert not hasattr(handler, "_handle_gift_panel")


@pytest.mark.asyncio
async def test_panel_buttons_open_the_member_workflows_and_refuse_banned_users(db):  # noqa: F811
    handler = make_handler(db)
    handler._handle_my_accounts = AsyncMock()
    handler._handle_active_codes = AsyncMock()
    view = GiftPanelView(handler)
    action = interaction(MEMBER)

    assert await view.interaction_check(action)
    await view.mine_button.callback(action)
    handler._handle_my_accounts.assert_awaited_once_with(action)
    await view.codes_button.callback(action)
    handler._handle_active_codes.assert_awaited_once_with(action)

    handler._access._banned_user_ids = {MEMBER}
    banned = interaction(MEMBER)
    assert not await view.interaction_check(banned)
    assert banned.response.sent[0]["embed"].title == "Not allowed"
    # Members of a server that sets no limit are not told of one.
    assert "up to" not in build_panel_embed(0).description


@pytest.mark.asyncio
async def test_gift_command_opens_the_panel_privately_for_whoever_has_no_account(db):  # noqa: F811
    handler = make_handler(db)
    action = interaction(MEMBER)
    await handler._handle_gift(action)
    assert action.response.deferred["ephemeral"] is True
    panel = action.followup.sent[0]
    assert panel["ephemeral"] is True and panel["embed"].title == "Gift codes"
    assert isinstance(panel["view"], GiftPanelView)
    assert action.channel.sent == []  # nothing is posted in the channel

    outside = interaction(MEMBER, guild_id=None)
    await handler._handle_gift(outside)
    assert outside.response.sent[0]["embed"].title == "Not allowed"


@pytest.mark.asyncio
async def test_active_codes_are_one_private_copyable_list(db):  # noqa: F811
    handler = make_handler(db)
    handler._gift_code_service.get_available_gift_codes = AsyncMock(return_value={"success": True, "data": [
        {"code": "ALPHA", "expiresAt": "2099-01-01T00:00:00Z"}, {"code": "BE`TA"}, {"id": 3},
    ]})
    for action in (interaction(MEMBER), interaction(MANAGER, manage=True)):
        await handler._handle_active_codes(action)
        reply = action.followup.sent[0]
        assert action.response.deferred["ephemeral"] is True and reply["ephemeral"] is True
        # In the text of the message, each code once: a phone does not copy the text of an embed.
        assert "embed" not in reply
        assert reply["content"] == (
            "`ALPHA`, expires <t:4070908800:R>\n`BETA`, expiry not stated\n\n"
            "If you added your ID, the bot redeems these for you."
        )
        # Managers enter a code to run it again; the only button leads to the game's own page.
        (link,) = reply["view"].children
        assert link.url == "https://kingshot-giftcode.centurygame.com"

    handler._gift_code_service.get_available_gift_codes = AsyncMock(return_value={"success": True, "data": []})
    empty = interaction(MEMBER)
    await handler._handle_active_codes(empty)
    assert empty.followup.sent[0]["embed"].title == "No active codes right now"


def test_active_codes_fit_one_message_and_read_well_in_ukrainian(db):  # noqa: F811
    handler = make_handler(db)
    codes = [{"code": f"CODE{number}", "expiresAt": "2099-01-01T00:00:00Z"} for number in range(200)]
    text = handler._active_codes_text(codes, discord.Locale.ukrainian)
    # "до" takes a date: with Discord's relative time it read "діє до через 8 днів".
    assert text.startswith("`CODE0`, діє до <t:4070908800:d>\n") and ":R>" not in text
    assert len(text) <= 2000 and "…і ще " in text


@pytest.mark.asyncio
async def test_an_entered_code_is_checked_with_up_to_three_accounts(db):  # noqa: F811
    invalid = {"success": False, "error_code": "INVALID_PLAYER_ID", "message": "Player not found."}
    handler = make_handler(db, responses={741: invalid, 742: invalid})
    handler._ensure_pending_worker = lambda: None
    await register(handler, GUILD, MANAGER, "741", "742", "743", "744")

    # Two test accounts are broken; the third proves the code.
    action = interaction(MEMBER)
    await handler._handle_enter_code(action, "TRIPLE")
    assert action.followup.sent[0]["embed"].title == "The code works, thank you"
    assert action.followup.sent[0]["embed"].description == "The bot is redeeming `TRIPLE` for all accounts now."
    assert handler._gift_code_service.calls == [(741, "TRIPLE"), (742, "TRIPLE"), (743, "TRIPLE")]
    assert pending_codes(db) == ["TRIPLE"]

    # When none of the three can use it, the code is not queued and nobody else is tried.
    handler._gift_code_service.responses[743] = invalid
    handler._gift_code_service.calls.clear()
    unsure = interaction(OTHER_MEMBER)
    await handler._handle_enter_code(unsure, "UNSURE")
    embed = unsure.followup.sent[0]["embed"]
    assert embed.title == "Not clear whether the code works"
    assert embed.description == (
        "The bot tried `UNSURE` on a few accounts and the game refused each of them. "
        "You can try it on your own account."
    )
    (link,) = unsure.followup.sent[0]["view"].children
    assert link.label == "Redeem it yourself" and link.url == "https://kingshot-giftcode.centurygame.com"
    assert len(handler._gift_code_service.calls) == 3
    assert pending_codes(db) == ["TRIPLE"]


# ------------------------------------------------------- second review fixes


def _failed(status, code):
    return {"success": False, "status_code": status, "error_code": code, "error_message": code}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answer, temporary",
    [
        # About the account: no such player, or an ID the API refuses.
        (_failed(404, "NOT_FOUND"), False),
        (_failed(400, "BAD_REQUEST"), False),
        # About the service, however long it lasts.
        (_failed(None, "MISSING_API_KEY"), True),
        (_failed(401, "AUTH_ERROR"), True),
        (_failed(402, "PREMIUM_REQUIRED"), True),
        (_failed(403, "FORBIDDEN"), True),
        (_failed(429, "RATE_LIMITED"), True),
        (_failed(429, "DAILY_LIMIT"), True),
        (_failed(503, "GATEWAY_ERROR"), True),
        (_failed(None, "NETWORK_ERROR"), True),
        (_failed(200, "BAD_ANSWER"), True),
        # The player exists, but the kingdom was not collected yet.
        ({"success": True, "status_code": 200, "data": {"id": "1", "name": "Gov", "kingdom": 0}}, True),
    ],
    ids=lambda value: (value.get("error_code") or "NO_KINGDOM") if isinstance(value, dict) else "",
)
async def test_only_an_unknown_player_is_final_when_the_kingdom_is_looked_up(answer, temporary):
    from services.gift_redemption_service import GiftRedemptionService

    gift = SimpleNamespace(redeem_gift_code_remote=AsyncMock(return_value=dict(MISMATCH)))
    service = GiftRedemptionService(gift, SimpleNamespace(), SimpleNamespace(get_player=AsyncMock(return_value=answer)))

    async def redeem(kingdom):
        player = SimpleNamespace(
            player_id="1", player_name="Gov", kingdom=kingdom, player_uid="30679898", castle_level=None
        )
        return await service._redeem_player(player, 1, "CODE", rate_limit_wait=AsyncMock(), stop_event=None)

    moved, new = await redeem("830"), await redeem(None)

    assert moved["error_code"] == ("KINGDOM_REFRESH_UNAVAILABLE" if temporary else "KINGDOM_MISMATCH")
    assert new["error_code"] == ("PLAYER_LOOKUP_UNAVAILABLE" if temporary else "PLAYER_LOOKUP_FAILED")
    assert is_retryable_result(moved) is is_retryable_result(new) is temporary
    # Asked by Governor ID, whatever uid is stored.
    assert {call.args for call in service._kingshot_data_service.get_player.await_args_list} == {("1",)}


@pytest.mark.asyncio
async def test_outage_passes_never_complete_a_code_that_has_not_expired(db):  # noqa: F811
    # One account: every pass "reaches" it, but an outage settles nobody.
    handler = no_retry_delays(make_handler(db, responses={991: OUTAGE}))
    await register(handler, GUILD, MEMBER, "991")
    with Session(db.engine) as session, session.begin():
        session.add(GiftCode(
            id=9, code="WEEKLONG", created_at_api=datetime.now(UTC) - timedelta(days=4),
            discovered_at=datetime.now(UTC) - timedelta(hours=handler.MAX_AUTO_PENDING_HOURS + 5),
            expires_at=datetime.now(UTC) + timedelta(days=3), auto_redeem_status="pending",
        ))
    for _ in range(handler.MAX_AUTO_TRANSIENT_PASSES + 2):
        code_row = (await handler._gift_code_service.list_pending_gift_codes())[0]
        assert await handler._run_auto_redemption(code_row) is False
    # Still valid for three days: neither the pass limit nor the 72-hour limit ends it.
    assert pending_codes(db) == ["WEEKLONG"]


@pytest.mark.asyncio
async def test_an_account_that_cannot_be_looked_up_does_not_hold_a_code_for_a_day(db):  # noqa: F811
    refused = {"success": False, "error_code": "PLAYER_LOOKUP_UNAVAILABLE", "message": "The token was refused."}
    handler = no_retry_delays(make_handler(db, responses={992: refused}))
    await register(handler, GUILD, MEMBER, "991", "992")
    with Session(db.engine) as session, session.begin():
        session.add(GiftCode(
            id=9, code="WEEKLONG", created_at_api=datetime.now(UTC), discovered_at=datetime.now(UTC),
            expires_at=datetime.now(UTC) + timedelta(days=3), auto_redeem_status="pending",
        ))
    finished = []
    while pending_codes(db):
        code_row = (await handler._gift_code_service.list_pending_gift_codes())[0]
        finished.append(await handler._run_auto_redemption(code_row))
        # Except the first pass, which settled the other account, each waits the longest time.
        if len(finished) == 2:
            (retry_at,) = handler._auto_retry_after.values()
            wait = retry_at - time.monotonic()
            assert wait > handler.AUTO_RETRY_DELAYS_AFTER_TRANSIENT_SECONDS[-1] - 5
    assert finished == [False] * (handler.MAX_AUTO_TRANSIENT_PASSES - 1) + [True]


def test_an_interrupted_pass_never_reads_as_finished():
    from handlers.gift_code_handler import GiftCodeHandler

    handler = GiftCodeHandler(SimpleNamespace(), SimpleNamespace(), SimpleNamespace(), SimpleNamespace(admin_user_ids=set()))
    untouched = handler._build_auto_redemption_embed("CODE", 3, [], final=False)
    assert untouched.description == "`CODE`\nThe game has not answered yet, the bot keeps trying."
    partly = handler._build_auto_redemption_embed("CODE", 3, [{"status_category": "success"}], final=False)
    assert partly.description == (
        "`CODE`\n**1 of 3** accounts has the reward. The game has not answered for 2 yet, the bot keeps trying."
    )
    # The sentence says all there is until the run is over.
    assert partly.fields == []
    done = handler._build_auto_redemption_embed("CODE", 3, [{"status_category": "success"}], final=True)
    assert "again" not in done.description and "The game never answered for 2." in done.description


def test_a_note_about_the_others_is_only_where_somebody_is_left():
    from handlers.gift_code_handler import GiftCodeHandler

    handler = GiftCodeHandler(SimpleNamespace(), SimpleNamespace(), SimpleNamespace(), SimpleNamespace(admin_user_ids=set()))
    note = "The code expired before the bot could try the others again."
    got = [{"status_category": "success"}]
    assert handler._build_auto_redemption_embed("CODE", 2, got, expired=True).description.endswith(note)
    everyone = handler._build_auto_redemption_embed("CODE", 1, got, expired=True).description
    assert "expired" not in everyone and everyone.endswith("Look in your in-game mail.")
    # An operator's run of the whole list, asked for from a server with no accounts.
    assert handler._build_auto_redemption_embed("CODE", 0, []).description == (
        "`CODE`\nNo account of this server has codes on."
    )


def test_submission_budgets_are_per_member_and_per_server():
    from handlers.gift_code_handler import GiftCodeHandler

    handler = GiftCodeHandler(SimpleNamespace(), SimpleNamespace(), SimpleNamespace(), SimpleNamespace(admin_user_ids=set()))
    handler.SUBMIT_USER_COOLDOWN_SECONDS = 0
    for _ in range(handler.SUBMIT_USER_MAX_PER_HOUR):
        assert handler._claim_submit_slot(1, GUILD) is None
    assert "several codes" in handler._claim_submit_slot(1, GUILD)
    # Other members of the server still can, until the server's own budget is used up...
    for user_id in range(2, 2 + handler.SUBMIT_GUILD_MAX_PER_HOUR - handler.SUBMIT_USER_MAX_PER_HOUR):
        assert handler._claim_submit_slot(user_id, GUILD) is None
    assert "This server" in handler._claim_submit_slot(50, GUILD)
    # ...and another server is not affected.
    assert handler._claim_submit_slot(50, OTHER_GUILD) is None


def test_threads_use_their_own_send_permission_and_are_not_announcement_channels():
    from handlers.setup_prompts import bot_can_post, bot_send_permission, is_announcement_target

    thread = object.__new__(discord.Thread)
    read_only_parent = discord.Permissions(view_channel=True, send_messages=False, send_messages_in_threads=True,
                                           embed_links=True)
    assert bot_send_permission(thread, read_only_parent) is True
    assert bot_send_permission(SimpleNamespace(), read_only_parent) is False
    assert is_announcement_target(thread) is False
    assert is_announcement_target(object.__new__(discord.TextChannel)) is True
    assert is_announcement_target(SimpleNamespace(id=1)) is True

    def broken(member):
        raise discord.ClientException("Parent channel not found")

    uncached = SimpleNamespace(guild=SimpleNamespace(me=object()), permissions_for=broken)
    assert bot_can_post(uncached) is True  # cannot be checked: do not block the command
