"""What the gift-code channel says: the post about a code in both languages with the panel's
buttons under it, the code in a server without accounts, the notice about refused accounts;
and what a person who enters a code is told."""

import asyncio
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest
from discord.ui.view import ViewStore
from sqlalchemy.orm import Session

from db.models import GiftCode, GuildConfiguration
from handlers.gift_announcements import announcement_view, result_counts
from handlers.gift_code_handler import GiftCodeHandler
from handlers.gift_members import RERUN_EXPIRED, RERUN_NOT_NEEDED, RERUN_QUEUED, CodeRerun
from handlers.gift_panel import GiftPanelView, panel_buttons
from services.gift_redemption_service import FailingPlayer
from services.guild_configuration_service import GuildConfigurationService
from tests.test_gift_code_rosters import (  # noqa: F401
    GUILD, MANAGER, MEMBER, NO_KINGDOM_GUILD, OPERATOR, OTHER_GUILD, OTHER_MEMBER, Channel, add_code,
    announcing_channel, db, gift_server, interaction, make_handler, pending_codes, register,
)

UK = "uk"
OUTAGE = {"success": False, "error_code": "API_ERROR", "message": "Service unavailable"}
MISMATCH = {"success": False, "error_code": "KINGDOM_MISMATCH", "message": "The kingdom does not match this player."}
LIMIT = {
    "success": False, "error_code": "GIFT_CODE_CLAIM_LIMIT_REACHED",
    "message": "Gift code claim limit has been reached.", "global_code_error": True,
}
GOT, HAD = {"status_category": "success"}, {"status_category": "already_redeemed"}
REFUSED = {"status_category": "api_rejected", "error_code": "CASTLE_LEVEL_TOO_LOW"}
WRONG_ID = {"status_category": "invalid_id", "error_code": "INVALID_PLAYER_ID"}
UNANSWERED = {"status_category": "unanswered", "error_code": "API_ERROR"}


def ukrainian_server(guild_id, channel_id):
    settings = gift_server(guild_id, channel_id)
    settings.translation_languages = "uk,ko"
    return settings


def buttons(view):
    return [(item.label, item.custom_id or item.url, item.style.name) for item in view.children]


def plain_handler():
    return GiftCodeHandler(
        SimpleNamespace(), SimpleNamespace(), SimpleNamespace(), SimpleNamespace(admin_user_ids=set())
    )


def make(db, **options):  # noqa: F811
    handler = make_handler(db, **options)
    handler._redemption.REDEEM_RETRY_DELAY_SECONDS = 0
    handler._redemption.REDEEM_RETRY_MAX_DELAY_SECONDS = 0
    handler._ensure_pending_worker = lambda: None
    return handler


@pytest.fixture(autouse=True)
def no_retry_jitter(monkeypatch):
    monkeypatch.setattr("services.gift_redemption_service.random.uniform", lambda low, high: 0.0)


# ------------------------------------------------------------------ the buttons


@pytest.mark.asyncio
async def test_a_post_has_the_panels_own_buttons_and_one_link(monkeypatch):
    monkeypatch.setenv("WEB_PUBLIC_URL", "https://site.example")
    channel = SimpleNamespace(guild=SimpleNamespace(id=GUILD))
    link = f"https://site.example/s/{GUILD}/codes/XMAS"

    assert buttons(announcement_view("XMAS", channel)) == [
        ("Add my ID", "giftpanel:add", "primary"),
        ("My accounts", "giftpanel:mine", "secondary"),
        ("All results", link, "link"),
    ]
    assert buttons(announcement_view("XMAS", channel, UK)) == [
        ("Додати свій ID", "giftpanel:add", "primary"),
        ("Мої акаунти", "giftpanel:mine", "secondary"),
        ("Усі результати", link, "link"),
    ]


@pytest.mark.asyncio
async def test_a_press_under_a_post_reaches_the_registered_panel_whoever_sent_the_post():
    store = ViewStore(SimpleNamespace())
    panel = GiftPanelView(plain_handler())
    store.add_view(panel)
    # What discord.py does with the view of a message this process sent.
    post = discord.ui.View(timeout=None)
    for button in panel_buttons():
        post.add_item(button)
    store.add_view(post, 555)

    pressed = []
    panel._dispatch_item = lambda item, interaction: pressed.append(item.label)
    for custom_id in ("giftpanel:add", "giftpanel:mine"):
        store.dispatch_view(2, custom_id, SimpleNamespace(message=SimpleNamespace(id=555)))
    assert pressed == ["Add my ID", "My accounts"]


@pytest.mark.asyncio
async def test_the_buttons_and_the_words_of_the_picture_stay_when_the_post_is_edited(db, gift_cards):  # noqa: F811
    channel = announcing_channel(777, GUILD)
    responses = {2: OUTAGE}
    handler = make(db, responses=responses, guild_settings=[ukrainian_server(GUILD, 777)], channels={777: channel})
    await register(handler, GUILD, MEMBER, "1", "2")
    add_code(db, 1, "XMAS")
    await handler._process_pending_codes()

    (posted,) = channel.sent
    assert posted["embed"].title == "Новий подарунковий код"
    code_line, sentence = posted["embed"].description.split("\n")
    assert code_line.startswith("`XMAS`, закінчується <t:") and code_line.endswith(":R>")
    assert sentence == "Нагороду має **1 з 2 акаунтів**. Для 1 гра ще не відповіла, бот пробує далі."
    (picture,) = posted["files"]
    assert picture.description == "Результат коду XMAS: нагороду має 1 з 2 акаунтів"

    responses.clear()
    handler._auto_retry_after.clear()
    await handler._process_pending_codes()

    assert len(channel.sent) == 1
    edited = channel.posted.edit.await_args.kwargs
    assert edited["embed"].description.endswith(
        "\nНагорода вже на всіх акаунтах (**2**). Шукайте її в ігровій пошті."
    )
    assert [item.label for item in edited["view"].children] == ["Додати свій ID", "Мої акаунти", "Усі результати"]
    assert edited["attachments"][0].description == "Результат коду XMAS: нагороду мають 2 з 2 акаунтів"


@pytest.mark.asyncio
async def test_the_picture_waits_for_an_answer_only_while_the_bot_tries(db, gift_cards, monkeypatch):  # noqa: F811
    channel = announcing_channel(777, GUILD)
    handler = make(db, responses={2: OUTAGE}, guild_settings=[gift_server(GUILD, 777)], channels={777: channel})
    await register(handler, GUILD, MEMBER, "1", "2")
    add_code(db, 1, "XMAS")
    await handler._process_pending_codes()
    assert channel.sent[0]["embed"].description.endswith("has not answered for 1 yet, the bot keeps trying.")
    assert gift_cards[-1].final is False

    monkeypatch.setattr(handler, "MAX_AUTO_STUCK_SECONDS", 0.0)
    handler._auto_retry_after.clear()
    await handler._process_pending_codes()
    edited = channel.posted.edit.await_args.kwargs["embed"]
    assert edited.description.endswith("The game never answered for 1.")
    assert gift_cards[-1].final is True and gift_cards[-1].stats.counts["unanswered"] == 1


@pytest.mark.asyncio
async def test_a_legacy_channel_follows_the_languages_of_its_server(db, monkeypatch, gift_cards):  # noqa: F811
    monkeypatch.setattr("discord.TextChannel", Channel)
    ukrainian, nowhere = Channel(555, OTHER_GUILD), Channel(556, guild_id=None)
    settings = ukrainian_server(OTHER_GUILD, None)  # no gift-code channel of its own
    handler = make(
        db, guild_settings=[settings], auto_channels={555, 556}, channels={555: ukrainian, 556: nowhere}
    )
    await register(handler, GUILD, MEMBER, "1")
    add_code(db, 1, "XMAS")
    await handler._process_pending_codes()

    assert ukrainian.sent[0]["embed"].description.endswith(
        "\nНагороду вже має **1 акаунт**. Шукайте її в ігровій пошті."
    )
    # A channel with no server: English, and no page of a server to link to.
    assert nowhere.sent[0]["embed"].title == "New gift code"
    assert [item.label for item in nowhere.sent[0]["view"].children] == ["Add my ID", "My accounts"]


# ------------------------------------------------------------------- the texts


@pytest.mark.parametrize(
    "results, total, options, english, ukrainian",
    [
        ([GOT] * 41, 41, {},
         "**All 41 accounts** have the reward. Look in your in-game mail.",
         "Нагорода вже на всіх акаунтах (**41**). Шукайте її в ігровій пошті."),
        ([GOT] * 20 + [HAD] + [REFUSED] * 3, 24, {},
         "**21 of 24** accounts have the reward. Look in your in-game mail.",
         "Нагороду має **21 з 24 акаунтів**. Шукайте її в ігровій пошті."),
        ([HAD, HAD], 2, {}, "Every account already had it.", "Усі акаунти вже мали цю нагороду."),
        ([HAD, HAD, REFUSED], 3, {},
         "**2 of 3** accounts have the reward, nobody new this time.",
         "Нагороду мають **2 з 3 акаунтів**, нових цього разу немає."),
        ([REFUSED], 1, {}, "**0 of 1** account has the reward.", "Нагороду мають **0 з 1 акаунта**."),
        ([GOT, UNANSWERED], 2, {"final": False},
         "**1 of 2** accounts has the reward. The game has not answered for 1 yet, the bot keeps trying.",
         "Нагороду має **1 з 2 акаунтів**. Для 1 гра ще не відповіла, бот пробує далі."),
        ([UNANSWERED], 1, {"final": False},
         "The game has not answered yet, the bot keeps trying.", "Гра ще не відповіла, бот пробує далі."),
        ([GOT, UNANSWERED], 2, {},
         "**1 of 2** accounts has the reward. Look in your in-game mail. The game never answered for 1.",
         "Нагороду має **1 з 2 акаунтів**. Шукайте її в ігровій пошті. Для 1 гра так і не відповіла."),
        ([GOT, UNANSWERED], 2, {"expired": True},
         "**1 of 2** accounts has the reward. The code expired before the bot could try the others again.",
         "Нагороду має **1 з 2 акаунтів**. Термін дії коду минув, перш ніж бот устиг спробувати решту ще раз."),
        ([GOT, GOT, LIMIT], 3, {},
         "**2 of 3** accounts got it before its claim limit was reached.",
         "Нагороду отримали **2 з 3 акаунтів**, потім ліміт активацій вичерпано."),
        ([{"error_code": "GIFT_CODE_EXPIRED"}], 1, {},
         "No account got it before it expired.", "Жоден акаунт не отримав нагороду: термін дії коду минув."),
        ([], 0, {}, "No account of this server has codes on.", "На цьому сервері немає акаунтів з увімкненими кодами."),
    ],
)
def test_the_sentence_of_a_post_in_both_languages(results, total, options, english, ukrainian):
    handler = plain_handler()
    for locale, expected in ((None, english), (UK, ukrainian)):
        embed = handler._build_auto_redemption_embed("CODE", total, results, locale=locale, **options)
        assert embed.description == f"`CODE`\n{expected}"


def test_the_counts_come_with_the_final_sentence_and_never_call_silence_a_refusal():
    handler = plain_handler()
    results = [GOT, GOT, HAD, REFUSED, UNANSWERED, UNANSWERED]
    assert handler._build_auto_redemption_embed("CODE", 6, results, final=False).fields == []

    (field,) = handler._build_auto_redemption_embed("CODE", 6, results).fields
    assert (field.name, field.value) == ("Results", "Received: 2\nAlready had it: 1\nRejected: 1")
    (field,) = handler._build_auto_redemption_embed("CODE", 6, results, locale=UK).fields
    assert (field.name, field.value) == ("Результати", "Отримали: 2\nУже мали: 1\nГра відмовила: 1")
    assert result_counts([WRONG_ID]) == "Invalid ID: 1" and result_counts([WRONG_ID], UK) == "Неправильний ID: 1"
    assert result_counts([]) == ""
    # Nothing to count: no empty field, which Discord refuses.
    assert handler._build_auto_redemption_embed("CODE", 1, [UNANSWERED]).fields == []


def test_the_live_post_in_both_languages():
    handler = plain_handler()

    def live(results, total, locale=None, finish=1_800_000_000):
        return handler._build_auto_progress_embed(
            "CODE", total, results, finish=finish, locale=locale
        ).description.split("\n")[1]

    assert live([], 63) == "The bot is redeeming it for **63 accounts**, done by about <t:1800000000:t>."
    assert live([], 1, finish=None) == "The bot is redeeming it for **1 account**."
    assert live([], 63, UK) == "Бот активує його для **63 акаунтів**, закінчить приблизно о <t:1800000000:t>."
    assert live([], 21, UK, None) == "Бот активує його для **21 акаунта**."
    assert live([GOT] * 10, 63) == "**10 of 63** accounts done, the rest by about <t:1800000000:t>."
    assert live([GOT] * 10, 63, UK) == "Готово **10 з 63 акаунтів**, решта приблизно о <t:1800000000:t>."
    # All of this server's accounts are through, other servers' are not.
    assert live([GOT] * 58 + [REFUSED] * 5, 63) == "**58 of 63** accounts have the reward. Look in your in-game mail."
    assert live([GOT] * 53 + [UNANSWERED] * 6 + [REFUSED] * 4, 63) == (
        "**53 of 63** accounts have the reward. The game has not answered for 6 yet, the bot keeps trying."
    )


@pytest.mark.asyncio
async def test_a_server_whose_accounts_are_through_gets_its_final_sentence_once(db):  # noqa: F811
    channels = {777: announcing_channel(777, GUILD), 888: announcing_channel(888, OTHER_GUILD)}
    handler = make(db, guild_settings=[gift_server(GUILD, 777), gift_server(OTHER_GUILD, 888)], channels=channels)
    await register(handler, GUILD, MEMBER, "1")
    await register(handler, OTHER_GUILD, OTHER_MEMBER, "2", "3")
    targets = await handler._player_registry_service.get_auto_redeem_targets()
    settled = set()

    for results in ([{"player_id": "1", **GOT}], [{"player_id": "1", **GOT}, {"player_id": "2", **GOT}]):
        await handler._announce_auto_progress("LIVE", targets, results, settled=settled)

    (first,) = channels[777].sent
    assert first["embed"].description == "`LIVE`\n**1 account** has the reward. Look in your in-game mail."
    assert first["embed"].fields == [] and "files" not in first
    channels[777].posted.edit.assert_not_awaited()
    channels[888].posted.edit.assert_awaited_once()
    assert settled == {GUILD}


# ------------------------------------------------------ a server without accounts


def empty_server(db, *, settings=None, channel=None, responses=None):  # noqa: F811
    """A server with an account (1) and one with only a gift-code channel."""
    channel = channel or announcing_channel(999, NO_KINGDOM_GUILD)
    settings = settings or gift_server(NO_KINGDOM_GUILD, 999)
    handler = make(
        db, responses=responses, guild_settings=[gift_server(GUILD, 777), settings],
        channels={777: announcing_channel(777, GUILD), 999: channel},
    )
    return handler, channel, settings


@pytest.mark.asyncio
async def test_a_server_without_accounts_gets_the_code_and_the_way_to_it(db):  # noqa: F811
    handler, channel, settings = empty_server(db)
    await register(handler, GUILD, MEMBER, "1")
    add_code(db, 1, "XMAS")
    await handler._process_pending_codes()

    (post,) = channel.sent
    assert post["embed"].title == "New gift code"
    code_line, text = post["embed"].description.split("\n")
    assert code_line.startswith("`XMAS` · expires <t:")
    assert text == (
        "Nobody in this server gets codes from the bot yet. Add your Governor ID and this one "
        "comes to your in-game mail in a few minutes."
    )
    assert "files" not in post and post["embed"].image.url is None
    assert buttons(post["view"]) == [("Add my ID", "giftpanel:add", "primary")]
    assert settings.gift_quiet_codes == 1


@pytest.mark.asyncio
async def test_after_three_codes_a_channel_without_accounts_goes_quiet_until_it_has_one(db):  # noqa: F811
    handler, channel, settings = empty_server(db, settings=ukrainian_server(NO_KINGDOM_GUILD, 999))
    await register(handler, GUILD, MEMBER, "1")
    for number, code in enumerate(("ONE", "TWO", "THREE", "FOUR", "FIVE"), 1):
        add_code(db, number, code)
        await handler._process_pending_codes()

    texts = [post["embed"].description for post in channel.sent]
    assert [text.split("`")[1] for text in texts] == ["ONE", "TWO", "THREE"]
    last_word = "\nБот не публікуватиме тут нових кодів, доки хтось не додасть акаунт."
    assert [text.endswith(last_word) for text in texts] == [False, False, True]
    assert "На цьому сервері бот ще ні для кого не активує коди." in texts[0]
    assert settings.gift_quiet_codes == 3

    # Somebody added an account: the server hears of codes again, and the count starts anew.
    await register(handler, NO_KINGDOM_GUILD, OTHER_MEMBER, "2", kingdom=830)
    add_code(db, 6, "SIX")
    await handler._process_pending_codes()
    assert "Нагороду вже має **1 акаунт**" in channel.sent[-1]["embed"].description
    assert settings.gift_quiet_codes == 0


@pytest.mark.asyncio
async def test_one_post_for_a_code_through_retries_and_a_restart(db):  # noqa: F811
    channel = announcing_channel(999, NO_KINGDOM_GUILD)
    responses = {2: OUTAGE}
    # The real settings, so that the count is what a restarted process reads.
    GuildConfiguration.__table__.create(db.engine)
    stored = GuildConfigurationService(db_manager=db)
    await stored.update_for_guild(NO_KINGDOM_GUILD, gift_code_channel_id=999, translation_languages="uk")
    add_code(db, 1, "XMAS")

    for _ in range(2):
        handler, *_ = empty_server(db, channel=channel, responses=responses)
        handler._guild_configuration_service = GuildConfigurationService(db_manager=db)
        await register(handler, GUILD, MEMBER, "1", "2")
        await handler._process_pending_codes()
        assert pending_codes(db) == ["XMAS"]

    assert len(channel.sent) == 1
    channel.posted.edit.assert_not_awaited()
    (settings,) = await stored.list_all()
    assert settings.gift_quiet_codes == 1

    # The code ran out before everyone was asked: the invitation says so, like the summaries do.
    with Session(db.engine) as session, session.begin():
        session.get(GiftCode, 1).expires_at = datetime.now(UTC) - timedelta(minutes=1)
    await handler._process_pending_codes()
    assert channel.posted.edit.await_args.kwargs["embed"].description == (
        "`XMAS`\nТермін дії коду минув. Додайте свій ID правителя, і наступний бот активує для вас."
    )
    assert len(channel.sent) == 1


@pytest.mark.asyncio
async def test_a_used_up_code_is_not_announced_and_an_announced_one_says_so(db):  # noqa: F811
    handler, channel, _ = empty_server(db, responses={2: LIMIT})
    await register(handler, GUILD, MEMBER, "1", "2")
    add_code(db, 1, "DEAD")
    await handler._process_pending_codes()
    assert channel.sent == []

    # It worked while the run was going, then the limit was reached.
    add_code(db, 2, "SHORT")
    targets = await handler._player_registry_service.get_auto_redeem_targets()
    await handler._announce_auto_progress("SHORT", targets, [{"player_id": "1", **GOT}])
    assert len(channel.sent) == 1
    await handler._process_pending_codes()
    assert channel.posted.edit.await_args.kwargs["embed"].description == (
        "`SHORT`\nThe code is used up: its claim limit is reached. "
        "Add your Governor ID and the bot redeems the next one for you."
    )


@pytest.mark.asyncio
async def test_a_code_run_again_is_no_news_and_the_first_account_turns_the_post_into_a_summary(db, gift_cards):  # noqa: F811
    handler, channel, settings = empty_server(db)
    late = announcing_channel(888, OTHER_GUILD)
    await register(handler, GUILD, MEMBER, "1")
    # A code a member handed in: the upstream list does not have it.
    await handler._gift_code_service.add_submitted_gift_code("FOUND")
    await handler._process_pending_codes()
    assert len(channel.sent) == 1

    # Another server picks its channel now; then somebody follows the invitation.
    handler._guild_configuration_service.list_all.return_value.append(gift_server(OTHER_GUILD, 888))
    handler._bot.get_channel = {999: channel, 888: late, 777: announcing_channel(777, GUILD)}.get
    await register(handler, NO_KINGDOM_GUILD, OTHER_MEMBER, "2", kingdom=830)
    assert await handler._catch_up_new_accounts() == 1
    await handler._process_pending_codes()

    assert handler._gift_code_service.calls == [(1, "FOUND"), (2, "FOUND")]
    assert late.sent == [] and len(channel.sent) == 1
    assert "**1 account** has the reward." in channel.posted.edit.await_args.kwargs["embed"].description
    assert settings.gift_quiet_codes == 0

    # Once the game refuses it, new accounts do not ask about it again.
    await handler._gift_code_service.mark_gift_code_rejected("FOUND")
    assert await handler._catch_up_new_accounts() == 0


@pytest.mark.asyncio
async def test_a_channel_the_bot_may_not_post_in_is_not_counted_and_stops_nobody(db):  # noqa: F811
    closed = Channel(999, NO_KINGDOM_GUILD)
    closed.send = AsyncMock(side_effect=discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "no"))
    handler, _, settings = empty_server(db, channel=closed)
    open_channel, silent = announcing_channel(888, OTHER_GUILD), gift_server(OTHER_GUILD, 888)
    handler._guild_configuration_service.list_all.return_value.append(silent)
    handler._bot.get_channel = {999: closed, 888: open_channel}.get
    await register(handler, GUILD, MEMBER, "1")
    add_code(db, 1, "XMAS")
    await handler._process_pending_codes()

    closed.send.assert_awaited_once()
    assert not hasattr(settings, "gift_quiet_codes")
    assert len(open_channel.sent) == 1 and pending_codes(db) == []


@pytest.mark.asyncio
async def test_a_server_with_its_codes_switched_off_is_not_invited(db):  # noqa: F811
    handler, channel, _ = empty_server(db)
    await register(handler, GUILD, MEMBER, "1")
    await register(handler, NO_KINGDOM_GUILD, OTHER_MEMBER, "2", kingdom=830)
    await handler._player_registry_service.set_players_enabled(["2"], False)
    add_code(db, 1, "XMAS")
    await handler._process_pending_codes()
    assert channel.sent == []


@pytest.mark.asyncio
async def test_a_new_code_is_announced_while_the_whole_list_is_empty(db):  # noqa: F811
    handler, channel, _ = empty_server(db)
    add_code(db, 1, "XMAS")
    await handler._process_pending_codes()
    assert pending_codes(db) == [] and len(channel.sent) == 1


@pytest.mark.asyncio
async def test_a_live_post_of_accounts_that_were_removed_is_closed(db):  # noqa: F811
    # The server had an account when the run began, so its post is no invitation.
    handler, channel, settings = empty_server(db, responses={1: OUTAGE})
    await register(handler, GUILD, MEMBER, "1")
    await register(handler, NO_KINGDOM_GUILD, OTHER_MEMBER, "2", kingdom=830)
    targets = await handler._player_registry_service.get_auto_redeem_targets()
    await handler._announce_auto_progress("LIVE", targets, [])
    await handler._announce_auto_redemption(
        "LIVE", [{"player_id": "1", **GOT}], players=[target for target in targets if target.player_id == "1"]
    )
    assert len(channel.sent) == 1
    assert channel.posted.edit.await_args.kwargs["embed"].description == (
        "`LIVE`\nNo account of this server has codes on."
    )


# --------------------------------------------------------- the refused accounts


@pytest.mark.asyncio
async def test_the_notice_about_refused_accounts_in_ukrainian(db):  # noqa: F811
    channel = Channel(777, GUILD)
    handler = make(
        db,
        guild_settings=[ukrainian_server(GUILD, 777), ukrainian_server(OTHER_GUILD, None)],
        channels={777: channel},
    )
    dms = {OTHER_MEMBER: SimpleNamespace(send=AsyncMock())}
    handler._bot.get_user = dms.get
    failing = [
        FailingPlayer("1", "ShadowKnight", 5, "INVALID_PLAYER_ID"),
        FailingPlayer("2", "Мавка", 3, "KINGDOM_MISMATCH"),
        FailingPlayer("3", None, 3, "KINGDOM_MISMATCH"),
    ]
    await handler._notify_disabled_accounts(
        failing, {"1": GUILD, "2": GUILD, "3": OTHER_GUILD}, {"1": MEMBER, "3": OTHER_MEMBER}
    )

    (notice,) = channel.sent
    assert notice["content"] == f"<@{MEMBER}>"
    assert notice["embed"].title == "2 акаунти більше не отримують подарункові коди"
    assert notice["embed"].description == (
        "На останніх кодах гра їм відмовила: ID правителя неправильний або гравець змінив королівство.\n\n"
        f"ShadowKnight (`1`): ID не знайдено, <@{MEMBER}>\nМавка (`2`): інше королівство\n\n"
        "У розділі **Мої акаунти** вилучіть неправильний ID і додайте правильний або знову увімкніть коди. "
        "Менеджер може зробити це в `/giftadmin roster`."
    )
    assert buttons(notice["view"]) == [("Мої акаунти", "giftpanel:mine", "secondary")]
    # Their server has no gift-code channel: a private message, in that server's language.
    sent = dms[OTHER_MEMBER].send.await_args.kwargs
    assert sent["embed"].title == "1 акаунт більше не отримує подарункові коди"
    assert [item.label for item in sent["view"].children] == ["Мої акаунти"]


@pytest.mark.asyncio
async def test_the_pings_of_a_large_notice_fit_one_message(db):  # noqa: F811
    channel = Channel(777, GUILD)
    handler = make(db, guild_settings=[gift_server(GUILD, 777)], channels={777: channel})
    handler._bot.get_user = lambda _: None
    handler._bot.fetch_user = AsyncMock(side_effect=ValueError)
    failing = [FailingPlayer(str(number), "x" * 60, 3, "KINGDOM_MISMATCH") for number in range(200)]
    owners = {str(number): 10**17 + number for number in range(200)}
    await handler._notify_disabled_accounts(failing, dict.fromkeys(owners, GUILD), owners)

    (notice,) = channel.sent
    assert len(notice["content"]) <= 2000 and notice["content"].endswith("more")
    assert len(notice["embed"].description) <= 4096


# ------------------------------------------------------------- entering a code


@pytest.mark.parametrize(
    "error, english, ukrainian",
    [
        ("GIFT_CODE_NOT_FOUND",
         "The game does not know `XMAS`. Check the spelling and send it again.",
         "Гра не знає коду `XMAS`. Перевірте написання й надішліть ще раз."),
        ("GIFT_CODE_EXPIRED", "`XMAS` has expired.", "Термін дії `XMAS` минув."),
        ("GIFT_CODE_CLAIM_LIMIT_REACHED",
         "`XMAS` is used up: its claim limit is reached.",
         "`XMAS` вичерпано: досягнуто ліміту активацій."),
        # Something new, or an older worker that does not say.
        (None, "The game does not accept `XMAS`.", "Гра не приймає `XMAS`."),
    ],
)
def test_each_refusal_of_a_code_has_its_own_sentence(error, english, ukrainian):
    embed = GiftCodeHandler._rejected_embed("XMAS", error)
    assert (embed.title, embed.description) == ("The code does not work", english)
    embed = GiftCodeHandler._rejected_embed("XMAS", error, UK)
    assert (embed.title, embed.description) == ("Код не діє", ukrainian)


@pytest.mark.asyncio
async def test_a_ukrainian_member_never_reads_the_games_english(db):  # noqa: F811
    handler = make(db, responses={1: MISMATCH, 2: MISMATCH})
    await register(handler, GUILD, MANAGER, "1", "2")
    member = interaction(MEMBER)
    member.locale = discord.Locale.ukrainian
    await handler._handle_enter_code(member, "XMAS")

    (reply,) = member.followup.sent
    assert reply["ephemeral"] is True
    assert reply["embed"].title == "Незрозуміло, чи діє код"
    assert reply["embed"].description == (
        "Бот спробував `XMAS` на кількох акаунтах, і гра відмовила кожному. Спробуйте його на своєму акаунті."
    )
    assert [item.label for item in reply["view"].children] == ["Активувати самостійно"]
    # What the worker answers the bot: a reason, no sentence.
    handler._gift_code_service.responses[1] = LIMIT
    assert await handler.check_new_code("NEXT", guild_id=GUILD, requester_id=MEMBER) == {
        "status": "rejected", "errorCode": "GIFT_CODE_CLAIM_LIMIT_REACHED",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(("locale", "title", "own", "everyone"), [
    (discord.Locale.american_english, "The code works, thank you",
     "Your account already has the reward from `XMAS`. The other accounts are next, the result will be in <#777>.",
     "The bot is redeeming `NEXT` for all accounts now, the result will be in <#777>."),
    (discord.Locale.ukrainian, "Код діє, дякуємо",
     "Ваш акаунт уже отримав нагороду за `XMAS`. Решта акаунтів на черзі, результат буде в <#777>.",
     "Бот уже активує `NEXT` для всіх акаунтів, результат буде в <#777>."),
])
async def test_who_sent_a_working_code_reads_of_their_reward_and_where_the_result_will_be(
    db, locale, title, own, everyone  # noqa: F811
):
    handler = make(db, guild_settings=[gift_server(GUILD, 777)])
    await register(handler, GUILD, MEMBER, "1")
    await register(handler, GUILD, MANAGER, "2")
    # Somebody without an account is not told that they have the reward, whoever they are.
    for user_id, code, text in ((MEMBER, "XMAS", own), (OTHER_MEMBER, "NEXT", everyone), (OPERATOR, "NEXT", everyone)):
        with Session(db.engine) as session, session.begin():
            session.query(GiftCode).delete()
        action = interaction(user_id)
        action.locale = locale
        await handler._handle_enter_code(action, code)
        (reply,) = action.followup.sent
        assert (reply["embed"].title, reply["embed"].description) == (title, text)


@pytest.mark.asyncio
async def test_the_only_account_there_is_has_no_others_after_it_and_no_result_to_wait_for(db):  # noqa: F811
    handler = make(db, guild_settings=[gift_server(GUILD, 777)])
    await register(handler, GUILD, MEMBER, "1")

    async def entered(code):
        action = interaction(MEMBER)
        await handler._handle_enter_code(action, code)
        handler._submit_cooldowns.clear()
        return action.followup.sent[0]["embed"].description

    assert await entered("XMAS") == "Your account already has the reward from `XMAS`."
    # Another server's account is next: this server's channel gets no result of it.
    await register(handler, OTHER_GUILD, OTHER_MEMBER, "2")
    assert await entered("NEXT") == "Your account already has the reward from `NEXT`. The other accounts are next."


@pytest.mark.asyncio
async def test_a_member_over_the_hourly_limit_is_told_when_to_come_back():
    handler = plain_handler()
    handler.SUBMIT_USER_COOLDOWN_SECONDS = 0
    now = time.monotonic()
    handler._submit_times = [(now - 3600 + 12 * 60 - 5, MEMBER, GUILD)] + [(now, MEMBER, GUILD)] * 4
    assert handler._claim_submit_slot(MEMBER, GUILD).endswith("Try again in 12 minutes.")
    assert handler._claim_submit_slot(MEMBER, GUILD, UK).endswith("Спробуйте ще раз за 12 хвилин.")


@pytest.mark.asyncio
async def test_what_a_manager_is_told_about_a_code_run_again(db):  # noqa: F811
    handler = make(db, guild_settings=[gift_server(GUILD, 777)])

    async def text(rerun, **options):
        return (await handler._rerun_embed(rerun, "XMAS", GUILD, **{"everyone": False, **options})).description

    queued = CodeRerun(RERUN_QUEUED, missing=8, total=63, run_seconds=240)
    assert await text(queued) == (
        "8 of 63 accounts do not have `XMAS` yet. The bot is redeeming it for them, about 4 minutes. "
        "The result will be in <#777>."
    )
    assert await text(queued, locale=UK) == (
        "8 з 63 акаунтів ще не мають `XMAS`. Бот активує його для них, це приблизно 4 хвилини. "
        "Результат буде в <#777>."
    )
    one = CodeRerun(RERUN_QUEUED, missing=1, total=21, run_seconds=30)
    assert (await text(one, locale=UK)).startswith(
        "1 з 21 акаунта ще не має `XMAS`. Бот активує його для цього акаунта, це приблизно 1 хвилина. "
    )
    expired = CodeRerun(RERUN_EXPIRED, missing=8, total=63)
    assert await text(expired) == "8 of 63 accounts did not get `XMAS`."
    assert await text(expired, locale=UK, everyone=True) == (
        "8 з 63 акаунтів усіх серверів не отримали `XMAS`."
    )
    everyone_has = CodeRerun(RERUN_NOT_NEEDED, missing=0, total=63)
    assert await text(everyone_has, everyone=True) == "All 63 accounts of all servers with codes on have `XMAS`."
    nobody = CodeRerun(RERUN_NOT_NEEDED, missing=0, total=0)
    assert (await text(nobody)).startswith("No account of this server has codes on. ")
    assert (await text(nobody, everyone=True)).startswith("No account has codes on. ")
    assert (await text(nobody, locale=UK, everyone=True)).startswith("Жоден акаунт не має увімкнених кодів. ")


# ------------------------------------------------------------ suggested codes


@pytest.mark.asyncio
async def test_the_code_field_suggests_the_codes_that_still_work(db):  # noqa: F811
    handler = make(db)
    add_code(db, 1, "SPRING")
    add_code(db, 2, "OLD", expires_in_days=-1)
    add_code(db, 3, "REFUSED", status="rejected")
    add_code(db, 4, "KINGSHOTXMAS", status="completed")

    async def suggested(typed):
        return [(choice.name, choice.value) for choice in await handler._suggest_codes(typed)]

    assert await suggested("") == [("KINGSHOTXMAS", "KINGSHOTXMAS"), ("SPRING", "SPRING")]
    assert await suggested(" xmas") == [("KINGSHOTXMAS", "KINGSHOTXMAS")]
    assert await suggested("NEWCODE") == []

    many = [SimpleNamespace(code=f"CODE{number}", expires_at=None) for number in range(50)]
    handler._gift_code_service.get_recent_gift_codes = AsyncMock(return_value=many)
    assert len(await handler._suggest_codes("")) == 25  # Discord takes no more


@pytest.mark.asyncio
async def test_a_slow_or_broken_database_only_costs_the_suggestions(db):  # noqa: F811
    handler = make(db)
    handler.SUGGEST_CODES_SECONDS = 0.01
    handler._gift_code_service.get_recent_gift_codes = lambda limit: asyncio.sleep(5)
    assert await handler._suggest_codes("") == []
    handler._gift_code_service.get_recent_gift_codes = AsyncMock(side_effect=RuntimeError("down"))
    assert await handler._suggest_codes("") == []


@pytest.mark.asyncio
async def test_the_redeem_command_has_the_suggestions_and_takes_any_text(db):  # noqa: F811
    handler = make(db)
    handler._bot.tree = discord.app_commands.CommandTree(discord.Client(intents=discord.Intents.none()))
    handler.register_commands()
    redeem = handler._bot.tree.get_command("giftadmin").get_command("redeem")
    (parameter,) = redeem.parameters
    assert parameter.autocomplete is True and parameter.choices == []
