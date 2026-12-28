from types import SimpleNamespace


import pytest

from handlers.gift_code_handler import GiftCodeHandler
from handlers.gift_members import CHECK_ACCEPTED, CHECK_UNREACHABLE
from services.gift_card_renderer import UNANSWERED
from services.gift_redemption_service import (
    STATUS_ALREADY_REDEEMED,
    STATUS_API_REJECTED,
    STATUS_INVALID_ID,
    STATUS_SKIPPED,
    STATUS_SUCCESS,
)


class FakeGiftCodeService:
    def __init__(self):
        self.remote_calls = []

    async def get_redeemed_players(self, session, gift_code):
        del session, gift_code
        return {"111"}

    async def redeem_gift_code_remote(self, player_id, gift_code, kingdom_id=None):
        self.remote_calls.append((player_id, gift_code, kingdom_id))
        return {
            "success": True,
            "message": "OK",
        }


class FakeKingshotDataService:
    def __init__(self):
        self.player_calls = []

    async def get_player(self, player_id, *, refresh=False):
        assert refresh  # The stored profile may be from before a transfer.
        self.player_calls.append(str(player_id))
        return {
            "success": True,
            "status_code": 200,
            "data": {
                "id": str(player_id),
                "name": f"Player {player_id}",
                "avatar_url": "https://jeabslist.com/avatars/10a7bd51e48d3513e4767fc2fe964af5.png",
                "kingdom": 830,
                "town_hall_level": 55,
                "level": 1,
            },
        }


class FakeTrackingService:
    def __init__(self):
        self.metadata_rows = []
        self.log_rows = []

    async def sync_player_metadata_many(self, rows):
        self.metadata_rows.extend(rows)
        return len(rows)

    async def log_gift_code_redemptions_many(self, rows):
        self.log_rows.extend(rows)
        return rows

    async def track_user(self, **kwargs):
        del kwargs


def make_handler(
    gift_code_service=None,
    tracking_service=None,
    kingshot_data_service=None,
    player_registry_service=None,
    config=None,
):
    return GiftCodeHandler(
        gift_code_service=gift_code_service or FakeGiftCodeService(),
        player_info_service=SimpleNamespace(),
        bot=SimpleNamespace(),
        config=config or SimpleNamespace(admin_user_ids=[]),
        interaction_tracking_service=tracking_service or FakeTrackingService(),
        player_registry_service=player_registry_service,
        kingshot_data_service=kingshot_data_service or FakeKingshotDataService(),
    )


@pytest.mark.asyncio
async def test_auto_redemption_is_not_announced_without_a_success(monkeypatch):
    class FakeChannel:
        def __init__(self):
            self.sent_embeds = []

        async def send(self, *, embed, view=None):
            self.sent_embeds.append(embed)

    channel = FakeChannel()
    handler = make_handler()
    handler._config.auto_redeem_channels = {123}
    handler._bot.get_channel = lambda channel_id: channel if channel_id == 123 else None
    monkeypatch.setattr("handlers.gift_code_handler.discord.TextChannel", FakeChannel)

    await handler._send_auto_redemption_announcement(
        gift_code="CODE",
        total_players=3,
        results=[
            {"status_category": STATUS_API_REJECTED},
            {"status_category": STATUS_INVALID_ID},
            {"status_category": STATUS_ALREADY_REDEEMED},
        ],
    )

    # Announcements are only posted when at least one player got the code.
    assert channel.sent_embeds == []


@pytest.mark.asyncio
async def test_auto_redemption_announces_mixed_results_with_a_success(monkeypatch, gift_cards):
    class FakeChannel:
        def __init__(self):
            self.sent_embeds = []
            self.sent_files = []

        async def send(self, *, embed, files=(), view=None):
            self.sent_embeds.append(embed)
            self.sent_files.append(list(files))

    channel = FakeChannel()
    handler = make_handler()
    handler._config.auto_redeem_channels = {123}
    handler._bot.get_channel = lambda channel_id: channel if channel_id == 123 else None
    monkeypatch.setattr("handlers.gift_code_handler.discord.TextChannel", FakeChannel)

    await handler._send_auto_redemption_announcement(
        gift_code="CODE",
        total_players=2,
        results=[
            {"status_category": STATUS_SUCCESS},
            {"status_category": STATUS_API_REJECTED},
        ],
    )

    assert len(channel.sent_embeds) == 1
    # The counts are on the attached card, not in a text field.
    (card,) = gift_cards
    assert card.stats.counts[STATUS_SUCCESS] == 1
    assert card.stats.counts[STATUS_API_REJECTED] == 1
    assert card.title == "Gift code redeemed"
    embed = channel.sent_embeds[0]
    assert embed.image.url == "attachment://gift-code.png"
    assert embed.fields == [] and "**1 of 2** accounts" in embed.description
    assert [file.filename for file in channel.sent_files[0]] == ["gift-code.png"]


@pytest.mark.asyncio
async def test_result_card_breaks_the_run_down_by_the_accounts_stored_kingdoms(gift_cards):
    handler = make_handler()
    # An account that already had the code is answered without a kingdom lookup, so its
    # result names no kingdom: the card has to take it from the list.
    results = [
        {"player_id": "1", "status_category": STATUS_SUCCESS},
        {"player_id": "2", "status_category": STATUS_ALREADY_REDEEMED},
        {"player_id": "3", "status_category": STATUS_ALREADY_REDEEMED},
        {"player_id": "4", "status_category": STATUS_SUCCESS, "kingdom": "777"},
    ]
    players = [
        SimpleNamespace(player_id="1", kingdom="830"),
        SimpleNamespace(player_id="2", kingdom="830"),
        SimpleNamespace(player_id="3", kingdom="795"),
        # Transferred since it was stored: the kingdom resolved while redeeming wins.
        SimpleNamespace(player_id="4", kingdom="795"),
    ]

    assert await handler._render_auto_card("CODE", results, handler._kingdoms_of(players), total=5, final=True)

    (card,) = gift_cards
    assert [(row.kingdom, sum(row.counts.values())) for row in card.stats.kingdoms] == [
        ("830", 2), ("777", 1), ("795", 1),
    ]
    # The fifth account of the run has no answer yet: it is counted, and not as refused.
    assert card.stats.total == 5 and card.stats.counts[UNANSWERED] == 1


@pytest.mark.asyncio
async def test_auto_redemption_summary_stays_text_when_the_card_cannot_be_used(monkeypatch):
    class FakeChannel:
        def __init__(self, can_attach=True):
            self.sent = []
            self.guild = SimpleNamespace(me=object())
            self._can_attach = can_attach

        def permissions_for(self, member):
            return SimpleNamespace(attach_files=self._can_attach)

        async def send(self, **kwargs):
            self.sent.append(kwargs)

    results = [{"status_category": "success"}, {"status_category": "api_rejected"}]

    async def announce(channel):
        handler = make_handler()
        handler._config.auto_redeem_channels = {123}
        handler._bot.get_channel = lambda channel_id: channel if channel_id == 123 else None
        await handler._send_auto_redemption_announcement(gift_code="CODE", total_players=2, results=results)
        return channel.sent[0]

    monkeypatch.setattr("handlers.gift_code_handler.discord.TextChannel", FakeChannel)
    # The bot may not attach files in this channel.
    sent = await announce(FakeChannel(can_attach=False))
    assert "files" not in sent and sent["embed"].image.url is None
    (counts,) = sent["embed"].fields
    # Only what happened: no row of zeros.
    assert counts.value == "Received: 1\nRejected: 1"

    # The card cannot be drawn.
    def broken(stats, **options):
        raise RuntimeError("no font")

    monkeypatch.setattr("services.gift_card_renderer.render_redemption_card", broken)
    sent = await announce(FakeChannel())
    assert "files" not in sent
    assert sent["embed"].fields[0].name == "Results"


@pytest.mark.asyncio
async def test_bulk_redemption_prefetches_and_persists_in_batches():
    gift_service = FakeGiftCodeService()
    tracking = FakeTrackingService()
    kingshot = FakeKingshotDataService()
    handler = make_handler(gift_service, tracking, kingshot)

    players = [
        SimpleNamespace(player_id="111", player_name="Already", enabled=True),
        SimpleNamespace(player_id="bad-id", player_name="Bad", enabled=True),
        SimpleNamespace(
            player_id="222",
            player_uid="db-uid-222",
            player_name="Pending",
            kingdom="830",
            castle_level="30",
            enabled=True,
        ),
    ]

    results = await handler._redemption.run_bulk(
        gift_code="CODE",
        players=players,
        actor_user_id=123,
        guild_id=456,
        channel_id=789,
    )

    assert gift_service.remote_calls == [(222, "CODE", "830")]
    assert [result["status_category"] for result in results] == [
        STATUS_ALREADY_REDEEMED,
        STATUS_INVALID_ID,
        STATUS_SUCCESS,
    ]
    assert kingshot.player_calls == []
    assert len(tracking.log_rows) == 1
    assert tracking.log_rows[0]["player_id"] == "222"
    assert tracking.log_rows[0]["gift_code"] == "CODE"
    assert tracking.log_rows[0]["guild_id"] == 456
    # The profile came from the player's own row: nothing to write back.
    assert tracking.metadata_rows == []


@pytest.mark.asyncio
async def test_global_code_error_stops_after_probe_and_skips_remaining_players():
    class InvalidCodeGiftService(FakeGiftCodeService):
        async def get_redeemed_players(self, session, gift_code):
            del session, gift_code
            return set()

        async def redeem_gift_code_remote(self, player_id, gift_code, kingdom_id=None):
            self.remote_calls.append((player_id, gift_code, kingdom_id))
            return {
                "success": False,
                "message": "Gift code was not found or is incorrect.",
                "error_code": "GIFT_CODE_NOT_FOUND",
                "api_status": "CDK NOT FOUND",
                "global_code_error": True,
            }

    gift_service = InvalidCodeGiftService()
    tracking = FakeTrackingService()
    kingshot = FakeKingshotDataService()
    handler = make_handler(gift_service, tracking, kingshot)
    players = [
        SimpleNamespace(
            player_id=str(player_id),
            player_name=f"Player {player_id}",
            kingdom="830",
            enabled=True,
        )
        for player_id in range(222, 232)
    ]

    results = await handler._redemption.run_bulk(
        gift_code="WRONG-CODE",
        players=players,
        actor_user_id=123,
        guild_id=456,
        channel_id=789,
    )

    assert gift_service.remote_calls == [(222, "WRONG-CODE", "830")]
    assert kingshot.player_calls == []
    assert results[0]["status_category"] == STATUS_API_REJECTED
    assert [result["status_category"] for result in results[1:]] == [STATUS_SKIPPED] * 9
    assert len(tracking.log_rows) == 1
    assert tracking.log_rows[0]["error_code"] == "GIFT_CODE_NOT_FOUND"


@pytest.mark.asyncio
async def test_a_stored_kingdom_needs_no_player_lookup():
    class UnexpectedKingshotDataService:
        async def get_player(self, player_id, *, refresh=False):
            raise AssertionError(f"No lookup is needed for player {player_id}")

    gift_service = FakeGiftCodeService()
    handler = make_handler(
        gift_code_service=gift_service,
        kingshot_data_service=UnexpectedKingshotDataService(),
    )
    player = SimpleNamespace(
        player_id="222",
        player_uid="uid-222",
        player_name="Cached Player",
        kingdom="831",
        castle_level="30",
        enabled=True,
    )

    results = await handler._redemption.run_bulk(
        gift_code="CODE",
        players=[player],
        actor_user_id=123,
        guild_id=456,
        channel_id=789,
    )

    assert gift_service.remote_calls == [(222, "CODE", "831")]
    assert results[0]["status_category"] == STATUS_SUCCESS


@pytest.mark.asyncio
async def test_a_missing_kingdom_is_looked_up_by_governor_id():
    gift_service = FakeGiftCodeService()
    kingshot = FakeKingshotDataService()
    handler = make_handler(gift_code_service=gift_service, kingshot_data_service=kingshot)
    player = SimpleNamespace(player_id="222", player_name="Player", kingdom=None, enabled=True)

    results = await handler._redemption.run_bulk(
        gift_code="CODE",
        players=[player],
        actor_user_id=123,
        guild_id=456,
        channel_id=789,
    )

    assert kingshot.player_calls == ["222"]
    assert gift_service.remote_calls == [(222, "CODE", "830")]
    assert results[0]["status_category"] == STATUS_SUCCESS


@pytest.mark.asyncio
async def test_a_rejected_stored_kingdom_is_looked_up_and_tried_once_more():
    class TransferredPlayerGiftCodeService(FakeGiftCodeService):
        async def get_redeemed_players(self, session, gift_code):
            del session, gift_code
            return set()

        async def redeem_gift_code_remote(self, player_id, gift_code, kingdom_id=None):
            self.remote_calls.append((player_id, gift_code, kingdom_id))
            if kingdom_id == "829":
                return {
                    "success": False,
                    "message": "The kingdom does not match this player.",
                    "error_code": "KINGDOM_MISMATCH",
                    "api_status": "USER INFO ERROR",
                    "error_details": {"err_code": "40020"},
                }
            return {"success": True, "message": "OK"}

    gift_service = TransferredPlayerGiftCodeService()
    tracking = FakeTrackingService()
    kingshot = FakeKingshotDataService()
    handler = make_handler(gift_service, tracking, kingshot)
    player = SimpleNamespace(
        player_id="222",
        player_uid="old-uid",
        player_name="Cached Player",
        kingdom="829",
        castle_level="29",
        enabled=True,
    )

    results = await handler._redemption.run_bulk(
        gift_code="CODE",
        players=[player],
        actor_user_id=123,
        guild_id=456,
        channel_id=789,
    )

    assert gift_service.remote_calls == [(222, "CODE", "829"), (222, "CODE", "830")]
    assert kingshot.player_calls == ["222"]
    assert results[0]["status_category"] == STATUS_SUCCESS
    assert results[0]["attempts"] == 2
    assert tracking.metadata_rows[0]["kingdom"] == "830"
    # The lookup knows no internal uid: None leaves the stored one as it is.
    assert tracking.metadata_rows[0]["player_uid"] is None
    assert tracking.metadata_rows[0]["castle_level"] == "55"
    assert tracking.metadata_rows[0]["avatar_url"].startswith("https://jeabslist.com/avatars/")


@pytest.mark.asyncio
async def test_a_rejected_kingdom_is_final_when_the_game_gives_the_same_one_now():
    class MismatchGiftCodeService(FakeGiftCodeService):
        async def get_redeemed_players(self, session, gift_code):
            del session, gift_code
            return set()

        async def redeem_gift_code_remote(self, player_id, gift_code, kingdom_id=None):
            self.remote_calls.append((player_id, gift_code, kingdom_id))
            return {
                "success": False,
                "message": "The kingdom does not match this player.",
                "error_code": "KINGDOM_MISMATCH",
                "api_status": "USER INFO ERROR",
            }

    gift_service = MismatchGiftCodeService()
    kingshot = FakeKingshotDataService()
    handler = make_handler(gift_code_service=gift_service, kingshot_data_service=kingshot)
    player = SimpleNamespace(player_id="222", player_name="Player", kingdom="830", enabled=True)

    results = await handler._redemption.run_bulk(
        gift_code="CODE",
        players=[player],
        actor_user_id=123,
        guild_id=456,
        channel_id=789,
    )

    assert gift_service.remote_calls == [(222, "CODE", "830")]
    assert kingshot.player_calls == ["222"]
    # Final and counted: after three such codes the account is paused and its owner told.
    assert results[0]["status_category"] == STATUS_INVALID_ID
    assert results[0]["error_code"] == "KINGDOM_MISMATCH"


@pytest.mark.asyncio
async def test_accounts_whose_lookup_fails_never_hold_up_the_code_for_the_others():
    """A refused token can last for days: the accounts that need a lookup wait, the rest do not."""

    class MovedPlayersGiftCodeService(FakeGiftCodeService):
        async def get_recorded_outcomes(self, gift_code, error_codes):
            del gift_code, error_codes
            return []

        async def redeem_gift_code_remote(self, player_id, gift_code, kingdom_id=None):
            self.remote_calls.append((player_id, gift_code, kingdom_id))
            if kingdom_id == "829":
                return {"success": False, "message": "Rejected", "error_code": "KINGDOM_MISMATCH"}
            return {"success": True, "message": "OK"}

    class RefusedKingshotDataService:
        async def get_player(self, player_id, *, refresh=False):
            return {"success": False, "status_code": 401, "error_code": "AUTH_ERROR", "error_message": "bad token"}

    gift_service = MovedPlayersGiftCodeService()
    handler = make_handler(gift_code_service=gift_service, kingshot_data_service=RefusedKingshotDataService())
    # The first one tried has moved, and more of them in a row than end a pass come between the two that are fine.
    kingdoms = ["829", "830", *[None] * 8, "829", "830"]
    players = [
        SimpleNamespace(player_id=str(number), player_name="Gov", kingdom=kingdom, enabled=True)
        for number, kingdom in enumerate(kingdoms, 1)
    ]

    results = await handler._redemption.run_bulk(
        gift_code="CODE", players=players, actor_user_id=1, guild_id=None, channel_id=None,
        use_recorded_outcomes=True, stop_on_transient_probe=True,
    )

    assert len(results) == len(players)
    assert [result["player_id"] for result in results if result["status_category"] == STATUS_SUCCESS] == ["2", "12"]
    assert {result.get("error_code") for result in results} == {
        None, "KINGDOM_REFRESH_UNAVAILABLE", "PLAYER_LOOKUP_UNAVAILABLE",
    }


@pytest.mark.asyncio
async def test_transient_redemption_failures_retry(monkeypatch):
    class RetryGiftCodeService(FakeGiftCodeService):
        async def redeem_gift_code_remote(self, player_id, gift_code, kingdom_id=None):
            self.remote_calls.append((player_id, gift_code, kingdom_id))
            if len(self.remote_calls) == 1:
                return {
                    "success": False,
                    "message": "HTTP Error 503",
                    "error_code": "503",
                }
            return {"success": True, "message": "OK"}

    async def no_sleep(delay):
        del delay

    monkeypatch.setattr("services.gift_redemption_service.asyncio.sleep", no_sleep)
    monkeypatch.setattr("services.gift_redemption_service.random.uniform", lambda _start, _end: 0)

    gift_service = RetryGiftCodeService()
    handler = make_handler(gift_service)

    result = await handler._redemption.redeem_with_retries(
        player_id_int=222,
        kingdom_id="830",
        gift_code="CODE",
        player_id_for_logs="222",
    )

    assert result["success"] is True
    assert result["attempts"] == 2
    assert result["retries"] == 1
    assert gift_service.remote_calls == [(222, "CODE", "830"), (222, "CODE", "830")]


@pytest.mark.asyncio
async def test_rate_limit_retries_use_bounded_budget(monkeypatch):
    class RateLimitedGiftCodeService(FakeGiftCodeService):
        async def redeem_gift_code_remote(self, player_id, gift_code, kingdom_id=None):
            self.remote_calls.append((player_id, gift_code, kingdom_id))
            return {
                "success": False,
                "message": "The player is temporarily rate limited.",
                "error_code": "RATE_LIMITED",
            }

    async def no_sleep(delay):
        del delay

    monkeypatch.setattr("services.gift_redemption_service.asyncio.sleep", no_sleep)
    monkeypatch.setattr("services.gift_redemption_service.random.uniform", lambda _start, _end: 0)

    gift_service = RateLimitedGiftCodeService()
    handler = make_handler(gift_service)

    result = await handler._redemption.redeem_with_retries(
        player_id_int=222,
        kingdom_id="830",
        gift_code="CODE",
        player_id_for_logs="222",
    )

    assert result["success"] is False
    assert result["attempts"] == 4
    assert result["retries"] == 3
    assert gift_service.remote_calls == [(222, "CODE", "830")] * 4


@pytest.mark.asyncio
async def test_non_rate_limit_transient_failures_keep_standard_budget(monkeypatch):
    class FailingGiftCodeService(FakeGiftCodeService):
        async def redeem_gift_code_remote(self, player_id, gift_code, kingdom_id=None):
            self.remote_calls.append((player_id, gift_code, kingdom_id))
            return {
                "success": False,
                "message": "HTTP Error 503",
                "error_code": "503",
            }

    async def no_sleep(delay):
        del delay

    monkeypatch.setattr("services.gift_redemption_service.asyncio.sleep", no_sleep)
    monkeypatch.setattr("services.gift_redemption_service.random.uniform", lambda _start, _end: 0)

    gift_service = FailingGiftCodeService()
    handler = make_handler(gift_service)

    result = await handler._redemption.redeem_with_retries(
        player_id_int=222,
        kingdom_id="830",
        gift_code="CODE",
        player_id_for_logs="222",
    )

    assert result["success"] is False
    assert result["attempts"] == 3
    assert result["retries"] == 2
    assert gift_service.remote_calls == [(222, "CODE", "830")] * 3


@pytest.mark.asyncio
@pytest.mark.parametrize("own_kingdom", [None, "829"], ids=["no kingdom stored", "moved since"])
async def test_a_new_code_is_checked_with_the_next_account_when_the_first_cannot_be_looked_up(own_kingdom):
    """The submitter's own account goes first. A refused token says nothing about the code."""

    class Refused:
        async def get_player(self, player_id, *, refresh=False):
            return {"success": False, "status_code": 401, "error_code": "AUTH_ERROR", "error_message": "no"}

    class Codes(FakeGiftCodeService):
        def __init__(self, everyone=None):
            super().__init__()
            self.everyone = everyone

        async def redeem_gift_code_remote(self, player_id, gift_code, kingdom_id=None):
            self.remote_calls.append((player_id, kingdom_id))
            if kingdom_id == "829":
                return {"success": False, "message": "Another kingdom.", "error_code": "KINGDOM_MISMATCH"}
            return self.everyone or {"success": True, "message": "OK"}

        async def add_submitted_gift_code(self, code):
            return True, None

    def account(player_id, kingdom):
        return SimpleNamespace(
            player_id=player_id, player_name="Gov", kingdom=kingdom, enabled=True, added_in_guild_id=1
        )

    own = account("1", own_kingdom)

    class Registry:
        async def get_auto_redeem_targets(self, **kwargs):
            return [own, account("2", "830"), account("3", "830")]

        async def list_owned_entries(self, user_id):
            return [own]

    async def check(codes):
        handler = make_handler(codes, kingshot_data_service=Refused(), player_registry_service=Registry())
        handler._ensure_pending_worker = lambda: None
        return (await handler.check_new_code("NEWCODE", guild_id=1, requester_id=7))["status"]

    codes = Codes()
    assert await check(codes) == CHECK_ACCEPTED and codes.remote_calls[-1] == (2, "830")

    # An outage of the gift-code server itself still ends the check: the third is not asked.
    down = Codes({"success": False, "message": "HTTP error 503", "error_code": "503"})
    assert await check(down) == CHECK_UNREACHABLE and (3, "830") not in down.remote_calls
