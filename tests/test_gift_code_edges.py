"""Automatic runs when something happens in the middle: an outage, a restart, an account
added or switched on, a code that runs out or has expired."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from db.models import GiftCodeRedemption, RegisteredPlayer, SiteSetting
from handlers.gift_code_handler import GiftCodeHandler
from handlers.gift_members import RERUN_EXPIRED
from services.card_drawing import GOOD
from services.gift_code_service import GiftCodeService
from services.gift_redemption_service import is_retryable_result
from services.public_signup import REDEEM_KEY
from tests.test_gift_code_rosters import (  # noqa: F401
    BOT_ID, GUILD, MANAGER, MEMBER, OPERATOR, OTHER_GUILD, OTHER_MEMBER, Channel, add_code, announcing_channel,
    db, gift_server, interaction, make_handler, pending_codes, register,
)
from tests.test_gift_code_ui import accounts_text, press_account_button

OUTAGE = {"success": False, "error_code": "API_ERROR", "message": "Service unavailable"}
MISMATCH = {"success": False, "error_code": "KINGDOM_MISMATCH", "message": "The kingdom does not match this player."}


def make(db, **options):  # noqa: F811
    handler = make_handler(db, **options)
    handler._redemption.REDEEM_RETRY_DELAY_SECONDS = 0
    handler._redemption.REDEEM_RETRY_MAX_DELAY_SECONDS = 0
    handler.ANNOUNCEMENTS_RETRY_SECONDS = 0
    # Each test runs the pending codes itself.
    handler._ensure_pending_worker = lambda: None
    return handler


def enabled(db):  # noqa: F811
    with Session(db.engine) as session:
        return dict(session.execute(select(RegisteredPlayer.player_id, RegisteredPlayer.enabled)).all())


def asked(handler):
    """The Governor IDs the game was asked about since the last call."""
    calls, handler._gift_code_service.calls[:] = list(handler._gift_code_service.calls), []
    return sorted({player_id for player_id, _ in calls})


async def paused_account(db, responses):  # noqa: F811
    """An account (951) paused after failing on three codes, the last of them still active."""
    handler = make(db, responses=responses)
    handler._bot.get_user = lambda _: SimpleNamespace(send=AsyncMock())
    await register(handler, GUILD, MEMBER, "951", "952")
    for number, code in enumerate(("ONE", "TWO", "THREE"), 1):
        add_code(db, number, code)
        await handler._process_pending_codes()
    assert enabled(db) == {"951": False, "952": True}
    handler._gift_code_service.active = ["THREE"]
    asked(handler)
    return handler


async def switch_on(handler, player_id):
    member = interaction(MEMBER)
    await handler._handle_my_accounts(member)
    await press_account_button(member.followup.sent[0]["view"], f"mine:toggle:{player_id}", interaction(MEMBER))


@pytest.mark.asyncio
async def test_switching_codes_on_tries_the_account_again(db):  # noqa: F811
    responses = {951: MISMATCH}
    handler = await paused_account(db, responses)
    # Its rows are from the same second in SQLite: put the failure before the switch.
    with Session(db.engine) as session, session.begin():
        for row in session.scalars(select(GiftCodeRedemption)):
            row.created_at = row.created_at.replace(year=row.created_at.year - 1)

    responses.clear()  # the kingdom was corrected
    await switch_on(handler, "951")
    await handler._process_pending_codes()

    assert asked(handler) == [951]
    assert enabled(db) == {"951": True, "952": True}


@pytest.mark.asyncio
async def test_an_account_a_rerun_did_not_try_is_not_paused_by_its_old_failures(db):  # noqa: F811
    handler = await paused_account(db, {951: MISMATCH})
    await handler._player_registry_service.set_players_enabled(["951"], True)
    with Session(db.engine) as session, session.begin():
        for player in session.scalars(select(RegisteredPlayer)):
            player.updated_at = player.created_at.replace(year=player.created_at.year - 1)

    await register(handler, GUILD, MEMBER, "953")
    await handler.catch_up_new_accounts()
    await handler._process_pending_codes()

    assert asked(handler) == [953]
    assert enabled(db)["951"] is True


@pytest.mark.asyncio
async def test_an_account_added_while_the_summary_is_posted_still_gets_the_code(db, gift_cards):  # noqa: F811
    channel = Channel(789, GUILD)
    handler = make(db, guild_settings=[gift_server(GUILD, 789)], channels={789: channel})
    handler._gift_code_service.active = ["LIVE"]
    await register(handler, GUILD, MEMBER, "961")
    add_code(db, 1, "LIVE")

    async def send(**_):
        await handler._handle_add_player_slash(interaction(OTHER_MEMBER), "962")
        return SimpleNamespace(id=1, edit=AsyncMock())

    channel.send = send
    await handler._process_pending_codes()
    await handler._process_pending_codes()

    assert asked(handler) == [961, 962]
    assert pending_codes(db) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("operator", [False, True])
async def test_a_rerun_interrupted_by_an_outage_still_retries_the_failed_accounts(db, operator):  # noqa: F811
    responses = {801: OUTAGE}
    handler = make(db, responses=responses)
    await register(handler, GUILD, MEMBER, "801", "805", "806")
    add_code(db, 4, "CODE", status="completed")
    await handler._gift_code_service.mark_gift_code_completed(4)
    with Session(db.engine) as session, session.begin():
        session.add(GiftCodeRedemption(user_id=BOT_ID, player_id="805", gift_code="CODE", success=False,
                                       error_code="CASTLE_LEVEL_TOO_LOW"))
    await handler._handle_enter_code(interaction(OPERATOR if operator else MANAGER, manage=True), "CODE")

    await handler._process_pending_codes()
    assert asked(handler) == [801] and pending_codes(db) == ["CODE"]

    responses.clear()
    handler._auto_retry_after.clear()
    await handler._process_pending_codes()
    assert asked(handler) == [801, 805, 806] and pending_codes(db) == []


@pytest.mark.asyncio
async def test_a_reruns_next_pass_does_not_ask_again_about_who_was_settled(db):  # noqa: F811
    responses = {805: OUTAGE, 802: {"success": False, "error_code": "CASTLE_LEVEL_TOO_LOW", "message": "Too low"}}
    handler = make(db, responses=responses)
    await register(handler, GUILD, MEMBER, "802", "805")
    add_code(db, 4, "CODE", status="completed")
    await handler._gift_code_service.mark_gift_code_completed(4)
    await handler._handle_enter_code(interaction(MANAGER, manage=True), "CODE")

    await handler._process_pending_codes()
    assert asked(handler) == [802, 805]
    responses.pop(805)
    handler._auto_retry_after.clear()
    await handler._process_pending_codes()
    assert asked(handler) == [805] and pending_codes(db) == []
    assert handler._retry_failed == {} and handler._rerun_attempted == {}


@pytest.mark.asyncio
async def test_a_rerun_of_an_expired_code_is_refused_and_does_not_use_up_the_hour(db):  # noqa: F811
    handler = make(db)
    await register(handler, GUILD, MEMBER, "801", "803")
    add_code(db, 4, "OLDCODE", status="completed", expires_in_days=-2)
    await handler._gift_code_service.mark_gift_code_completed(4)

    for _ in range(2):
        manager = interaction(MANAGER, manage=True)
        await handler._handle_enter_code(manager, "OLDCODE")
        assert "expired" in manager.followup.sent[0]["embed"].title
    assert pending_codes(db) == []
    rerun = await handler.request_rerun("OLDCODE", GUILD, is_operator=False)
    assert (rerun.status, rerun.missing, rerun.total) == (RERUN_EXPIRED, 2, 2)


@pytest.mark.asyncio
async def test_a_server_whose_accounts_were_skipped_is_told_the_code_ran_out(db, gift_cards):  # noqa: F811
    here, there = Channel(789, GUILD), Channel(790, OTHER_GUILD)
    limit = {"success": False, "error_code": "GIFT_CODE_CLAIM_LIMIT_REACHED", "global_code_error": True,
             "message": "Gift code claim limit has been reached."}
    handler = make(db, responses={902: limit}, channels={789: here, 790: there},
                   guild_settings=[gift_server(GUILD, 789), gift_server(OTHER_GUILD, 790)])
    handler._redemption.REDEEM_CONCURRENCY = handler._redemption.MAX_REDEEM_CONCURRENCY = 1
    handler._config.max_self_registered_players = 0  # plain order: 901 gets it, 902 hits the limit
    await register(handler, OTHER_GUILD, OTHER_MEMBER, "901", "903", "904")
    await register(handler, GUILD, MEMBER, "902")
    add_code(db, 1, "LIMITED")

    await handler._process_pending_codes()

    embed = there.sent[-1]["embed"]
    assert "**1 of 3** accounts got it before its claim limit was reached." in embed.description


def test_a_server_served_before_the_code_ran_out_sees_a_plain_success():
    limit = {"player_id": "2", "error_code": "GIFT_CODE_CLAIM_LIMIT_REACHED", "message": "Ran out."}
    served = [{"player_id": "1", "success": True, "status_category": "success"}]
    assert GiftCodeHandler._auto_card_style(served, final=True, rejection=limit)[1] == GOOD


@pytest.mark.asyncio
async def test_an_import_that_only_switches_accounts_on_queues_the_active_codes(db):  # noqa: F811
    handler = make(db)
    handler._gift_code_service.active = ["LIVE"]
    await register(handler, GUILD, MANAGER, "971", "972")
    await handler._player_registry_service.set_players_enabled(["972"], False)
    add_code(db, 1, "LIVE")
    await handler._process_pending_codes()
    asked(handler)
    members = [{"id": player_id, "name": "", "power": 0, "town_hall_level": 0, "rank": 1} for player_id in ("971", "972")]
    answer = {"id": 5, "abbr": "AAA", "name": "A", "kingdom": 830, "members": members}
    handler._kingshot_data_service = SimpleNamespace(
        configured=True, get_alliance=AsyncMock(return_value={"success": True, "status_code": 200, "data": answer})
    )

    done = await handler.import_alliance("5", 830, user_id=MANAGER, guild_id=GUILD)
    await handler._process_pending_codes()

    assert done.outcome.reenabled == ["972"] and done.catching_up is True
    assert asked(handler) == [972]


@pytest.mark.asyncio
async def test_one_account_that_always_fails_does_not_keep_a_code_open_for_good(db, gift_cards, monkeypatch):  # noqa: F811
    channel = announcing_channel(789, GUILD)
    handler = make(db, responses={932: OUTAGE}, guild_settings=[gift_server(GUILD, 789)], channels={789: channel})
    await register(handler, GUILD, MEMBER, "931", "932")
    add_code(db, 7, "STUCK", expires_in_days=30)
    for _ in range(10):
        handler._auto_retry_after.clear()
        await handler._process_pending_codes()
    assert pending_codes(db) == ["STUCK"]  # an outage of a few hours looks the same

    monkeypatch.setattr(handler, "MAX_AUTO_STUCK_SECONDS", 0.0)
    handler._auto_retry_after.clear()
    await handler._process_pending_codes()
    assert pending_codes(db) == [] and handler._auto_stuck_since == {}


async def one_retrying_summary(db, channel, responses):  # noqa: F811
    handler = make(db, responses=responses, guild_settings=[gift_server(GUILD, 789)], channels={789: channel})
    await register(handler, GUILD, MEMBER, "941", "942")
    add_code(db, 8, "WOBBLY")
    await handler._process_pending_codes()
    assert len(channel.sent) == 1
    return handler


@pytest.mark.asyncio
@pytest.mark.parametrize(("error", "messages"), [
    (discord.DiscordServerError(SimpleNamespace(status=503, reason="Service Unavailable"), "upstream"), 1),
    (discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "Unknown Message"), 2),
])
async def test_only_a_deleted_summary_is_posted_again(db, gift_cards, error, messages):  # noqa: F811
    channel, responses = announcing_channel(789, GUILD), {942: OUTAGE}
    handler = await one_retrying_summary(db, channel, responses)
    channel.posted.edit.side_effect = error
    responses.clear()
    handler._auto_retry_after.clear()
    await handler._process_pending_codes()
    assert len(channel.sent) == messages


@pytest.mark.asyncio
async def test_a_failed_read_of_the_stored_summaries_is_repeated(db, gift_cards):  # noqa: F811
    channel, responses = announcing_channel(789, GUILD), {942: OUTAGE}
    before = await one_retrying_summary(db, channel, responses)
    stored = await before._gift_code_service.get_announcements("WOBBLY")

    restarted = make(db, responses=responses, guild_settings=[gift_server(GUILD, 789)], channels={789: channel})
    restarted._gift_code_service.get_announcements = AsyncMock(side_effect=[RuntimeError("no connection"), stored])
    responses.clear()
    await restarted._process_pending_codes()
    assert len(channel.sent) == 1


@pytest.mark.asyncio
async def test_a_rerun_updates_only_the_summaries_it_changed(db, gift_cards):  # noqa: F811
    here, there = announcing_channel(789, GUILD), announcing_channel(790, OTHER_GUILD)
    handler = make(db, channels={789: here, 790: there},
                   guild_settings=[gift_server(GUILD, 789), gift_server(OTHER_GUILD, 790)])
    handler._gift_code_service.active = ["LIVE"]
    await register(handler, GUILD, MEMBER, "981")
    await register(handler, OTHER_GUILD, OTHER_MEMBER, "982")
    add_code(db, 1, "LIVE")
    await handler._process_pending_codes()
    drawn = len(gift_cards)

    await register(handler, GUILD, MEMBER, "983")
    await handler.catch_up_new_accounts()
    await handler._process_pending_codes()

    assert (here.posted.edit.await_count, there.posted.edit.await_count) == (1, 0)
    assert len(gift_cards) == drawn + 1


@pytest.mark.asyncio
async def test_a_member_whose_account_was_the_only_one_is_not_promised_a_summary(db):  # noqa: F811
    channel = announcing_channel(789, GUILD)
    handler = make(db, guild_settings=[gift_server(GUILD, 789)], channels={789: channel})
    await register(handler, GUILD, MEMBER, "941")
    await register(handler, OTHER_GUILD, OTHER_MEMBER, "950")
    member = interaction(MEMBER)
    await handler._handle_enter_code(member, "FRESH")
    assert "result will be" not in member.followup.sent[0]["embed"].description


@pytest.mark.asyncio
async def test_a_restart_waits_for_the_summary_being_posted(db, gift_cards):  # noqa: F811
    channel = announcing_channel(789, GUILD)
    handler = make(db, guild_settings=[gift_server(GUILD, 789)], channels={789: channel})
    del handler._ensure_pending_worker
    await register(handler, GUILD, MEMBER, "941")
    add_code(db, 8, "DEPLOY")
    posting = asyncio.Event()

    async def send(**message):
        channel.sent.append(message)
        posting.set()
        await asyncio.sleep(0.1)
        return channel.posted

    channel.send = send
    handler._ensure_pending_worker()
    await posting.wait()
    await handler.shutdown()

    assert await handler._gift_code_service.get_announcements("DEPLOY") != {}
    restarted = make(db, guild_settings=[gift_server(GUILD, 789)], channels={789: channel})
    await restarted._process_pending_codes()
    assert len(channel.sent) == 1


@pytest.mark.asyncio
async def test_my_accounts_says_when_the_owners_paused_public_accounts(db):  # noqa: F811
    handler = make(db)
    await handler._player_registry_service.register_players(
        [{"player_id": "77", "player_name": "P", "kingdom": "1"}], added_by_user_id=MEMBER, public_signup=True
    )
    member = interaction(MEMBER)
    await handler._handle_my_accounts(member)
    assert "paused" not in accounts_text(member.followup.sent[0]["view"])
    with Session(db.engine) as session, session.begin():
        session.add(SiteSetting(key=REDEEM_KEY, value="false", updated_by_user_id=OPERATOR))
    member = interaction(MEMBER)
    await handler._handle_my_accounts(member)
    assert "Codes are paused by the bot owners." in accounts_text(member.followup.sent[0]["view"])


@pytest.mark.asyncio
async def test_a_rejected_session_is_tried_again():
    service = GiftCodeService()
    service._send_redemption = AsyncMock(
        return_value=(SimpleNamespace(proxy_url=None), {"code": 1, "msg": "NOT LOGIN.", "err_code": 40009})
    )
    result = await service.redeem_gift_code_remote(1, "CODE", 830)
    assert result["error_code"] == "SESSION_REJECTED" and is_retryable_result(result)
