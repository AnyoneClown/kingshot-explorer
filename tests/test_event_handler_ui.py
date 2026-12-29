import json
from datetime import datetime, timedelta, UTC
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
import pytest

from handlers import command_mentions
from handlers.event_handler import EventForm, EventHandler, EventListView, split_title, when_label
from handlers.permissions import AccessPolicy
from services.event_scheduler_service import EventSchedulerService, ScheduledEvent
from services.reminder_rules import NO_PING, parse_event_time


# What a member who may ping everyone has in the channel; Discord sends it with every interaction.
CAN_PING = discord.Permissions(view_channel=True, send_messages=True, mention_everyone=True)
UK = discord.Locale.ukrainian


def interaction(user_id=7, channel_id=123, custom_id="", permissions=CAN_PING):
    return SimpleNamespace(
        user=SimpleNamespace(id=user_id),
        channel_id=channel_id,
        permissions=permissions,
        data={"custom_id": custom_id},
        response=SimpleNamespace(
            is_done=Mock(return_value=False),
            send_message=AsyncMock(),
            send_modal=AsyncMock(),
            defer=AsyncMock(),
            edit_message=AsyncMock(),
        ),
        followup=SimpleNamespace(send=AsyncMock()),
        original_response=AsyncMock(return_value=SimpleNamespace(edit=AsyncMock())),
        edit_original_response=AsyncMock(return_value=SimpleNamespace(edit=AsyncMock())),
    )


def guild_interaction(user_id=8, *, manage_guild=False, channel_id=123):
    item = interaction(user_id, channel_id)
    item.guild_id = 10
    item.user.guild_permissions = SimpleNamespace(manage_guild=manage_guild, administrator=False)
    item.user.roles = []
    item.followup.send = AsyncMock(return_value=SimpleNamespace(edit=AsyncMock()))
    item.delete_original_response = AsyncMock()
    return item


def zone_settings(time_zone):
    """A guild configuration service whose servers all use ``time_zone``."""
    return SimpleNamespace(get_settings=AsyncMock(return_value=SimpleNamespace(time_zone=time_zone)))


def labels(view):
    return [getattr(item, "label", None) or item.placeholder for item in view.children]


def field_label(modal, field):
    """The text above ``field``: the ``discord.ui.Label`` that holds it in ``modal``."""
    (label,) = [item for item in modal.children if item.component is field]
    return label.text


def role(role_id, name, *, mentionable=True, default=False):
    return SimpleNamespace(
        id=role_id, name=name, mentionable=mentionable, mention=f"<@&{role_id}>", is_default=lambda: default
    )


EVERYONE = role(10, "@everyone", mentionable=False, default=True)
OFFICERS = role(55, "Officers")
GUILD = SimpleNamespace(id=10, me=None, roles=[EVERYONE, OFFICERS])


def in_guild(user_id=7, *, permissions=CAN_PING, locale=None, custom_id="", guild=GUILD):
    """A press or a sent form of someone in the server ``guild``."""
    item = interaction(user_id, custom_id=custom_id, permissions=permissions)
    item.guild, item.guild_id, item.locale = guild, 10, locale
    item.delete_original_response = AsyncMock()
    return item


async def submit(form, sender, *, when="2099-01-01 18:30", message="Bear Trap", repeat="", roles=()):
    """Send ``form`` with these values; what the sender is answered."""
    form.when._value, form.message_input._value, form.repeat._value = when, message, repeat
    form.roles._values = list(roles)
    await form.on_submit(sender)
    answer = sender.response.edit_message if form.reopened else sender.response.send_message
    return answer.call_args.kwargs if answer.call_args else None


async def draft(handler, author, *, event=None, time_zone="UTC", panel=None, **values):
    """Fill the reminder form as ``author``; what they are answered."""
    form = EventForm(
        handler, author.user.id, 123, event=event, time_zone=time_zone, guild=getattr(author, "guild", None),
        panel=panel, locale=author,
    )
    if event is not None and "roles" not in values:
        values["roles"] = [found for found in GUILD.roles if found.id in form._stored_roles()]
    return await submit(form, author, **values)


def test_timezone_conversion_rejects_dst_gaps_overlaps_and_bad_zones():
    assert parse_event_time("2099-01-01", "18:30", "Europe/Kyiv") == datetime(2099, 1, 1, 16, 30, tzinfo=UTC)
    for date, time, zone, reason in [
        ("2026-03-08", "02:30", "America/New_York", "does not exist"),
        ("2026-11-01", "01:30", "America/New_York", "occurs twice"),
        ("2099-01-01", "12:00", "No/Such_Zone", "timezone"),
        ("not a date", "12:00", "UTC", "YYYY-MM-DD"),
        # Out of the range of dates once it is in UTC.
        ("0001-01-01", "00:00", "Europe/Kyiv", "YYYY-MM-DD"),
        ("9999-12-31", "23:59", "America/New_York", "YYYY-MM-DD"),
    ]:
        with pytest.raises(ValueError, match=reason):
            parse_event_time(date, time, zone)


def test_the_date_field_names_the_timezone_within_discords_label_limit():
    assert when_label("UTC") == "Date and time (UTC)"
    assert when_label("Europe/Kyiv") == "Date and time (Europe/Kyiv)"
    longest = when_label("America/Argentina/ComodRivadavia")
    assert longest == "When (America/Argentina/ComodRivadavia)" and len(longest) <= 45


@pytest.mark.asyncio
async def test_creating_requires_preview_confirmation_and_rechecks_authorization():
    service = EventSchedulerService()
    handler = EventHandler(service, Mock(), {7})
    denied = interaction(8)
    await handler.open_reminder_form(denied)
    denied.response.send_modal.assert_not_awaited()
    opened = interaction()
    await handler.open_reminder_form(opened)
    modal = opened.response.send_modal.call_args.args[0]
    # When it is posted, the message, whom it mentions, the repeat: no timezone and no "minutes before".
    assert modal.title == "Create reminder"
    assert [item.text for item in modal.children] == [
        "Date and time (UTC)", "Reminder message", "Who to mention (empty: nobody)", "Repeat every N days (empty: once)",
    ]
    assert [item.component for item in modal.children] == [modal.when, modal.message_input, modal.roles, modal.repeat]
    # The hint never names a day that is over.
    assert modal.when.placeholder == f"20:00 or {datetime.now(UTC) + timedelta(days=1):%d.%m} 20:00"
    assert not modal.roles.required and modal.roles.min_values == 0 and modal.roles.default_values == []
    assert await submit(modal, denied) and await service.get_events_for_channel(123) == []

    sent = await submit(modal, interaction(), message="Alliance prep", repeat="2", roles=[EVERYONE])
    preview = sent["view"]
    # What the channel will read, and under it when.
    assert sent["ephemeral"] and sent["content"] == "@everyone\nAlliance prep"
    assert not sent["allowed_mentions"].everyone
    stamp = int(datetime(2099, 1, 1, 18, 30, tzinfo=UTC).timestamp())
    assert sent["embed"].description == f"Posted <t:{stamp}:F> (18:30 UTC), then every 2 days"
    assert sent["embed"].title is None and sent["embed"].fields == []
    assert await service.get_events_for_channel(123) == []
    # The reminder is posted at the entered time, not some minutes before it.
    assert preview.event.event_time == datetime(2099, 1, 1, 18, 30, tzinfo=UTC)
    assert [(item.label, item.style) for item in preview.children] == [
        ("Save reminder", discord.ButtonStyle.primary), ("Discard", discord.ButtonStyle.secondary),
    ]
    handler._access = AccessPolicy(set())
    await preview.save.callback(interaction())
    assert await service.get_events_for_channel(123) == []
    handler._access = AccessPolicy({7})
    await preview.save.callback(interaction(8))
    assert await service.get_events_for_channel(123) == []
    saved = interaction()
    await preview.save.callback(saved)
    await preview.save.callback(interaction())
    events = await service.get_events_for_channel(123)
    assert len(events) == 1 and events[0].repeat_every_days == 2
    assert events[0].created_by_user_id == 7 and events[0].role_names == ["everyone"]
    # One sentence in place of the preview.
    ended = saved.edit_original_response.call_args.kwargs
    assert (ended["content"], ended["embed"], ended["view"]) == (f"Saved. It is posted <t:{stamp}:F>.", None, None)


@pytest.mark.asyncio
async def test_a_discarded_draft_says_that_nothing_was_saved():
    service = EventSchedulerService()
    sent = await draft(EventHandler(service, Mock(), {7}), in_guild(locale=UK))
    pressed = in_guild(locale=UK)
    await sent["view"].discard.callback(pressed)
    assert pressed.response.edit_message.call_args.kwargs == {
        "content": "Нагадування не збережено.", "embed": None, "view": None,
    }
    assert await service.get_events_for_channel(123) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("values", "title", "text", "button"),
    [
        ({"when": "31/12 8pm"}, "I can't read the time “31/12 8pm”", "Write 20:00, {day} 20:00 or {date} 20:00.", "Fix the time"),
        ({"when": "2001-01-01 18:30"}, "That time has already passed", "It was <t:978373800:F>. Write a later one.", "Fix the time"),
        ({"repeat": "weekly"}, "“weekly” is not a number of days", "Write a whole number from 1 to 365", "Open the form again"),
        ({"repeat": "400"}, "“400” is not a number of days", "Write a whole number from 1 to 365", "Open the form again"),
        ({"message": "   "}, "The text is empty or too long", "from 1 to 1900 characters", "Open the form again"),
    ],
)
async def test_a_form_that_cannot_be_read_opens_again_as_it_was_typed(values, title, text, button):
    service = EventSchedulerService()
    handler = EventHandler(service, Mock(), {7})
    typed = {"when": "2099-01-01 18:30", "message": "Bring your best heroes", "repeat": "2", "roles": [OFFICERS]} | values
    answer = await draft(handler, in_guild(), **typed)
    tomorrow = datetime.now(UTC) + timedelta(days=1)
    assert answer["ephemeral"] and answer["embed"].title == title
    assert text.format(day=f"{tomorrow:%d.%m}", date=f"{tomorrow:%Y-%m-%d}") in answer["embed"].description
    assert answer["embed"].description.endswith("Your text is kept.")
    assert [(item.label, item.style) for item in answer["view"].children] == [(button, discord.ButtonStyle.primary)]

    pressed = in_guild()
    await answer["view"].open_again.callback(pressed)
    form = pressed.response.send_modal.call_args.args[0]
    assert (form.when.default, form.message_input.default, form.repeat.default) == (
        typed["when"], typed["message"], typed["repeat"],
    )
    assert [value.id for value in form.roles.default_values] == [55]
    # Sent right this time, the preview takes the place of the problem.
    fixed = in_guild()
    assert not answer["view"].is_finished()
    preview = await submit(form, fixed, when="2099-01-01 20:00", message="Bring your best heroes", repeat="2")
    fixed.response.send_message.assert_not_awaited()
    # Its timeout must not put the button back under the preview, or under "Saved" after it.
    assert answer["view"].is_finished() and not preview["view"].is_finished()
    assert preview["content"] == "Bring your best heroes" and preview["view"].event.repeat_every_days == 2


@pytest.mark.asyncio
async def test_a_second_mistake_offers_the_form_once_more_in_ukrainian():
    handler = EventHandler(EventSchedulerService(), Mock(), {7})
    first = await draft(handler, in_guild(locale=UK), when="завтра о восьмій", message="Ведмідь")
    assert first["embed"].title == "Не вдалося прочитати час «завтра о восьмій»"
    assert first["embed"].description.startswith("Напишіть 20:00, ")
    assert first["embed"].description.endswith(" Ваш текст збережено.")
    assert first["view"].children[0].label == "Виправити час"
    pressed = in_guild(locale=UK)
    await first["view"].open_again.callback(pressed)
    form = pressed.response.send_modal.call_args.args[0]
    assert form.message_input.default == "Ведмідь"
    second = await submit(form, in_guild(locale=UK), when="25:00", message="Ведмідь прийшов")
    assert first["view"].is_finished() and not second["view"].is_finished()
    pressed = in_guild(locale=UK)
    await second["view"].open_again.callback(pressed)
    form = pressed.response.send_modal.call_args.args[0]
    assert (form.when.default, form.message_input.default) == ("25:00", "Ведмідь прийшов")


@pytest.mark.asyncio
async def test_a_short_time_means_the_next_one_on_the_servers_clock():
    handler = EventHandler(EventSchedulerService(), Mock(), {7})
    before = datetime.now(UTC)
    sent = await draft(handler, in_guild(), when="20:00", time_zone="Europe/Kyiv")
    when = sent["view"].event.event_time
    assert before < when <= before + timedelta(days=1, hours=1)
    assert "(20:00 Europe/Kyiv)" in sent["embed"].description


@pytest.mark.asyncio
async def test_a_reminder_mentions_only_whom_its_author_picks():
    service = EventSchedulerService()
    handler = EventHandler(service, Mock(), {7})
    nobody = await draft(handler, in_guild(), message="R4 meeting")
    assert nobody["content"] == "R4 meeting" and nobody["view"].event.role_names == [NO_PING]
    both = await draft(handler, in_guild(), message="R4 meeting", roles=[OFFICERS, EVERYONE])
    # A role is stored by its id: a new name does not silence it.
    assert both["view"].event.role_names == ["55", "everyone"]
    assert both["content"] == "<@&55> @everyone\nR4 meeting"

    await both["view"].save.callback(in_guild())
    (event,) = await service.get_events_for_channel(123)
    panel = EventListView(handler, 7, 123, [event], True, guild=GUILD)
    assert panel.embed().description.endswith(", mentions <@&55>, @everyone")
    assert panel.card_rows()[0].targets == "@Officers, @everyone"
    # The form shows them again when the reminder is edited.
    clicked = in_guild(custom_id=f"event:edit:{event.id}")
    await panel.edit.callback(clicked)
    form = clicked.response.send_modal.call_args.args[0]
    assert [value.id for value in form.roles.default_values] == [55, 10]


@pytest.mark.asyncio
async def test_editing_an_old_reminder_keeps_whom_it_mentions():
    service = EventSchedulerService()
    handler = EventHandler(service, Mock(), {7})
    time = datetime(2099, 1, 1, 12, 0, tzinfo=UTC)

    def form(*role_names):
        event = ScheduledEvent(id=1, event_time=time, role_names=list(role_names), message="Bear")
        return EventForm(handler, 7, 123, event=event, guild=GUILD)

    # Stored by name, stored without targets (always @everyone), a role that is gone, nobody.
    assert form("Officers")._stored_roles() == (55,)
    assert form()._stored_roles() == (10,) == form("everyone")._stored_roles()
    assert form("R5", "Officers")._stored_roles() == (55,) and form(NO_PING)._stored_roles() == ()
    # No menu has @here: it stays while nothing else is picked, and the empty menu says so.
    here = form("@here")
    assert here.roles.placeholder == "@here" and here._targets() == ["@here"]
    here.roles._values = [OFFICERS]
    assert here._targets() == ["55"]


@pytest.mark.asyncio
async def test_reminder_times_are_entered_in_the_servers_timezone():
    service = EventSchedulerService()
    handler = EventHandler(service, Mock(), {7}, guild_configuration_service=zone_settings("Europe/Kyiv"))
    opened = in_guild()
    await handler.open_reminder_form(opened)
    modal = opened.response.send_modal.call_args.args[0]
    assert field_label(modal, modal.when) == "Date and time (Europe/Kyiv)"
    sent = await submit(modal, in_guild())
    assert sent["view"].event.event_time == datetime(2099, 1, 1, 16, 30, tzinfo=UTC)
    # The day is Discord's own timestamp, in the reader's zone; the hour also as it was typed.
    assert sent["embed"].description == "Posted <t:4070968200:F> (18:30 Europe/Kyiv)"
    await sent["view"].save.callback(in_guild())

    # Editing shows the stored time in the same timezone.
    (event,) = await service.get_events_for_channel(123)
    view = EventListView(handler, 7, 123, [event], True)
    clicked = in_guild(custom_id=f"event:edit:{event.id}")
    await view.edit.callback(clicked)
    edit_form = clicked.response.send_modal.call_args.args[0]
    assert edit_form.title == "Edit reminder" and edit_form.when.default == "2099-01-01 18:30"
    assert field_label(edit_form, edit_form.when) == "Date and time (Europe/Kyiv)"


@pytest.mark.asyncio
async def test_timezone_falls_back_to_utc_without_a_server_setting():
    for service in (
        None,
        zone_settings(None),
        zone_settings("Not/AZone"),
        SimpleNamespace(get_settings=AsyncMock(side_effect=RuntimeError("db down"))),
    ):
        handler = EventHandler(EventSchedulerService(), Mock(), {7}, guild_configuration_service=service)
        assert await handler._time_zone(guild_interaction(7)) == "UTC"
    # Outside a server there is no setting to read.
    handler = EventHandler(EventSchedulerService(), Mock(), {7}, guild_configuration_service=zone_settings("Asia/Tokyo"))
    assert await handler._time_zone(interaction()) == "UTC"
    assert await handler._time_zone(guild_interaction(7)) == "Asia/Tokyo"


@pytest.mark.asyncio
async def test_an_untouched_time_inside_a_clock_change_hour_can_still_be_saved():
    service = EventSchedulerService()
    handler = EventHandler(service, Mock(), {7}, guild_configuration_service=zone_settings("America/New_York"))
    # 01:30 local time happens twice on 2099-11-01; this is the second one.
    ambiguous = datetime(2099, 11, 1, 6, 30, tzinfo=UTC)
    await service.schedule_event(123, ambiguous, ["everyone"], "Bear Trap")
    (event,) = await service.get_events_for_channel(123)
    view = EventListView(handler, 7, 123, [event], True)
    clicked = guild_interaction(7)
    clicked.data = {"custom_id": f"event:edit:{event.id}"}
    await view.edit.callback(clicked)
    form = clicked.response.send_modal.call_args.args[0]
    kept = await submit(form, in_guild(), when=form.when.default, message="Bear Trap, bring heroes")
    assert kept["view"].event.event_time == ambiguous

    # Typing that time anew cannot say which of the two is meant.
    retyped = await submit(form, in_guild(), when="2099-11-01 01:31")
    assert retyped["embed"].title == "That time comes twice that day"


@pytest.mark.parametrize(
    "message",
    [
        "# Bear Trap\nBring heroes", "> quoted\nmore", "Meet in <#555>\nat 19:00", "<@&7> get ready\nnow",
        "**Bear\nTrap** soon", "Castle <t:1798659000:R>\nBring heroes", "See </reminders:5>", "[Guide](https://a.b)\nread it",
    ],
)
def test_a_first_line_that_a_title_would_show_as_typed_stays_in_the_text(message):
    assert split_title(message) == (None, message)


def test_a_plain_first_line_is_the_title():
    assert split_title("#1 rally: **Bear Trap**\nBring heroes") == ("#1 rally: **Bear Trap**", "Bring heroes")


@pytest.mark.asyncio
async def test_long_lists_stay_reachable_and_edit_and_cancel_use_stable_ids():
    service = EventSchedulerService()
    handler = EventHandler(service, Mock(), {7})
    time = datetime(2099, 1, 1, 12, 0, tzinfo=UTC)
    for index in range(26):
        await service.schedule_event(123, time + timedelta(hours=index), ["everyone"], "x" * 1900)
    events = await service.get_events_for_channel(123)
    view = EventListView(handler, 7, 123, events, True)
    # No Previous/Next: the menu and the three actions are all there is, one of them coloured.
    assert labels(view) == ["Choose a reminder", "Create reminder", "Edit reminder", "Cancel reminder"]
    assert [item.style for item in view.children[1:]] == [
        discord.ButtonStyle.primary, discord.ButtonStyle.secondary, discord.ButtonStyle.secondary,
    ]
    # More than a menu holds: 23 reminders and an entry that opens the rest.
    options = view.select_event.options
    assert len(options) == 24 and options[-1].label == "Later reminders (24–26)"
    assert all(len(option.label) <= 100 for option in options)
    assert len(view.embed()) < 6000 and view.embed().footer.text is None
    view.select_event._values = [options[-1].value]
    await view.select_event.callback(interaction())
    assert view.index == 23
    assert [option.label for option in view.select_event.options][0] == "Earlier reminders (1–23)"
    assert len(view.select_event.options) == 4
    view.select_event._values = [str(events[25].id)]
    await view.select_event.callback(interaction())
    assert view.index == 25 and view.embed().title == "Reminder #26"
    view.index = 0
    view._refresh_controls()
    opened = interaction(custom_id=f"event:edit:{events[0].id}")
    await view.edit.callback(opened)
    modal = opened.response.send_modal.call_args.args[0]
    assert field_label(modal, modal.when) == "Date and time (UTC)" and modal.when.default == "2099-01-01 12:00"
    preview = (await submit(modal, interaction(), when="2099-01-03 12:00", message="Edited"))["view"]
    assert preview.event.id == events[0].id
    assert preview.event.event_time == datetime(2099, 1, 3, 12, 0, tzinfo=UTC)
    await service.cancel_event(123, events[0].id)
    too_late = interaction()
    too_late.response.is_done.return_value = True
    await preview.save.callback(too_late)
    assert too_late.followup.send.call_args.kwargs["embed"].title == "This reminder is over"
    assert len(await service.get_events_for_channel(123)) == 25
    stale = interaction(custom_id=f"event:cancel:{events[0].id}")
    await view.cancel.callback(stale)
    stale_prompt = stale.response.send_message.call_args.kwargs["view"]
    await stale_prompt.confirm_button.callback(interaction())
    # The stale first card must not cancel its new neighbor.
    assert len(await service.get_events_for_channel(123)) == 25
    view.index = 1
    cancelled_id = events[1].id
    opened = interaction(custom_id=f"event:cancel:{cancelled_id}")
    await view.cancel.callback(opened)
    assert len(await service.get_events_for_channel(123)) == 25  # Nothing happens before confirming.
    prompt_kwargs = opened.response.send_message.call_args.kwargs
    assert prompt_kwargs["ephemeral"]
    assert prompt_kwargs["embed"].title.startswith("Cancel “xxx")
    prompt = prompt_kwargs["view"]
    assert [item.label for item in prompt.children] == ["Cancel reminder", "Keep"]
    assert not await prompt.interaction_check(interaction(8))
    confirmed = interaction()
    await prompt.confirm_button.callback(confirmed)
    assert confirmed.edit_original_response.call_args.kwargs["embed"].title == "Reminder cancelled"
    await prompt.confirm_button.callback(interaction())  # A used prompt cannot cancel twice.
    assert len(await service.get_events_for_channel(123)) == 24
    assert cancelled_id not in [event.id for event in await service.get_events_for_channel(123)]
    assert cancelled_id not in [event.id for event in view.events]
    # 24 fit one menu again, without the "earlier/later" entries.
    assert len(view.select_event.options) == 24
    assert not any(option.value.startswith("page:") for option in view.select_event.options)

    kept = interaction(custom_id=f"event:cancel:{view.events[0].id}")
    await view.cancel.callback(kept)
    keep_click = interaction()
    await kept.response.send_message.call_args.kwargs["view"].keep_button.callback(keep_click)
    assert keep_click.response.edit_message.call_args.kwargs["embed"].title == "Reminder kept"
    assert len(await service.get_events_for_channel(123)) == 24


@pytest.mark.asyncio
async def test_managers_are_resolved_by_access_policy_and_there_is_one_command():
    import discord
    from discord.ext import commands

    service = EventSchedulerService()
    handler = EventHandler(service, Mock(), {7})
    member = guild_interaction(manage_guild=False)
    await handler.open_reminder_form(member)
    member.response.send_modal.assert_not_awaited()
    assert "Manage Server" in member.response.send_message.call_args.kwargs["embed"].description
    manager = guild_interaction(manage_guild=True)
    await handler.open_reminder_form(manager)
    manager.response.send_modal.assert_awaited_once()

    bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
    EventHandler(service, bot, {7}).register_commands()
    # Creating, editing and cancelling are buttons of /reminders.
    assert bot.tree.get_command("remind") is None and bot.tree.get_command("cancel") is None
    command = bot.tree.get_command("reminders")
    assert command.default_permissions is None and command.parameters == []
    assert len(command.description) <= 100
    await bot.close()


@pytest.mark.asyncio
async def test_saved_reminders_record_guild_and_creator():
    service = SimpleNamespace(schedule_event=AsyncMock(return_value=True))
    handler = EventHandler(service, Mock(), {8})
    sent = await draft(handler, in_guild(8), when="01.02.2099 18:30", roles=[EVERYONE])
    await sent["view"].save.callback(in_guild(8))
    assert service.schedule_event.call_args.args == (
        123, datetime(2099, 2, 1, 18, 30, tzinfo=UTC), ["everyone"], "Bear Trap", None,
    )
    assert service.schedule_event.call_args.kwargs == {"guild_id": 10, "created_by_user_id": 8}

    service.schedule_event.side_effect = RuntimeError("database unavailable")
    preview = (await draft(handler, in_guild(8)))["view"]
    failed = in_guild(8)
    failed.response.is_done = Mock(return_value=True)
    await preview.save.callback(failed)
    said = failed.followup.send.call_args.kwargs
    assert said["ephemeral"] and said["embed"].title == "The reminder was not saved"
    assert said["embed"].description == "Something failed on my side. Press **Save reminder** again in a minute."
    assert not preview.saving  # The draft can be saved again.

    # Its time passed while the preview was open: nothing was "over", so that is not said.
    service.schedule_event = AsyncMock(return_value=False)
    object.__setattr__(preview.event, "event_time", datetime(2020, 1, 1, tzinfo=UTC))
    late = in_guild(8)
    late.response.is_done = Mock(return_value=True)
    await preview.save.callback(late)
    assert late.followup.send.call_args.kwargs["embed"].description.startswith("Its time passed while")


@pytest.mark.asyncio
async def test_the_panel_is_private_and_in_the_readers_language():
    service = SimpleNamespace(get_events_for_channel=AsyncMock(side_effect=RuntimeError("db down")))
    handler = EventHandler(service, Mock(), {7})
    failed = guild_interaction()
    failed.response.is_done = Mock(return_value=True)
    await handler._handle_list_events(failed)
    assert failed.response.defer.call_args.kwargs["ephemeral"]
    sent = failed.followup.send.call_args.kwargs
    assert sent["ephemeral"] and sent["embed"].title == "The reminders did not load"
    assert sent["embed"].description == "Try again in a minute."

    time = datetime(2099, 1, 1, 12, 0, tzinfo=UTC)
    service.get_events_for_channel = AsyncMock(return_value=[
        ScheduledEvent(
            # What CockroachDB numbers rows with: no one reads it, so no one is shown it.
            id=1030584221846011905, event_time=time, role_names=["Officers"], message="Bear Trap",
            last_sent_at=time - timedelta(days=1), last_error="Missing permission to send messages in this channel.",
        ),
    ])
    member = guild_interaction()
    member.locale = UK
    await handler._handle_list_events(member)
    # Nothing is posted in the channel, with reminders as without them.
    member.followup.send.assert_not_awaited()
    member.response.defer.assert_awaited_once_with(thinking=True, ephemeral=True)
    sent = member.edit_original_response.call_args.kwargs
    # A private message can be changed for 15 minutes only.
    assert sent["view"].timeout == 840 and sent["view"].message is member.edit_original_response.return_value
    # Members can browse but get no buttons to manage reminders.
    assert labels(sent["view"]) == ["Оберіть нагадування"]
    assert sent["view"].select_event.options[0].label == "#1 Bear Trap"
    stamp = int(time.timestamp())
    assert sent["embed"].title == "Bear Trap" and sent["embed"].description == (
        f"Наступний раз: <t:{stamp}:F>, згадує @Officers\n"
        "Минулого разу не вдалося: я не можу писати в цьому каналі"
    )
    # A single reminder has its picture too.
    assert sent["embed"].image.url == "attachment://reminders.png"
    assert [file.filename for file in sent["attachments"]] == ["reminders.png"]
    assert sent["attachments"][0].fp.read(8) == b"\x89PNG\r\n\x1a\n"
    (row,) = sent["view"].card_rows()
    assert (row.number, row.title, row.targets, row.has_problem) == (1, "Bear Trap", "@Officers", True)

    manager = guild_interaction(manage_guild=True)
    await handler._handle_list_events(manager)
    assert labels(manager.edit_original_response.call_args.kwargs["view"]) == [
        "Choose a reminder", "Create reminder", "Edit reminder", "Cancel reminder",
    ]


def ping(event_id=9, *titles, **changes):
    """The reminder of an event ping, as the scheduler hands it out."""
    start = datetime(2099, 1, 1, 12, 0, tzinfo=UTC)
    details = json.dumps({"tz": "UTC", "events": [
        {"slot": "x", "title": title, "category": "WAR", "start": start.isoformat()} for title in titles
    ]})
    return ScheduledEvent(**{
        "id": event_id, "event_time": start - timedelta(minutes=10), "role_names": ["everyone"],
        "message": f"⏰ {titles[0]} starts at 14:00 (Europe/Kyiv) · <t:{int(start.timestamp())}:R>",
        "channel_id": 123, "from_calendar": True, "calendar_details": details, "expires_at": start,
    } | changes)


@pytest.mark.asyncio
async def test_an_event_ping_is_named_by_its_events_and_only_cancelled_here():
    handler = EventHandler(EventSchedulerService(), Mock(), {7})
    written = ScheduledEvent(
        id=1, event_time=datetime(2099, 1, 2, tzinfo=UTC), role_names=[NO_PING],
        message="**Alliance tech**: donate <t:1798659000:R>\nEvery bit helps.",
    )
    panel = EventListView(handler, 7, 123, [ping(9, "Bear Trap 1"), written], True, guild=GUILD)
    panel.message = SimpleNamespace(edit=AsyncMock())
    # Nothing in a menu or a picture shows a code or an asterisk.
    assert [option.label for option in panel.select_event.options] == ["#1 Bear Trap 1 (event ping)", "#2 Alliance tech: donate"]
    assert [row.title for row in panel.card_rows()] == ["Bear Trap 1", "Alliance tech: donate"]
    # The ping is set elsewhere: no Edit, and the text says where.
    assert labels(panel) == ["Choose a reminder", "Create reminder", "Cancel this ping"]
    stamp = int((datetime(2099, 1, 1, 12, 0, tzinfo=UTC) - timedelta(minutes=10)).timestamp())
    embed = panel.embed()
    assert embed.title == "Bear Trap 1" and embed.description == (
        f"<t:{stamp}:F>, <t:{stamp}:R>, mentions @everyone\nSet under Event pings. Here you can cancel this one."
    )
    assert EventListView(handler, 8, 123, [ping(9, "Bear Trap 1")], False).embed().description.endswith("Set under Event pings.")
    ukrainian = EventListView(handler, 7, 123, [ping(9, "Bear Trap 1", "Castle Battle")], True, locale=UK)
    assert ukrainian.select_event.options[0].label == "#1 Bear Trap 1, Castle Battle (сповіщення про подію)"
    assert ukrainian.embed().description.endswith(
        "Налаштовано у «Сповіщеннях про події». Тут можна скасувати лише це сповіщення."
    )
    assert labels(ukrainian)[-1] == "Скасувати це сповіщення"

    clicked = interaction(custom_id="event:cancel:9")
    await panel.cancel.callback(clicked)
    asked = clicked.response.send_message.call_args.kwargs
    assert asked["embed"].title == "Cancel the ping for Bear Trap 1?"
    assert asked["embed"].description == "Only this ping is cancelled. The next ones go out as usual."
    assert [(item.label, item.style) for item in asked["view"].children] == [
        ("Cancel this ping", discord.ButtonStyle.danger), ("Keep", discord.ButtonStyle.secondary),
    ]
    clicked.locale = UK
    await panel.cancel.callback(clicked)
    asked = clicked.response.send_message.call_args.kwargs
    assert asked["embed"].title == "Скасувати сповіщення про Bear Trap 1?"
    assert asked["embed"].description == "Скасується лише це сповіщення. Наступні вийдуть, як завжди."

    # A press on an old panel, after the reminder at hand became a ping, opens no form either.
    handler._scheduler_service = SimpleNamespace(get_events_for_channel=AsyncMock(return_value=[ping(9, "Bear Trap 1")]))
    stale = interaction(custom_id="event:edit:9")
    await panel.edit.callback(stale)
    stale.response.send_modal.assert_not_awaited()
    assert stale.response.send_message.call_args.kwargs["embed"].title == "This reminder is over"


@pytest.mark.asyncio
async def test_commands_in_answers_can_be_pressed(monkeypatch):
    monkeypatch.setattr(command_mentions, "_IDS", {"reminders": 77})
    handler = EventHandler(EventSchedulerService(), Mock(), {7})
    gone = interaction()
    gone.locale = UK
    await handler._send_gone(gone)
    embed = gone.response.send_message.call_args.kwargs["embed"]
    assert (embed.title, embed.description) == ("Цього нагадування вже немає", "Актуальні нагадування: </reminders:77>.")

    elsewhere = interaction(channel_id=999)
    assert not await handler._can_manage(elsewhere, 7, 123)
    embed = elsewhere.response.send_message.call_args.kwargs["embed"]
    assert embed.title == "This reminder is in another channel" and "</reminders:77>" in embed.description


@pytest.mark.asyncio
async def test_a_channel_without_reminders_still_offers_create_and_fills_in_after_saving():
    service = EventSchedulerService()
    handler = EventHandler(service, Mock(), {7})

    member = guild_interaction()
    await handler._handle_list_events(member)
    shown = member.edit_original_response.call_args.kwargs
    assert shown["embed"].title == "No reminders in this channel" and "view" not in shown
    assert shown["embed"].description == "A server manager can create one."
    member.followup.send.assert_not_awaited()  # Nothing is posted in the channel.

    manager = guild_interaction(manage_guild=True)
    await handler._handle_list_events(manager)
    shown = manager.edit_original_response.call_args.kwargs
    panel = shown["view"]
    # The button says the rest.
    assert shown["embed"].description is None and labels(panel) == ["Create reminder"]
    manager.followup.send.assert_not_awaited()

    clicked = guild_interaction(manage_guild=True)
    await panel.create.callback(clicked)
    form = clicked.response.send_modal.call_args.args[0]
    sent = await submit(form, guild_interaction(manage_guild=True))
    await sent["view"].save.callback(guild_interaction(manage_guild=True))

    # The panel that was empty now shows the new reminder with all its controls.
    (event,) = await service.get_events_for_channel(123)
    redrawn = panel.message.edit.call_args.kwargs
    assert redrawn["embed"].title == "Bear Trap" and redrawn["view"] is panel
    assert labels(panel) == ["Choose a reminder", "Create reminder", "Edit reminder", "Cancel reminder"]

    # Cancelling the last one brings the empty state back, Create included.
    cancel_click = guild_interaction(manage_guild=True)
    cancel_click.data = {"custom_id": f"event:cancel:{event.id}"}
    await panel.cancel.callback(cancel_click)
    await cancel_click.response.send_message.call_args.kwargs["view"].confirm_button.callback(
        guild_interaction(manage_guild=True)
    )
    redrawn = panel.message.edit.call_args.kwargs
    assert redrawn["embed"].title == "No reminders in this channel" and redrawn["attachments"] == []
    assert labels(panel) == ["Create reminder"]


@pytest.mark.asyncio
async def test_saving_from_the_panel_selects_the_saved_reminder_and_survives_a_failed_reload():
    service = EventSchedulerService()
    handler = EventHandler(service, Mock(), {7})
    time = datetime(2099, 1, 1, 12, 0, tzinfo=UTC)
    await service.schedule_event(123, time, ["everyone"], "First")
    panel = EventListView(handler, 7, 123, await service.get_events_for_channel(123), True)
    panel.message = SimpleNamespace(edit=AsyncMock())

    sent = await draft(handler, interaction(), when="2099-06-01 09:00", message="Second", panel=panel)
    await sent["view"].save.callback(interaction())
    assert [event.message for event in panel.events] == ["First", "Second"] and panel.index == 1
    assert panel.message.edit.call_args.kwargs["embed"].title == "Second"

    # A reload that fails leaves the panel as it was instead of raising into the save.
    handler._scheduler_service = SimpleNamespace(get_events_for_channel=AsyncMock(side_effect=RuntimeError("db")))
    await panel.reload()
    assert len(panel.events) == 2


@pytest.mark.asyncio
async def test_reminder_dashboard_follows_the_selection_and_falls_back_to_text(monkeypatch):
    time = datetime(2099, 1, 1, 12, 0, tzinfo=UTC)
    events = [
        ScheduledEvent(
            id=index, event_time=time + timedelta(days=index), role_names=[], message=f"Reminder {index}",
            repeat_every_days=7 if index == 2 else None, last_sent_at=None, last_error=None,
        )
        for index in (1, 2, 3)
    ]
    selections = []

    def fake_render(rows, now, *, selected=0):
        selections.append((len(rows), selected))
        return b"\x89PNG\r\n\x1a\n card"

    monkeypatch.setattr("services.reminder_card_renderer.render_reminders_card", fake_render)
    view = EventListView(EventHandler(EventSchedulerService(), Mock(), {7}), 7, 123, events, True)

    click = interaction()
    view.select_event._values = ["2"]
    await view.select_event.callback(click)
    click.response.defer.assert_awaited_once()  # A picture may take longer than Discord waits.
    edited = click.edit_original_response.call_args.kwargs
    # The panel is edited through its last press: the first one's right to it ends in 15 minutes.
    assert view.message is click.edit_original_response.return_value
    # Every selection redraws the card with that reminder highlighted and replaces the attachment.
    assert selections == [(3, 1)]
    assert [file.filename for file in edited["attachments"]] == ["reminders.png"]
    assert edited["embed"].title == "Reminder 2" and edited["embed"].image.url == "attachment://reminders.png"
    # The picture says how often it repeats; the text only what the picture lacks.
    stamp = int(events[1].event_time.timestamp())
    assert edited["embed"].description == f"Next time: <t:{stamp}:F>, mentions @everyone" and not edited["embed"].fields
    assert [option.default for option in view.select_event.options] == [False, True, False]

    def broken(rows, now, *, selected=0):
        raise RuntimeError("no font")

    monkeypatch.setattr("services.reminder_card_renderer.render_reminders_card", broken)
    click = interaction()
    await view.select_event.callback(click)
    edited = click.edit_original_response.call_args.kwargs
    assert edited["attachments"] == [] and edited["embed"].image.url is None
    assert edited["embed"].description == f"Next time: <t:{stamp}:F>, every 7 days, mentions @everyone"


@pytest.mark.parametrize(
    ("last_error", "locale", "text"),
    [
        (None, None, "Next time: <t:{0}:F>, mentions nobody"),
        ("Missing Permissions", None, "Next time: <t:{0}:F>, every 2 days, mentions nobody\nLast time it went wrong: "),
        ("Missing Permissions", UK, "Наступний раз: <t:{0}:F>, кожні 2 дні, нікого не згадує\nМинулого разу не вдалося: "),
    ],
)
def test_a_repeating_reminder_that_failed_says_that_it_repeats(last_error, locale, text):
    """The picture has the word "problem" where it has "every 2 days" otherwise."""
    time = datetime(2099, 1, 1, 12, 0, tzinfo=UTC)
    event = ScheduledEvent(
        id=1, event_time=time, role_names=[NO_PING], message="Bear Trap", repeat_every_days=2, last_error=last_error
    )
    view = EventListView(EventHandler(EventSchedulerService(), Mock(), {7}), 7, 123, [event], True, locale=locale)
    assert view.embed(with_card=True).description.startswith(text.format(int(time.timestamp())))


@pytest.mark.asyncio
async def test_the_panel_shows_a_reminders_text_once():
    time = datetime(2099, 1, 1, 12, 0, tzinfo=UTC)

    def panel(message, **changes):
        event = ScheduledEvent(id=1, event_time=time, role_names=[NO_PING], message=message, **changes)
        view = EventListView(EventHandler(EventSchedulerService(), Mock(), {7}), 7, 123, [event], True, locale=UK)
        return view.embed(with_card=False)

    # The first line is the title, the rest stands under it.
    embed = panel("Bear Trap 1\nBring **infantry**.\nNo solo rallies.", repeat_every_days=2)
    when = f"Наступний раз: <t:{int(time.timestamp())}:F>"
    assert embed.title == "Bear Trap 1" and embed.description == (
        f"Bring **infantry**.\nNo solo rallies.\n\n{when}, кожні 2 дні, нікого не згадує"
    )
    assert panel("Bear Trap 1").description == f"{when}, нікого не згадує"
    # A first line too long for a title: the whole text is read below.
    long = "Bear Trap 1 opens, " * 8
    embed = panel(long)
    assert embed.title == "Нагадування #1" and embed.description.startswith(long.strip() + "\n\n")


@pytest.mark.asyncio
async def test_cancelling_speaks_the_readers_language_and_keeps_the_next_reminder_in_view():
    service = EventSchedulerService()
    handler = EventHandler(service, Mock(), {7})
    time = datetime(2099, 1, 1, 12, 0, tzinfo=UTC)
    await service.schedule_event(123, time, ["everyone"], "First")
    await service.schedule_event(123, time + timedelta(days=1), ["everyone"], "Second\nBring infantry.")
    events = await service.get_events_for_channel(123)
    panel = EventListView(handler, 7, 123, events, True, locale=UK)
    panel.message = SimpleNamespace(edit=AsyncMock())

    clicked = interaction(custom_id=f"event:cancel:{events[0].id}")
    clicked.locale = UK
    await panel.cancel.callback(clicked)
    asked = clicked.response.send_message.call_args.kwargs
    assert asked["embed"].title == "Скасувати «First»?"
    assert asked["embed"].description == "Нагадування більше не надійде, і повернути його не можна."
    assert [item.label for item in asked["view"].children] == ["Скасувати нагадування", "Залишити"]

    confirmed = interaction()
    confirmed.locale = UK
    await asked["view"].confirm_button.callback(confirmed)
    done = confirmed.edit_original_response.call_args.kwargs["embed"]
    assert (done.title, done.description) == ("Нагадування скасовано", "«First» не вийде.")
    # The confirmation says it: the panel only shows what is left.
    shown = panel.message.edit.call_args.kwargs["embed"]
    assert shown.title == "Second" and shown.description.startswith("Bring infantry.\n\nНаступний раз: ")

    # A database that does not answer: said in red, and nothing changes.
    handler._scheduler_service = SimpleNamespace(cancel_event=AsyncMock(side_effect=RuntimeError("db")))
    clicked = interaction(custom_id=f"event:cancel:{events[1].id}")
    await panel.cancel.callback(clicked)
    failed = interaction()
    await clicked.response.send_message.call_args.kwargs["view"].confirm_button.callback(failed)
    said = failed.edit_original_response.call_args.kwargs["embed"]
    assert said.title == "The reminder was not cancelled" and said.description == "Try again in a minute."
    assert [event.message for event in panel.events] == ["Second\nBring infantry."]


@pytest.mark.asyncio
async def test_the_preview_warns_that_a_repeat_keeps_its_utc_time():
    handler = EventHandler(EventSchedulerService(), Mock(), {7})

    async def said(repeat, time_zone, locale=None):
        return (await draft(handler, in_guild(locale=locale), repeat=repeat, time_zone=time_zone))["embed"].description

    # Nothing moves for a reminder that comes once, or where the clocks are never changed.
    assert "clocks" not in await said("", "Europe/Kyiv") + await said("2", "UTC") + await said("2", "Asia/Tokyo")
    assert (await said("2", "Europe/Kyiv")).endswith(
        " (18:30 Europe/Kyiv), then every 2 days\n"
        "It keeps its UTC time: when the clocks change, it comes an hour earlier or later."
    )
    ukrainian = await said("1", "Europe/Kyiv", UK)
    assert ukrainian.startswith("Вийде <t:") and " (18:30 Europe/Kyiv), далі щодня\nЧас за UTC не змінюється" in ukrainian


@pytest.mark.asyncio
async def test_a_manager_who_cannot_ping_everyone_saves_a_reminder_without_a_ping():
    service = EventSchedulerService()
    handler = EventHandler(service, Mock(), {7})
    quiet = discord.Permissions(view_channel=True, send_messages=True)
    sent = await draft(handler, in_guild(permissions=quiet), roles=[EVERYONE])
    preview = sent["view"]
    assert preview.event.role_names == [NO_PING] and sent["content"] == "Bear Trap"
    assert sent["embed"].description.endswith(
        "You may not mention @everyone in this channel, so the reminder is posted without that mention."
    )

    await preview.save.callback(in_guild(permissions=quiet))
    (saved,) = await service.get_events_for_channel(123)
    assert saved.role_names == [NO_PING]
    mentions, allowed, missing = handler._resolve_mentions(None, saved.role_names)
    assert (mentions, allowed.everyone, allowed.roles, missing) == ("", False, False, [])


@pytest.mark.asyncio
async def test_the_preview_says_when_the_bot_may_not_mention_the_role():
    handler = EventHandler(EventSchedulerService(), Mock(), {7})
    may = discord.Permissions(view_channel=True, send_messages=True)
    closed = role(66, "Council", mentionable=False)
    guild = SimpleNamespace(id=10, me=object(), roles=[EVERYONE, OFFICERS, closed])

    async def said(*roles):
        author = in_guild(guild=guild)
        author.channel = SimpleNamespace(permissions_for=lambda me: may)
        return (await draft(handler, author, roles=roles))["embed"].description

    assert "nobody is notified" in await said(EVERYONE) and "nobody is notified" in await said(closed)
    # Anyone may mention this one.
    assert "nobody is notified" not in await said(OFFICERS)


@pytest.mark.asyncio
async def test_a_manager_cannot_schedule_posts_where_they_cannot_write():
    service = EventSchedulerService()
    handler = EventHandler(service, Mock(), {7})
    read_only = in_guild(permissions=discord.Permissions(view_channel=True, mention_everyone=True))
    sent = await draft(handler, read_only)
    assert sent["embed"].title == "You can't post in this channel"

    # Losing the right between the preview and Save stops the save.
    preview = (await draft(handler, in_guild(), roles=[EVERYONE]))["view"]
    demoted = in_guild(permissions=discord.Permissions(view_channel=True, send_messages=True))
    await preview.save.callback(demoted)
    said = demoted.response.send_message.call_args.kwargs["embed"]
    assert said.title == "The reminder was not saved" and "permissions in this channel changed" in said.description
    assert await service.get_events_for_channel(123) == []


@pytest.mark.asyncio
async def test_an_editor_who_cannot_ping_turns_the_ping_off_only_after_seeing_it():
    service = EventSchedulerService()
    handler = EventHandler(service, Mock(), {7})
    await service.schedule_event(123, datetime(2099, 1, 1, 12, 0, tzinfo=UTC), ["everyone"], "Old")
    (event,) = await service.get_events_for_channel(123)
    quiet = discord.Permissions(view_channel=True, send_messages=True)
    sent = await draft(handler, in_guild(permissions=quiet), event=event)
    assert sent["view"].event.role_names == [NO_PING]
    assert "You may not mention @everyone in this channel" in sent["embed"].description

    await sent["view"].save.callback(in_guild(permissions=quiet))
    (edited,) = await service.get_events_for_channel(123)
    assert edited.id == event.id and edited.message == "Bear Trap" and edited.role_names == [NO_PING]


@pytest.mark.asyncio
async def test_mentionable_roles_stay_pinged_for_editors_without_the_everyone_right():
    handler = EventHandler(EventSchedulerService(), Mock(), {7})
    guild = SimpleNamespace(roles=[
        SimpleNamespace(id=1, name="R4", mentionable=True, is_default=lambda: False),
        SimpleNamespace(id=2, name="Officers", mentionable=False, is_default=lambda: False),
    ])
    editor = interaction(permissions=discord.Permissions(view_channel=True, send_messages=True))
    editor.guild = guild
    assert handler._author_targets(editor, ["R4", "Officers", "@here"]) == (None, ["R4"], ["Officers", "@here"])
    editor.permissions = CAN_PING
    assert handler._author_targets(editor, ["R4", "Officers", "@here"]) == (None, ["R4", "Officers", "@here"], [])


@pytest.mark.asyncio
async def test_event_pings_open_from_the_reminders_panel_for_anyone():
    service = EventSchedulerService()
    handler = EventHandler(service, Mock(), {7})
    handler.open_pings_panel = AsyncMock()
    await service.schedule_event(123, datetime(2099, 1, 1, 12, 0, tzinfo=UTC), ["everyone"], "Bear")
    events = await service.get_events_for_channel(123)

    manager = EventListView(handler, 7, 123, events, True, pings=True)
    assert labels(manager) == ["Choose a reminder", "Create reminder", "Edit reminder", "Cancel reminder", "Event pings"]
    member = EventListView(handler, 7, 123, events, False, pings=True)
    assert labels(member) == ["Choose a reminder", "Event pings"]
    assert labels(EventListView(handler, 7, 123, [], False, pings=True)) == ["Event pings"]

    pressed = interaction(custom_id="calendar:pings")
    assert await member.interaction_check(pressed)
    await member.pings_button.callback(pressed)
    handler.open_pings_panel.assert_awaited_once_with(pressed)

    # /reminders offers it in a server when the bot has event pings.
    opened = guild_interaction(7)
    await handler._handle_list_events(opened)
    assert "Event pings" in labels(opened.edit_original_response.call_args.kwargs["view"])
    handler.open_pings_panel = None
    plain = guild_interaction(7)
    await handler._handle_list_events(plain)
    assert "Event pings" not in labels(plain.edit_original_response.call_args.kwargs["view"])
    # A press on a panel from before that: said, not ignored.
    late = interaction(custom_id="calendar:pings")
    await member.pings_button.callback(late)
    assert late.response.send_message.call_args.kwargs["embed"].title == "Event pings are not available now"
