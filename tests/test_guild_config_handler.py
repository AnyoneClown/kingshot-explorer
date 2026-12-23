"""The settings panel and its News & notices panel: messages made of components (LayoutView)."""

import asyncio
from types import SimpleNamespace

import discord
import pytest

from handlers.guild_config_handler import GuildConfigHandler, GuildConfigView, NewsView, _service_message
from handlers.ui import site_url

ENGLISH, UKRAINIAN = discord.Locale.american_english, discord.Locale.ukrainian


def text_of(view) -> str:
    """All the text of a panel, from what would be sent to Discord."""
    found = []

    def walk(component):
        if component["type"] == discord.ComponentType.text_display.value:
            found.append(component["content"])
        for child in component.get("components") or ():
            walk(child)

    for component in view.to_components():
        walk(component)
    return "\n".join(found)


def block(view, name) -> list[str]:
    """The lines of one setting: the text that starts with its name in bold."""
    texts = [item.content.splitlines() for item in view.walk_children() if isinstance(item, discord.ui.TextDisplay)]
    return next(lines for lines in texts if lines[0] == f"**{name}**")


def buttons(view) -> list[str]:
    return [item.label for item in view.walk_children() if isinstance(item, discord.ui.Button)]


class FakeGuildConfigService:
    def __init__(self, initial_use_random_replies=False):
        self.guild_config = SimpleNamespace(
            guild_id=999,
            use_random_replies=initial_use_random_replies,
        )
        self.random_reply_updates = []

    async def get_or_create_guild_configuration(self, guild_id):
        assert guild_id == 999
        return self.guild_config

    async def get_or_create_for_guild(self, guild_id):
        return await self.get_or_create_guild_configuration(guild_id)

    async def set_use_random_replies(self, guild_id, use_random_replies):
        assert guild_id == 999
        self.random_reply_updates.append(use_random_replies)
        self.guild_config.use_random_replies = use_random_replies
        return self.guild_config

    async def set_use_random_replies_for_guild(self, guild_id, use_random_replies):
        return await self.set_use_random_replies(guild_id, use_random_replies)


class FakeResponse:
    def __init__(self):
        self.sent_message = None
        self.sent_embed = None
        self.sent_view = None
        self.deferred = None

    async def send_message(self, content=None, *, embed=None, view=None, ephemeral=False):
        self.sent_message = (content, ephemeral)
        self.sent_embed = embed
        self.sent_view = view

    async def defer(self, *, ephemeral=False, thinking=False):
        self.deferred = (ephemeral, thinking)

    def is_done(self):
        return self.deferred is not None or self.sent_message is not None


class FakeInteraction:
    def __init__(self, user_id, guild=None):
        self.user = SimpleNamespace(id=user_id)
        self.guild = guild
        self.response = FakeResponse()
        self.shown = None

    # Only a view: Discord refuses an embed or text beside components of this kind.
    async def edit_original_response(self, *, view):
        self.shown = text_of(view)
        return PanelMessage()


class PanelMessage:
    """The message of a panel, as far as redrawing it goes."""

    def __init__(self):
        self.edits = []

    async def edit(self, *, view):
        self.edits.append(text_of(view))


async def _create_view(service=None):
    return GuildConfigView(guild_id=999, author_id=111, guild_config_service=service or FakeGuildConfigService())


def test_toggle_random_replies_button_updates_config_and_message():
    service = FakeGuildConfigService(initial_use_random_replies=False)
    interaction = FakeInteraction(user_id=111)

    async def run_test():
        view = await _create_view(service)
        await view.build()
        assert view.toggle_random_replies_button.label == "Turn on"
        assert block(view, "AI replies")[1:] == ["Off. The bot ignores mentions."]
        await view.toggle_random_replies_button.callback(interaction)
        assert view.toggle_random_replies_button.label == "Turn off"
        return block(view, "AI replies")

    lines = asyncio.run(run_test())

    assert service.random_reply_updates == [True]
    assert interaction.response.deferred == (False, False)
    assert lines[1:] == ["On. The bot answers mentions and sometimes joins the chat.", "-# Saved."]
    assert "On. The bot answers mentions" in interaction.shown


def test_interaction_check_rejects_other_users():
    interaction = FakeInteraction(user_id=222)

    async def run_test():
        view = await _create_view(FakeGuildConfigService())
        return await view.interaction_check(interaction)

    allowed = asyncio.run(run_test())

    assert allowed is False
    assert interaction.response.sent_message == ("Only the person who opened this panel can use its buttons.", True)


def test_configure_rejects_members_without_manage_server():
    handler = GuildConfigHandler(
        bot=SimpleNamespace(),
        guild_config_service=FakeGuildConfigService(),
        admin_user_ids={111},
    )
    interaction = FakeInteraction(
        user_id=222,
        guild=SimpleNamespace(id=999, name="Test Guild"),
    )
    interaction.user.guild_permissions = SimpleNamespace(administrator=False, manage_guild=False)

    asyncio.run(handler._handle_configure(interaction))

    assert interaction.response.sent_message == (None, True)
    assert interaction.response.sent_embed.title == "Not allowed"
    assert interaction.response.deferred is None


def test_configure_allows_server_managers():
    handler = GuildConfigHandler(
        bot=SimpleNamespace(),
        guild_config_service=FakeGuildConfigService(),
        admin_user_ids={111},
    )
    interaction = FakeInteraction(
        user_id=222,
        guild=SimpleNamespace(id=999, name="Test Guild"),
    )
    interaction.user.guild_permissions = SimpleNamespace(administrator=False, manage_guild=True)

    asyncio.run(handler._handle_configure(interaction))

    assert interaction.response.deferred == (True, True)
    assert interaction.shown.startswith("## Server settings\n")


def test_configure_allows_env_admin_without_server_admin_permission():
    handler = GuildConfigHandler(
        bot=SimpleNamespace(),
        guild_config_service=FakeGuildConfigService(),
        admin_user_ids={111},
    )
    interaction = FakeInteraction(
        user_id=111,
        guild=SimpleNamespace(id=999, name="Test Guild"),
    )
    interaction.user.guild_permissions = SimpleNamespace(administrator=False)

    asyncio.run(handler._handle_configure(interaction))

    assert interaction.response.deferred == (True, True)
    assert interaction.shown.startswith("## Server settings\n")


class FakeRole:
    def __init__(self, role_id, *, default=False, managed=False):
        self.id = role_id
        self.managed = managed
        self._default = default

    def is_default(self):
        return self._default


def _select_interaction(user_id, *, manage_guild):
    interaction = FakeInteraction(user_id=user_id)
    interaction.user.guild_permissions = SimpleNamespace(administrator=False, manage_guild=manage_guild)
    interaction.followup = SimpleNamespace(send=None)
    return interaction


class UpdatingGuildConfigService(FakeGuildConfigService):
    def __init__(self):
        super().__init__()
        self.guild_config.manager_role_id = None
        self.guild_config.gift_code_channel_id = None
        self.guild_config.alliance_report_channel_id = None
        self.updates = []

    async def update_for_guild(self, guild_id, **changes):
        self.updates.append(changes)
        for name, value in changes.items():
            setattr(self.guild_config, name, value)
        return self.guild_config


def test_manager_role_select_requires_manage_server():
    service = UpdatingGuildConfigService()
    interaction = _select_interaction(111, manage_guild=False)

    async def run_test():
        view = await _create_view(service)
        view.manager_role_select._values = [FakeRole(5)]
        await view.manager_role_select.callback(interaction)

    asyncio.run(run_test())

    assert service.updates == []
    assert interaction.response.sent_embed.title == "Not allowed"


def test_manager_role_select_saves_role_and_rejects_everyone():
    service = UpdatingGuildConfigService()

    async def run_test(role):
        interaction = _select_interaction(111, manage_guild=True)
        view = await _create_view(service)
        view.manager_role_select._values = [role]
        await view.manager_role_select.callback(interaction)
        return interaction

    refused = asyncio.run(run_test(FakeRole(1, default=True)))
    assert service.updates == [] and "⚠️ Pick a regular role" in refused.shown
    interaction = asyncio.run(run_test(FakeRole(5)))
    assert service.updates == [{"manager_role_id": 5}]
    assert "allow them in Server Settings → Integrations" in interaction.shown


# ------------------------------------------------------------ event calendar


class CalendarConfigService(FakeGuildConfigService):
    """Also stores the settings changed through ``update_for_guild``."""

    def __init__(self, **values):
        super().__init__()
        self.updates = []
        for name, value in values.items():
            setattr(self.guild_config, name, value)

    async def update_for_guild(self, guild_id, **changes):
        assert guild_id == 999
        self.updates.append(changes)
        for name, value in changes.items():
            setattr(self.guild_config, name, value)
        return self.guild_config


class FakeCalendar:
    def __init__(self, verify_error=None, post_result=(True, "Posted today's calendar in <#555>.")):
        self.verify_error = verify_error
        self.post_result = post_result
        self.verified = []
        self.posted = []

    async def verify_kingdom(self, kingdom):
        self.verified.append(kingdom)
        if self.verify_error is not None:
            raise self.verify_error

    async def post_now(self, guild_id):
        self.posted.append(guild_id)
        return self.post_result


class ModalInteraction(FakeInteraction):
    def __init__(self, user_id=111):
        super().__init__(user_id, guild=SimpleNamespace(id=999))
        self.guild_id = 999
        self.user.guild_permissions = SimpleNamespace(administrator=False, manage_guild=True)
        self.followups = []
        self.modal = None
        self.response.send_modal = self._send_modal
        self.followup = SimpleNamespace(send=self._followup)

    async def _send_modal(self, modal):
        self.modal = modal

    async def _followup(self, content=None, **kwargs):
        self.followups.append((content, kwargs))


def _calendar_view(service, calendar=None):
    return GuildConfigView(
        guild_id=999,
        author_id=111,
        guild_config_service=service,
        calendar=calendar,
    )


FULL = {
    "kingdom_id": 795, "gift_code_channel_id": 444, "calendar_channel_id": 555, "manager_role_id": 5,
    "time_zone": "America/Argentina/ComodRivadavia", "translation_languages": "en,uk,ko",
    "update_news_channel_id": 666, "alliance_notice_aid": 7, "alliance_notice_channel_id": 777,
    "alliance_notice_name": "[FKA] Fearless Knights of the Ancient Kingdom", "kvk_post_channel_id": 888,
}


def _guild(*channel_ids, closed=(), roles=(5,)):
    """A server with these text channels; the bot may only read the ``closed`` ones."""
    channels = {
        channel_id: SimpleNamespace(
            id=channel_id, type=discord.ChannelType.text, mention=f"<#{channel_id}>",
            permissions_for=lambda me, closed=channel_id in closed: (
                discord.Permissions(view_channel=True) if closed else discord.Permissions.all()
            ),
        )
        for channel_id in channel_ids
    }
    return SimpleNamespace(
        get_channel=channels.get, get_role=lambda role_id: object() if role_id in roles else None, me=object(),
        system_channel=None, text_channels=[],
    )


class Pings:
    def __init__(self, settings):
        self.settings = settings

    async def get(self, guild_id):
        assert guild_id == 999
        return self.settings


def _check_limits(view):
    """What Discord accepts in one message made of components."""
    sent = view.to_components()

    def flat(components):
        for component in components:
            yield component
            yield from flat(component.get("components") or ())
            if "accessory" in component:
                yield component["accessory"]

    parts = list(flat(sent))
    assert len(parts) == view.total_children_count <= 40
    assert sum(len(part.get("content", "")) for part in parts) <= 4000
    ids = [part["custom_id"] for part in parts if "custom_id" in part]
    assert len(ids) == len(set(ids))
    for part in parts:
        assert len(part.get("label") or "") <= 80 and len(part.get("placeholder") or "") <= 150
        if part["type"] == discord.ComponentType.select.value:
            assert 1 <= len(part["options"]) <= 25
    return len(parts)


@pytest.mark.parametrize("locale", [ENGLISH, UKRAINIAN], ids=str)
def test_both_panels_fit_in_a_message_for_a_new_server_a_full_one_and_one_with_everything_broken(locale):
    async def run_test():
        gift = SimpleNamespace(post_panel=None, look_up_alliances=None)
        gift.post_panel = lambda channel: None
        full = _guild(444, 555, 666, 777, 888)
        broken = _guild(444, 555, 666, 777, 888, closed=(444, 555, 666, 777, 888), roles=())
        counts = []
        for guild, values in ((full, {}), (full, FULL), (broken, FULL)):
            view = GuildConfigView(
                guild_id=999, author_id=111, guild_config_service=CalendarConfigService(**values), gift=gift, guild=guild,
                calendar=SimpleNamespace(ping_service=Pings(SimpleNamespace(enabled=True, channel_id=555))), locale=locale,
            )
            # A change just made says one thing more under its setting.
            for key in ("kingdom", "gift", "calendar", "news", "translation", "time_zone", "ai", "role"):
                view._saved(key, "x" * 120)
            await view.build()
            news = NewsView(view)
            news._alliances = [
                {"aid": str(aid), "abbr": "ABC", "name": "N" * 120, "member_count": 100} for aid in range(1, 40)
            ]
            await news.build()
            counts += [_check_limits(view), _check_limits(news)]
        return counts

    counts = asyncio.run(run_test())
    # The post button appears once there is a gift-code channel: a row and a button.
    assert counts[0] + 2 == counts[2] == counts[4]


def test_a_new_server_is_led_through_the_first_three_settings():
    async def run_test(**values):
        view = _calendar_view(CalendarConfigService(**values))
        await view.build()
        steps = [block(view, name)[1:] for name in ("Kingdom", "Gift codes", "Daily event calendar")]
        return steps, view.kingdom_button

    steps, kingdom = asyncio.run(run_test())
    assert steps == [
        ["Start here: the calendar, KvK and the list of alliances need it."],
        ["The channel for new codes and their results."],
        ["The day's events, every day at 08:00 UTC."],
    ]
    assert (kingdom.label, kingdom.style) == ("Set", discord.ButtonStyle.primary)

    steps, kingdom = asyncio.run(run_test(kingdom_id=795))
    assert steps[:2] == [["795"], ["Next: pick the channel for new codes and their results."]]
    assert (kingdom.label, kingdom.style) == ("Change", discord.ButtonStyle.secondary)

    steps, _ = asyncio.run(run_test(kingdom_id=795, gift_code_channel_id=444))
    # The menu under the name shows the channel, so the text does not repeat it.
    assert steps[1:] == [[], ["Next: pick its channel. It is posted every day at 08:00 UTC."]]

    # A calendar channel without a kingdom is saved but not posted yet.
    steps, _ = asyncio.run(run_test(calendar_channel_id=555))
    assert steps[2] == ["Not posted yet: set the kingdom first."]


def test_a_finished_setup_reads_as_plain_settings():
    async def run_test():
        view = _calendar_view(
            CalendarConfigService(
                kingdom_id=795, gift_code_channel_id=444, calendar_channel_id=555, time_zone="Europe/Kyiv",
                translation_languages="uk,en", manager_role_id=5,
            )
        )
        await view.build()
        return view, text_of(view)

    view, text = asyncio.run(run_test())
    assert text.splitlines() == [
        "## Server settings",
        "**Kingdom**",
        "795",
        "**Gift codes**",
        "**Daily event calendar**",
        "Posted every day at 08:00 UTC.",
        "**News & notices**",
        "Bot news: the server's general channel",
        "Alliance notices: off",
        "KvK news: off",
        # Event pings have no control here, so the settings say where they are.
        "**Event pings**",
        "Set them up in `/reminders`.",
        "**Chat translation**",
        "Each message is translated into the other language.",
        "**Time zone**",
        "Europe/Kyiv, for reminders",
        "**AI replies**",
        "Off. The bot ignores mentions.",
        "**Manager role**",
    ]
    # Without a gift handler there is no button that posts its panel.
    assert buttons(view) == ["Change", "Change", "Change", "Turn on", "Settings on the site"]
    (link,) = [item for item in view.walk_children() if getattr(item, "url", None)]
    assert link.url == site_url("/s/999/settings")


def test_the_panel_is_in_the_managers_language():
    async def run_test():
        view = GuildConfigView(
            guild_id=999, author_id=111, guild_config_service=CalendarConfigService(kingdom_id=795), locale=UKRAINIAN
        )
        await view.build()
        return view, text_of(view)

    view, text = asyncio.run(run_test())
    assert text.startswith("## Налаштування сервера\n**Королівство**\n795")
    assert "Далі: оберіть канал для нових кодів і їхніх результатів." in text
    assert buttons(view) == ["Змінити", "Змінити", "Змінити", "Увімкнути", "Налаштування на сайті"]


def test_settings_say_whether_event_pings_are_on_and_in_which_channel():
    def line(settings, locale=None):
        async def run_test():
            view = _calendar_view(CalendarConfigService(), SimpleNamespace(ping_service=Pings(settings)))
            view.locale = locale
            await view.build()
            return block(view, "Сповіщення про події" if locale else "Event pings")[1:]

        return asyncio.run(run_test())

    on = SimpleNamespace(enabled=True, channel_id=777)
    assert line(on) == ["On, in <#777>. Change them in `/reminders`."]
    assert line(SimpleNamespace(enabled=False, channel_id=777)) == ["Off. Set them up in `/reminders`."]
    # Never set up reads as off.
    assert line(None) == ["Off. Set them up in `/reminders`."]
    assert line(on, "uk") == ["Увімкнено, у <#777>. Змінити: `/reminders`."]


def test_a_channel_or_role_that_is_gone_or_closed_is_said_under_its_setting():
    async def run_test():
        values = {**FULL, "calendar_channel_id": 1, "alliance_notice_channel_id": 2, "kvk_post_channel_id": 3}
        view = GuildConfigView(
            guild_id=999, author_id=111, guild_config_service=CalendarConfigService(**values),
            guild=_guild(444, 666, closed=(444,), roles=()),
        )
        await view.build()
        return view

    view = asyncio.run(run_test())
    assert block(view, "Gift codes")[1:] == [
        "⚠️ I can't post in <#444>: I need View Channel, Send Messages and Embed Links there."
    ]
    # Not "posted every day" about a channel that is gone.
    assert block(view, "Daily event calendar")[1:] == ["⚠️ The channel was deleted. Pick another one."]
    assert block(view, "News & notices")[-2:] == [
        "⚠️ Alliance notices. The channel was deleted. Pick another one.",
        "⚠️ KvK news. The channel was deleted. Pick another one.",
    ]
    assert block(view, "Manager role")[1:] == ["⚠️ The role was deleted. Pick another one."]
    assert view.calendar_channel_select.default_values == [] and view.manager_role_select.default_values == []


def test_what_was_said_about_a_change_is_gone_on_the_next_one():
    service = CalendarConfigService(kingdom_id=795)

    async def run_test():
        view = _calendar_view(service)
        view.message = PanelMessage()
        await view.apply_time_zone(ModalInteraction(), "Europe/Kyiv")
        view.message = PanelMessage()
        first = block(view, "Time zone")
        await view.redraw()
        return first, block(view, "Time zone"), view.message.edits

    first, second, edits = asyncio.run(run_test())
    assert first[2].startswith("-# Saved. It is ") and second == ["**Time zone**", "Europe/Kyiv, for reminders"]
    assert len(edits) == 1


def test_an_expired_panel_disables_every_control_but_the_link():
    async def run_test():
        view = _panel_view(CalendarConfigService(**FULL), FakeGiftHandler())
        await view.build()
        view.message = PanelMessage()
        await view.on_timeout()
        return view, [item for item in view.walk_children() if hasattr(item, "disabled")]

    view, controls = asyncio.run(run_test())
    assert len(controls) == 10 and len(view.message.edits) == 1
    assert [item.label for item in controls if not item.disabled] == ["Settings on the site"]


def test_a_failed_press_is_answered_and_the_panel_stays_usable():
    async def run_test():
        view = await _create_view()
        interaction = ModalInteraction()
        await view.on_error(interaction, RuntimeError("down"), view.kingdom_button)
        return interaction

    interaction = asyncio.run(run_test())
    assert interaction.response.sent_message is not None and interaction.response.sent_message[1] is True


def test_picking_a_calendar_channel_without_a_kingdom_asks_for_the_kingdom():
    service = CalendarConfigService()
    calendar = FakeCalendar()
    interaction = ModalInteraction()

    async def run_test():
        view = _calendar_view(service, calendar)
        await view.build()
        view.calendar_channel_select._values = [SimpleNamespace(id=555)]
        await view.calendar_channel_select.callback(interaction)
        assert interaction.modal is not None and service.updates == []

        interaction.modal.kingdom._value = " 795 "
        submit = ModalInteraction()
        await interaction.modal.on_submit(submit)
        return submit

    submit = asyncio.run(run_test())

    assert calendar.verified == [795]
    assert service.updates == [
        {"kingdom_id": 795, "calendar_last_posted_on": None, "calendar_channel_id": 555}
    ]
    assert calendar.posted == [999]
    assert "**Kingdom**\n795\n-# Saved.\n" in submit.shown
    assert (
        "**Daily event calendar**\nPosted every day at 08:00 UTC.\n-# Saved. Posted today's calendar in <#555>.\n"
    ) in submit.shown


def test_picking_a_calendar_channel_with_a_kingdom_saves_and_posts():
    service = CalendarConfigService(kingdom_id=795, calendar_last_posted_on="yesterday")
    calendar = FakeCalendar(post_result=(False, "Could not post the calendar: I need Send Messages in <#777>."))
    interaction = ModalInteraction()

    async def run_test():
        view = _calendar_view(service, calendar)
        await view.build()
        view.calendar_channel_select._values = [SimpleNamespace(id=777)]
        await view.calendar_channel_select.callback(interaction)

    asyncio.run(run_test())

    assert interaction.modal is None
    assert service.updates == [{"calendar_channel_id": 777, "calendar_last_posted_on": None}]
    assert calendar.posted == [999]
    assert "⚠️ Could not post the calendar: I need Send Messages in <#777>." in (
        interaction.shown
    )


@pytest.mark.parametrize(
    ("reason", "ukrainian"),
    [
        ("kingdom 795 is not on the kingshot.net calendar.", "королівства 795 немає в календарі kingshot.net."),
        ("kingshot.net is not answering right now; I will retry shortly.", "kingshot.net зараз не відповідає. Спробую ще раз згодом."),
        ("the calendar channel no longer exists.", "каналу календаря вже немає."),
        (
            "I need View Channel, Send Messages and Embed Links in <#777>.",
            "у <#777> мені потрібні дозволи «Переглядати канал», «Надсилати повідомлення» й «Вбудовувати посилання».",
        ),
        ("Discord rejected the message (400).", "Discord відхилив повідомлення (400)."),
        ("something new", "something new"),
    ],
)
def test_a_failed_calendar_post_says_why_in_ukrainian(reason, ukrainian):
    message = f"Could not post the calendar: {reason}"
    assert _service_message("uk", message) == f"Не вдалося опублікувати календар: {ukrainian}"
    assert _service_message("en-US", message) == message


def test_clearing_the_calendar_channel_stops_the_daily_post():
    service = CalendarConfigService(calendar_channel_id=555, kingdom_id=795)
    calendar = FakeCalendar()
    interaction = ModalInteraction()

    async def run_test():
        view = _calendar_view(service, calendar)
        await view.build()
        view.calendar_channel_select._values = []
        await view.calendar_channel_select.callback(interaction)

    asyncio.run(run_test())

    assert service.updates == [{"calendar_channel_id": None}]
    assert calendar.posted == []
    assert "**Daily event calendar**\nThe day's events, every day at 08:00 UTC.\n-# Saved.\n" in interaction.shown


def test_kingdom_button_opens_the_form_with_the_saved_kingdom():
    service = CalendarConfigService(kingdom_id=795)
    interaction = ModalInteraction()

    async def run_test():
        view = _calendar_view(service, FakeCalendar())
        await view.build()
        await view.kingdom_button.callback(interaction)

    asyncio.run(run_test())

    assert interaction.modal.kingdom.default == "795"


def test_server_kingdom_must_be_a_kingdom_number():
    service = CalendarConfigService()
    calendar = FakeCalendar()

    async def run_test(value):
        view = _calendar_view(service, calendar)
        interaction = ModalInteraction()
        await view.apply_kingdom(interaction, value)
        return interaction

    for value in ("", "abc", "0", "-5", "100000", "7.5"):
        interaction = asyncio.run(run_test(value))
        assert interaction.response.sent_message == ("Enter the kingdom number, for example `795`.", True)
    assert service.updates == [] and calendar.verified == []


def test_server_kingdom_unknown_to_the_site_is_not_saved():
    from services.kingshot_calendar_service import KingdomNotTrackedError

    service = CalendarConfigService()
    calendar = FakeCalendar(verify_error=KingdomNotTrackedError(4242))
    interaction = ModalInteraction()

    async def run_test():
        await _calendar_view(service, calendar).apply_kingdom(interaction, "4242", 555)

    asyncio.run(run_test())

    assert service.updates == [] and calendar.posted == []
    assert "Kingdom **4242** is not on the kingshot.net calendar" in interaction.followups[0][0]
    assert interaction.followups[0][1] == {"ephemeral": True}
    assert "**Kingdom**\nStart here:" in interaction.shown and "Saved." not in interaction.shown


def test_server_kingdom_is_saved_when_the_site_cannot_be_asked():
    from services.kingshot_calendar_service import CalendarUnavailableError

    service = CalendarConfigService()
    calendar = FakeCalendar(verify_error=CalendarUnavailableError("down"))
    interaction = ModalInteraction()

    async def run_test():
        await _calendar_view(service, calendar).apply_kingdom(interaction, "795")

    asyncio.run(run_test())

    assert service.updates == [{"kingdom_id": 795, "calendar_last_posted_on": None}]
    # No channel yet, so nothing is posted.
    assert calendar.posted == []
    assert "could not be checked. It is saved anyway." in interaction.shown


def test_server_kingdom_form_is_only_for_the_panel_owner():
    service = CalendarConfigService()
    interaction = ModalInteraction(user_id=222)

    async def run_test():
        await _calendar_view(service, FakeCalendar()).apply_kingdom(interaction, "795")

    asyncio.run(run_test())

    assert service.updates == []


# --------------------------------------------------------- gift-code panel


class FakeGiftHandler:
    def __init__(self, error=None):
        self.error = error
        self.posted = []

    async def post_panel(self, channel):
        if self.error is not None:
            raise self.error
        self.posted.append(channel.id)


def _panel_view(service, gift, channels=None):
    guild = SimpleNamespace(
        get_channel=(channels or {}).get, get_role=lambda role_id: None, me=None,
    )
    return GuildConfigView(
        guild_id=999, author_id=111, guild_config_service=service, gift=gift, guild=guild,
    )


def test_gift_code_panel_button_needs_a_gift_handler_and_a_gift_channel():
    async def run_test(gift, **values):
        view = _panel_view(CalendarConfigService(**values), gift)
        await view.build()
        return view

    # No handler injected (or one that cannot post panels yet), or no channel: no button at all.
    for gift, values in (
        (None, {"gift_code_channel_id": 444}), (SimpleNamespace(), {"gift_code_channel_id": 444}), (FakeGiftHandler(), {}),
    ):
        assert "Post the gift-code panel" not in buttons(asyncio.run(run_test(gift, **values)))

    view = asyncio.run(run_test(FakeGiftHandler(), gift_code_channel_id=444))
    assert "Post the gift-code panel" in buttons(view)
    # Whether the panel is there already is not stored, so the button does not insist.
    assert view.post_panel_button.style is discord.ButtonStyle.secondary


def test_picking_the_gift_channel_points_at_the_gift_code_panel_button():
    service = CalendarConfigService(kingdom_id=795)
    interaction = ModalInteraction()

    async def run_test():
        view = _panel_view(service, FakeGiftHandler(), {444: SimpleNamespace(id=444)})
        await view.build()
        view.gift_channel_select._values = [SimpleNamespace(id=444)]
        await view.gift_channel_select.callback(interaction)
        picked = view.post_panel_button.style
        await view.post_panel_button.callback(ModalInteraction())
        return picked, view.post_panel_button.style

    styles = asyncio.run(run_test())

    assert service.updates == [{"gift_code_channel_id": 444}]
    assert "-# Saved. Post the panel there too: its buttons are how members add their Governor ID." in interaction.shown
    # It stands out until the panel is posted.
    assert styles == (discord.ButtonStyle.primary, discord.ButtonStyle.secondary)


def test_gift_code_panel_is_posted_in_the_gift_channel():
    service = CalendarConfigService(kingdom_id=795, gift_code_channel_id=444)
    gift = FakeGiftHandler()
    interaction = ModalInteraction()

    async def run_test():
        view = _panel_view(service, gift, {444: SimpleNamespace(id=444)})
        await view.build()
        await view.post_panel_button.callback(interaction)

    asyncio.run(run_test())

    assert gift.posted == [444]
    assert "-# The panel is posted in <#444>. Pin it so members can always find it." in interaction.shown


def test_gift_code_panel_problems_are_explained_in_the_panel():
    forbidden = discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "Missing Permissions")

    async def run_test(gift, channels, **values):
        interaction = ModalInteraction()
        view = _panel_view(CalendarConfigService(**values), gift, channels)
        await view.build()
        await view.post_panel_button.callback(interaction)
        return block(view, "Gift codes")

    channel = {444: SimpleNamespace(id=444)}
    lines = asyncio.run(run_test(FakeGiftHandler(forbidden), channel, gift_code_channel_id=444))
    assert "⚠️ I could not post the panel in <#444>." in lines[-1]
    assert "View Channel, Send Messages and Embed Links" in lines[-1]

    gift = FakeGiftHandler()
    lines = asyncio.run(run_test(gift, {}, gift_code_channel_id=444))
    # Said once, by the warning the panel gives about a deleted channel anyway.
    assert lines == ["**Gift codes**", "⚠️ The channel was deleted. Pick another one."]

    # The channel was cleared on the site while the panel was open.
    lines = asyncio.run(run_test(gift, channel))
    assert lines[-1] == "⚠️ Pick the channel first."
    assert gift.posted == []


# --------------------------------------------------------------- time zone


def test_time_zone_button_opens_the_form_with_the_saved_time_zone():
    async def run_test(**values):
        interaction = ModalInteraction()
        view = _calendar_view(CalendarConfigService(**values))
        await view.build()
        await view.time_zone_button.callback(interaction)
        return block(view, "Time zone")[1:], interaction.modal.time_zone.default

    assert asyncio.run(run_test()) == (["UTC, for reminders"], "UTC")
    assert asyncio.run(run_test(time_zone="Europe/Kyiv")) == (["Europe/Kyiv, for reminders"], "Europe/Kyiv")


def test_server_time_zone_is_saved_under_its_tz_database_name():
    async def run_test(value):
        service = CalendarConfigService()
        interaction = ModalInteraction()
        view = _calendar_view(service)
        await view.apply_time_zone(interaction, value)
        return service.updates, interaction, view

    for typed, saved in [
        ("Europe/Kyiv", "Europe/Kyiv"),
        ("  europe/kyiv ", "Europe/Kyiv"),
        ("america/new york", "America/New_York"),
        ("Kyiv", "Europe/Kyiv"),
        ("utc", "UTC"),
    ]:
        updates, interaction, view = asyncio.run(run_test(typed))
        assert updates == [{"time_zone": saved}]
        assert f"{saved}, for reminders\n-# Saved. It is " in interaction.shown


def test_unknown_time_zones_are_rejected_with_examples():
    async def run_test(value, user_id=111):
        service = CalendarConfigService()
        interaction = ModalInteraction(user_id=user_id)
        await _calendar_view(service).apply_time_zone(interaction, value)
        return service.updates, interaction.response.sent_message

    for value in ("Kyiv time", "GMT+2", "Mars/Olympus", "`"):
        updates, (message, ephemeral) = asyncio.run(run_test(value))
        assert updates == [] and ephemeral is True
        assert "I don't know the time zone" in message
        assert "`Europe/Kyiv`" in message and "`America/New_York`" in message
        assert message.count("`") % 2 == 0  # what was typed cannot break the formatting

    # The form belongs to the panel's owner.
    assert asyncio.run(run_test("Europe/Kyiv", user_id=222)) == ([], None)


# ---------------------------------------------------------------- chat translation


def test_chat_translation_menu_shows_the_saved_languages():
    async def run_test(**values):
        view = _calendar_view(CalendarConfigService(**values))
        await view.build()
        options = view.translation_languages_select.options
        return block(view, "Chat translation")[1], [option.value for option in options if option.default], options

    line, chosen, options = asyncio.run(run_test(translation_languages="en"))
    assert line == "Messages in other languages are translated into English." and chosen == ["en"]
    assert len(options) <= 25 and options[1].label == "Ukrainian" and options[1].description == "Українська"

    line, chosen, _ = asyncio.run(run_test(translation_languages="ko,en,uk"))
    assert line == "Each message is translated into the other languages."
    assert chosen == ["en", "uk", "ko"]

    # One panel's saved choice does not leak into the next panel.
    line, chosen, _ = asyncio.run(run_test())
    assert line == "Off. Pick up to 3 languages your members write in." and chosen == []


def test_picking_languages_turns_chat_translation_on_and_clearing_the_menu_off():
    service = CalendarConfigService(translation_languages=None)

    async def run_test(values):
        interaction = ModalInteraction()
        view = _calendar_view(service)
        await view.build()
        view.translation_languages_select._values = values
        await view.translation_languages_select.callback(interaction)
        chosen = [option.value for option in view.translation_languages_select.options if option.default]
        return block(view, "Chat translation")[1:], chosen

    lines, chosen = asyncio.run(run_test(["uk", "en"]))
    assert lines == ["Each message is translated into the other language.", "-# Saved."] and chosen == ["en", "uk"]

    lines, chosen = asyncio.run(run_test([]))
    # Stored as "": switched off on purpose, unlike a server that never chose.
    assert service.updates == [{"translation_languages": "en,uk"}, {"translation_languages": ""}]
    assert lines[0].startswith("Off.") and chosen == []
    assert lines[1] == "-# Saved. Members can still translate one message for themselves: Apps → Translate."


# ---------------------------------------------------------------- bot news


class NewsInteraction(ModalInteraction):
    """A click that can also be answered with a new ephemeral message."""

    def __init__(self):
        super().__init__()
        self.original = PanelMessage()

    async def original_response(self):
        return self.original


async def _open_news_panel(service):
    view = _calendar_view(service)
    view.message = PanelMessage()
    await view.build()
    interaction = NewsInteraction()
    await view.news_button.callback(interaction)
    return view, interaction, interaction.response.sent_view


def test_bot_news_goes_to_the_general_channel_until_a_manager_decides():
    async def run_test(**values):
        view, interaction, news = await _open_news_panel(CalendarConfigService(**values))
        return block(view, "News & notices")[1], interaction, news

    line, interaction, news = asyncio.run(run_test())
    assert line == "Bot news: the server's general channel"
    # The small panel is private, belongs to the same manager and says the same.
    assert interaction.response.sent_message == (None, True) and interaction.response.sent_embed is None
    assert news.author_id == 111 and news.message is interaction.original
    assert block(news, "Bot news")[1:] == [
        "Short notes about what is new in the bot.", "Now: the server's general channel",
    ]
    assert news.toggle_button.label == "Turn off" and news.channel_select.default_values == []

    line, interaction, news = asyncio.run(run_test(update_news_channel_id=777))
    assert line == "Bot news: <#777>"
    # The menu shows the channel.
    assert len(block(news, "Bot news")) == 2 and [value.id for value in news.channel_select.default_values] == [777]

    line, interaction, news = asyncio.run(run_test(update_news_enabled=False, update_news_channel_id=777))
    assert line == "Bot news: off" and block(news, "Bot news")[-1] == "Now: off"
    assert news.toggle_button.label == "Turn on"


def test_bot_news_channel_and_switch_are_saved_and_shown_in_both_panels():
    service = CalendarConfigService(update_news_enabled=False)

    async def run_test():
        view, _, news = await _open_news_panel(service)
        picked = NewsInteraction()
        news.channel_select._values = [SimpleNamespace(id=777)]
        await news.channel_select.callback(picked)
        switched = NewsInteraction()
        await news.toggle_button.callback(switched)
        cleared = NewsInteraction()
        news.channel_select._values = []
        await news.channel_select.callback(cleared)
        return view, picked, switched, cleared

    view, picked, switched, cleared = asyncio.run(run_test())

    # Picking a channel is asking for the news; clearing it goes back to the general channel.
    assert service.updates == [
        {"update_news_channel_id": 777, "update_news_enabled": True},
        {"update_news_enabled": False},
        {"update_news_channel_id": None},
    ]
    assert "Now: " not in picked.shown and "Now: off\n-# Saved." in switched.shown and "Now: off" in cleared.shown
    # The settings panel behind it is redrawn after every change.
    assert len(view.message.edits) == 3
    assert "Bot news: <#777>" in view.message.edits[0] and "Bot news: off" in view.message.edits[2]


def test_the_news_panel_is_only_for_the_manager_who_opened_settings():
    async def run_test():
        _, _, news = await _open_news_panel(CalendarConfigService())
        stranger = NewsInteraction()
        stranger.user.id = 222
        return await news.interaction_check(stranger), stranger

    allowed, stranger = asyncio.run(run_test())

    assert allowed is False
    assert stranger.response.sent_message == ("Only the person who opened this panel can use its buttons.", True)


# ---------------------------------------------------------- alliance notices

ALLIANCES = [
    {"aid": "83900004", "abbr": "KOR", "name": "Serendipity", "member_count": 92},
    {"aid": "83900001", "abbr": "AAO", "name": "Against_All_Odds", "member_count": None},
    {"aid": "broken", "abbr": "BAD", "name": "No Id", "member_count": 1},
]


class FakeGift:
    def __init__(self, alliances=ALLIANCES, error=None):
        self.alliances, self.error, self.asked = alliances, error, []

    async def look_up_alliances(self, kingdom):
        self.asked.append(kingdom)
        if self.error is not None:
            raise self.error
        return SimpleNamespace(alliances=list(self.alliances))


async def _open_notices(service, gift):
    view = GuildConfigView(
        guild_id=999, author_id=111, guild_config_service=service, gift=gift,
    )
    view.message = PanelMessage()
    interaction = NewsInteraction()
    await view.news_button.callback(interaction)
    return view, interaction, interaction.response.sent_view


async def _pick(news, select, values):
    interaction = NewsInteraction()
    interaction.original = news.message
    select._values = values
    await select.callback(interaction)
    return interaction


def test_an_alliance_and_a_channel_switch_its_notices_on_and_clearing_it_switches_them_off():
    service = CalendarConfigService(kingdom_id=830)
    gift = FakeGift()

    async def run_test():
        view, opened, news = await _open_notices(service, gift)
        # The panel answers at once and gets the alliances a moment later.
        assert opened.response.sent_message == (None, True) and len(news.message.edits) == 1
        offered = [(option.label, option.value, option.description) for option in news.alliance_select.options]
        await _pick(news, news.alliance_select, ["83900001"])
        half = block(view, "News & notices")[2], text_of(news)
        both = await _pick(news, news.notice_channel_select, [SimpleNamespace(id=777)])
        on = block(view, "News & notices")[2]
        chosen = [option.value for option in news.alliance_select.options if option.default]
        await _pick(news, news.alliance_select, [])
        return offered, half, both.shown, on, chosen, block(view, "News & notices")[2]

    offered, half, both, on, chosen, off = asyncio.run(run_test())

    assert gift.asked == [830]
    assert offered == [("[KOR] Serendipity", "83900004", "92 members"), ("[AAO] Against_All_Odds", "83900001", None)]
    assert service.updates == [
        {"alliance_notice_aid": 83900001, "alliance_notice_name": "[AAO] Against_All_Odds", "alliance_notice_last": None},
        {"alliance_notice_channel_id": 777, "alliance_notice_last": None},
        {"alliance_notice_aid": None, "alliance_notice_name": None, "alliance_notice_last": None},
    ]
    assert half[0].endswith("Odds, no channel yet") and "Nothing is posted until you pick a channel." in half[1]
    assert "-# Saved. The current notice appears in <#777> in a few minutes, then every new one." in both
    assert "To stop them, clear the alliance." in both
    assert on.endswith(" in <#777>") and chosen == ["83900001"]
    assert off == "Alliance notices: off"


def test_a_channel_for_the_kvk_news_is_saved_and_shown_in_both_panels():
    service = CalendarConfigService(kingdom_id=830)

    async def run_test():
        view, _, news = await _open_notices(service, FakeGift())
        picked = await _pick(news, news.kvk_channel_select, [SimpleNamespace(id=777)])
        on = block(view, "News & notices")[3], [value.id for value in news.kvk_channel_select.default_values]
        cleared = await _pick(news, news.kvk_channel_select, [])
        return picked.shown, on, cleared.shown, block(view, "News & notices")[3]

    picked, on, cleared, off = asyncio.run(run_test())

    # The fresh news is due in a new channel: it shows that the channel works.
    assert service.updates == [
        {"kvk_post_channel_id": 777, "kvk_post_last": None}, {"kvk_post_channel_id": None, "kvk_post_last": None},
    ]
    assert "-# Saved. During a KvK its latest news appears there in a few minutes" in picked
    assert "-# Saved." in cleared and "latest news appears" not in cleared
    assert on == ("KvK news: in <#777>", [777]) and off == "KvK news: off"
    assert "Set the server's kingdom too" not in picked

    async def without_a_kingdom():
        return text_of((await _open_notices(CalendarConfigService(), FakeGift()))[2])

    assert "Set the server's kingdom too: the news are about it." in asyncio.run(without_a_kingdom())


def test_the_alliance_menu_says_why_it_is_empty_and_still_lets_a_saved_alliance_be_cleared():
    async def run_test(gift, **values):
        _, _, news = await _open_notices(CalendarConfigService(**values), gift)
        menu = news.alliance_select
        return menu.disabled, menu.placeholder, [(option.label, option.default) for option in menu.options]

    disabled, placeholder, options = asyncio.run(run_test(FakeGift()))
    assert disabled and placeholder == "Set the server's kingdom first" and options == [("—", False)]

    broken = FakeGift(error=RuntimeError("down"))
    disabled, placeholder, _ = asyncio.run(run_test(broken, kingdom_id=830))
    assert disabled and "did not load" in placeholder

    disabled, _, options = asyncio.run(
        run_test(broken, kingdom_id=830, alliance_notice_aid=5, alliance_notice_name="[OLD] Small")
    )
    assert not disabled and options == [("[OLD] Small", True)]


def test_an_alliance_of_the_kingdom_before_is_not_saved():
    service = CalendarConfigService(kingdom_id=830)
    gift = FakeGift()

    async def run_test():
        _, _, news = await _open_notices(service, gift)
        service.guild_config.kingdom_id = 555  # changed in the panel behind it, or on the site
        await _pick(news, news.alliance_select, ["83900004"])

    asyncio.run(run_test())

    assert service.updates == [] and gift.asked == [830, 555]


def test_a_new_kingdom_switches_the_old_kingdoms_alliance_off():
    service = CalendarConfigService(kingdom_id=830, alliance_notice_aid=83900004, alliance_notice_name="[KOR] Serendipity")

    async def run_test(kingdom):
        view = _calendar_view(service)
        interaction = ModalInteraction()
        await view.apply_kingdom(interaction, kingdom)
        return interaction.shown

    assert "Alliance notices are off" not in asyncio.run(run_test("830"))
    assert service.guild_config.alliance_notice_aid == 83900004
    assert "⚠️ Alliance notices are off: the alliance was in the old kingdom." in asyncio.run(run_test("555"))
    assert service.guild_config.alliance_notice_aid is None and service.guild_config.kingdom_id == 555
