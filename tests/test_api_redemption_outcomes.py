"""How the site counts and shows gift-code results: "already had it" is an outcome of its
own and no failure, counts are of accounts (each once per code, with its best outcome),
the redemption log's filters, an account's last result, the lowest-Town-Center order, a
code the game refused for everyone, and what a manager is told is still to set."""

from types import SimpleNamespace

import pytest
import pytest_asyncio

from db.models import (
    DiscordChannel,
    DiscordGuild,
    DiscordMember,
    GiftCode,
    GiftCodeRedemption,
    GuildConfiguration,
    RegisteredPlayer,
    ScheduledReminder,
    User,
)
from repositories.discord_repositories import GiftCodeRepository
from services.gift_redemption_service import GiftRedemptionService
from tests.sqlite_helpers import SqliteDb
from tests.test_api_servers import A, ADA, ALMA, ARNO, OWNER, PEOPLE, ago, get, send

PLAYERS = {
    # id: (owner, Town Center as stored)
    "a1": (ARNO, "9"),
    "a2": (ADA, "25"),
    "a3": (ALMA, "TG2"),
    "a4": (ARNO, None),
}


def redemption(code, player_id, *, minutes, ok=False, error=None, message="answer"):
    return GiftCodeRedemption(
        user_id=OWNER,
        player_id=player_id,
        gift_code=code,
        success=ok,
        error_code=error,
        response_message=message,
        created_at=ago(minutes=minutes),
    )


@pytest_asyncio.fixture
async def db():
    db = SqliteDb()
    for model in (ScheduledReminder, GuildConfiguration, DiscordChannel):
        model.__table__.create(db.engine)
    async with db.session() as session:
        session.add_all(
            [
                *(
                    User(id=user_id, username=f"user_{user_id}", display_name=name)
                    for user_id, name in PEOPLE.items()
                ),
                DiscordGuild(guild_id=A, name="Alpha Hall", bot_present=True),
                DiscordMember(guild_id=A, user_id=ALMA, is_manager=True),
                DiscordMember(guild_id=A, user_id=ARNO, is_manager=False),
                DiscordMember(guild_id=A, user_id=ADA, is_manager=False),
                # A kingdom and languages, but no channel for code summaries or the calendar.
                GuildConfiguration(
                    guild_id=A, kingdom_id=830, translation_languages="en,uk"
                ),
                *(
                    RegisteredPlayer(
                        player_id=player_id,
                        player_name=f"Name {player_id}",
                        kingdom="830",
                        castle_level=level,
                        enabled=True,
                        added_by_user_id=owner,
                        added_in_guild_id=A,
                        created_at=ago(days=5),
                        updated_at=ago(days=5),
                    )
                    for player_id, (owner, level) in PLAYERS.items()
                ),
                # No expiry date: nothing but the bot's mark tells that it stopped working.
                GiftCode(
                    id=1,
                    code="WINTER",
                    created_at_api=ago(days=2),
                    discovered_at=ago(days=2),
                    expires_at=None,
                    auto_redeem_status="completed",
                ),
                GiftCode(
                    id=2,
                    code="XMAS2026",
                    created_at_api=ago(days=1),
                    discovered_at=ago(days=1),
                    expires_at=ago(days=-5),
                    auto_redeem_status="completed",
                ),
                GiftCode(
                    id=3,
                    code="DEAD",
                    created_at_api=ago(days=3),
                    discovered_at=ago(days=3),
                    expires_at=None,
                    auto_redeem_status="rejected",
                    auto_redeem_completed_at=ago(days=3),
                ),
                # A busy game server, then a success: one account, redeemed, two attempts.
                redemption("WINTER", "a1", minutes=120, error="TIMEOUT_RETRY"),
                redemption("WINTER", "a1", minutes=110, ok=True),
                # The player took the code in the game before the bot did.
                redemption(
                    "WINTER", "a2", minutes=100, error="ALREADY_REDEEMED_BY_API"
                ),
                # Tried twice, failed twice: one account that failed.
                redemption(
                    "WINTER",
                    "a3",
                    minutes=90,
                    error="INVALID_PLAYER_ID",
                    message="Player ID does not exist.",
                ),
                redemption(
                    "WINTER",
                    "a3",
                    minutes=80,
                    error="INVALID_PLAYER_ID",
                    message="Player ID does not exist.",
                ),
                # Redeemed, then a manager's re-run found it taken: still redeemed.
                redemption("XMAS2026", "a1", minutes=40, ok=True),
                redemption("XMAS2026", "a1", minutes=10, error="ALREADY_REDEEMED"),
                redemption(
                    "XMAS2026", "a2", minutes=20, error="40007", message="TIME ERROR."
                ),
                redemption(
                    "DEAD",
                    "a4",
                    minutes=60,
                    error="GIFT_CODE_EXPIRED",
                    message="Gift code has expired.",
                ),
            ]
        )
    return db


def codes_by_name(listing) -> dict[str, dict]:
    return {row["code"]: row for row in listing}


@pytest.mark.asyncio
async def test_already_had_it_is_no_failure_and_accounts_count_once_per_code(db):
    codes = codes_by_name(await get(db, ALMA, f"/servers/{A}/codes"))
    winter = codes["WINTER"]
    assert (
        winter["ok"],
        winter["already"],
        winter["failed"],
        winter["players"],
        winter["attempts"],
    ) == (1, 1, 1, 3, 5)
    xmas = codes["XMAS2026"]
    assert (
        xmas["ok"],
        xmas["already"],
        xmas["failed"],
        xmas["players"],
        xmas["attempts"],
    ) == (1, 0, 1, 2, 3)

    # Why it failed: each account that never got the code once, the busy server's retry not at all.
    detail = await get(db, ALMA, f"/servers/{A}/codes/WINTER")
    assert detail["errors"] == [
        {
            "errorCode": "INVALID_PLAYER_ID",
            "count": 1,
            "sample": "Player ID does not exist.",
        }
    ]

    overview = await get(db, ALMA, f"/servers/{A}/overview")
    totals = overview["totals"]
    assert (
        totals["redemptions30d"],
        totals["redemptionsOk30d"],
        totals["redemptionsAlready30d"],
    ) == (6, 2, 1)
    days = overview["redemptionsByDay"]
    assert (
        sum(day["ok"] for day in days) == 2 and sum(day["already"] for day in days) == 1
    )
    assert sum(day["failed"] for day in days) == 3

    account = await get(db, ALMA, f"/servers/{A}/players/a2")
    assert (account["ok"], account["already"], account["failed"]) == (0, 1, 1)
    assert {row["outcome"] for row in account["redemptions"]} == {"already", "failed"}

    # Everything the owner asked for (every row here): accounts per code again.
    person = await get(db, OWNER, f"/users/{OWNER}")
    assert (
        person["redemptionsOk"],
        person["redemptionsAlready"],
        person["redemptionsFailed"],
    ) == (2, 1, 3)


@pytest.mark.asyncio
async def test_redemption_log_filters_by_outcome_by_part_of_a_code_and_by_the_visitors_accounts(
    db,
):
    log = f"/servers/{A}/redemptions"

    already = await get(db, ALMA, log, result="already")
    assert [(row["playerId"], row["outcome"]) for row in already["rows"]] == [
        ("a1", "already"),
        ("a2", "already"),
    ]
    failed = await get(db, ALMA, log, result="failed")
    assert failed["total"] == 5 and {row["outcome"] for row in failed["rows"]} == {
        "failed"
    }
    # A failure reason does not narrow the successes: there is none to narrow by.
    assert (await get(db, ALMA, log, result="ok", error="40007"))["total"] == 2
    # Already-had-it is not a reason for failing.
    everything = await get(db, ALMA, log)
    assert "ALREADY_REDEEMED_BY_API" not in {
        entry["errorCode"] for entry in everything["errorCodes"]
    }

    # Any letter case, or a part of a code; the reasons follow the code.
    winter = await get(db, ALMA, log, code="winter")
    assert (winter["codes"], winter["total"]) == (["WINTER"], 5)
    assert winter["errorCodes"] == [
        {"errorCode": "INVALID_PLAYER_ID", "count": 2},
        {"errorCode": "TIMEOUT_RETRY", "count": 1},
    ]
    xmas = await get(db, ALMA, log, code="xmas")
    assert (xmas["codes"], xmas["total"]) == (["XMAS2026"], 3)
    assert xmas["errorCodes"] == [{"errorCode": "40007", "count": 1}]
    unknown = await get(db, ALMA, log, code="nothing-like-it")
    assert (unknown["codes"], unknown["total"]) == (["nothing-like-it"], 0)

    # Only the visitor's own accounts, in a server and in the owner's log of everything.
    mine = await get(db, ARNO, log, mine="true")
    assert {row["playerId"] for row in mine["rows"]} == {"a1", "a4"} and mine[
        "total"
    ] == 5
    assert mine["errorCodes"] == [
        {"errorCode": "GIFT_CODE_EXPIRED", "count": 1},
        {"errorCode": "TIMEOUT_RETRY", "count": 1},
    ]
    assert (await get(db, OWNER, "/redemptions", mine="true"))["total"] == 0


@pytest.mark.asyncio
async def test_accounts_carry_their_last_result_and_sort_lowest_town_center_first(db):
    listing = await get(db, ALMA, f"/servers/{A}/players", sort="castle")

    assert [row["playerId"] for row in listing["rows"]] == ["a4", "a1", "a2", "a3"]
    last = {row["playerId"]: row["lastRedemption"] for row in listing["rows"]}
    # The last code tried, with the best of its attempts: a re-run's "already" after a success is a success.
    assert (last["a1"]["code"], last["a1"]["outcome"], last["a1"]["errorCode"]) == (
        "XMAS2026",
        "ok",
        None,
    )
    assert (last["a2"]["code"], last["a2"]["outcome"], last["a2"]["errorCode"]) == (
        "XMAS2026",
        "failed",
        "40007",
    )
    assert (last["a3"]["code"], last["a3"]["outcome"]) == ("WINTER", "failed")
    assert (last["a4"]["code"], last["a4"]["errorCode"]) == (
        "DEAD",
        "GIFT_CODE_EXPIRED",
    )

    # One account's answer carries it too (the list keeps the row a switch returns).
    one = await get(db, ARNO, f"/servers/{A}/players/a1")
    assert one["player"]["lastRedemption"]["code"] == "XMAS2026"
    switched = await send(
        db, ARNO, "PATCH", f"/servers/{A}/players/a1", {"enabled": False}
    )
    assert (
        switched.status_code == 200
        and switched.json()["lastRedemption"]["outcome"] == "ok"
    )


@pytest.mark.asyncio
async def test_a_code_the_game_refused_for_everyone_is_shown_as_no_longer_valid(db):
    dead = codes_by_name(await get(db, ARNO, f"/servers/{A}/codes"))["DEAD"]
    assert dead["status"] == "rejected" and dead["expiresAt"] is None

    detail = await get(db, ARNO, f"/servers/{A}/codes/DEAD")
    assert detail["rejectedReason"] == "GIFT_CODE_EXPIRED"
    # The reason is the game's answer to anyone: the visitor's server need not have tried it.
    assert (await get(db, OWNER, "/codes/DEAD"))[
        "rejectedReason"
    ] == "GIFT_CODE_EXPIRED"
    assert (await get(db, ARNO, f"/servers/{A}/codes/WINTER"))["rejectedReason"] is None

    totals = (await get(db, ARNO, f"/servers/{A}/overview"))["totals"]
    assert (totals["codes"], totals["codesActive"]) == (3, 2)

    # Running it again would only be refused again.
    state = await get(db, ALMA, f"/servers/{A}/codes/DEAD/rerun")
    assert (state["status"], state["canRerun"]) == ("rejected", False)


@pytest.mark.asyncio
async def test_managers_are_told_which_settings_are_missing(db):
    manager = await get(db, ALMA, f"/servers/{A}/overview")
    assert manager["setup"] == {
        "kingdom": True,
        "giftCodeChannel": False,
        "calendarChannel": False,
    }
    assert (await get(db, OWNER, f"/servers/{A}/overview"))["setup"] is not None
    assert (await get(db, ARNO, f"/servers/{A}/overview"))["setup"] is None


@pytest.mark.asyncio
async def test_a_servers_page_names_its_translation_languages(db):
    detail = await get(db, OWNER, f"/servers/{A}")

    assert [language["code"] for language in detail["languages"]] == ["en", "uk"]
    assert all(
        language["flag"] and language["native"] for language in detail["languages"]
    )


@pytest.mark.asyncio
async def test_a_wrong_bear_trap_time_names_its_trap(db):
    response = await send(
        db,
        ALMA,
        "PUT",
        f"/servers/{A}/calendar-pings",
        {
            "channelId": "1",
            "leadMinutes": 10,
            "events": [],
            "bearTraps": [{"trap": 2, "start": "25:99"}],
        },
    )

    assert response.status_code == 422
    assert (response.json()["code"], response.json()["trap"], response.json()["reason"]) == (
        "invalid_bear_trap",
        2,
        "format",
    )


@pytest.mark.asyncio
async def test_a_bear_trap_time_too_far_away_says_so_apart_from_a_wrong_format(db):
    response = await send(
        db,
        ALMA,
        "PUT",
        f"/servers/{A}/calendar-pings",
        {
            "channelId": "1",
            "leadMinutes": 10,
            "events": [],
            "bearTraps": [{"trap": 1, "start": "2099-01-01 19:30"}],
        },
    )

    assert response.status_code == 422
    assert (response.json()["code"], response.json()["trap"], response.json()["reason"]) == (
        "invalid_bear_trap",
        1,
        "too_far",
    )


# --- the bot marks the code ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_rejected_code_stays_rejected_when_its_run_ends_and_can_be_reopened(db):
    async with db.session() as session:
        codes = GiftCodeRepository(session)
        assert await codes.mark_rejected("WINTER") is True
        assert await codes.mark_rejected("WINTER") is False  # already marked
        assert await codes.mark_rejected("NOT-A-CODE") is False
        # The run that found out ends like any run: by marking its code completed.
        await codes.mark_completed(1)
        await codes.mark_completed(2)
    async with db.session() as session:
        codes = GiftCodeRepository(session)
        winter, xmas = await codes.get(1), await codes.get(2)
        assert (winter.auto_redeem_status, xmas.auto_redeem_status) == (
            "rejected",
            "completed",
        )
        assert winter.auto_redeem_completed_at is not None
        # New accounts reopen it like a finished code: the game is asked once more.
        assert await codes.mark_pending(1) is True
    async with db.session() as session:
        assert (
            await GiftCodeRepository(session).get(1)
        ).auto_redeem_status == "pending"


class _Codes:
    """The parts of GiftCodeService a run uses, and the marks it leaves."""

    def __init__(self, answer):
        self.answer = answer
        self.rejected = []

    async def get_recorded_outcomes(self, gift_code, final_error_codes):
        return []

    async def get_redeemed_players(self, session, gift_code):
        return set()

    async def redeem_gift_code_remote(self, player_id, gift_code, kingdom_id=None):
        return dict(self.answer)

    async def mark_gift_code_rejected(self, gift_code):
        self.rejected.append(gift_code)
        return True


class _Log:
    async def log_gift_code_redemptions_many(self, rows):
        return None

    async def sync_player_metadata_many(self, rows):
        return len(rows)


def _account(number):
    return SimpleNamespace(
        player_id=str(number), player_name=f"P{number}", kingdom="830"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answer", "marked"),
    [
        (
            {
                "success": False,
                "error_code": "GIFT_CODE_CLAIM_LIMIT_REACHED",
                "global_code_error": True,
            },
            ["CODE"],
        ),
        ({"success": False, "error_code": "INVALID_PLAYER_ID"}, []),
        ({"success": True, "message": "OK"}, []),
    ],
)
async def test_a_run_marks_a_code_the_game_refuses_for_everyone(answer, marked):
    codes = _Codes(answer)
    service = GiftRedemptionService(codes, _Log())

    await service.run_bulk(
        gift_code="CODE",
        players=[_account(1), _account(2)],
        actor_user_id=1,
        guild_id=None,
        channel_id=None,
    )
    assert codes.rejected == marked

    # A member's check of an entered code marks it the same way.
    codes.rejected.clear()
    await service.probe_code(
        gift_code="CODE",
        player=_account(3),
        actor_user_id=1,
        guild_id=None,
        channel_id=None,
    )
    assert codes.rejected == marked


@pytest.mark.asyncio
async def test_a_failed_mark_does_not_end_the_run():
    codes = _Codes(
        {"success": False, "error_code": "GIFT_CODE_EXPIRED", "global_code_error": True}
    )

    async def broken(gift_code):
        raise RuntimeError("database away")

    codes.mark_gift_code_rejected = broken
    results = await GiftRedemptionService(codes, _Log()).run_bulk(
        gift_code="CODE",
        players=[_account(1), _account(2)],
        actor_user_id=1,
        guild_id=None,
        channel_id=None,
    )
    assert [result["error_code"] for result in results] == [
        "GIFT_CODE_EXPIRED",
        "SKIPPED_GLOBAL_CODE_ERROR",
    ]
