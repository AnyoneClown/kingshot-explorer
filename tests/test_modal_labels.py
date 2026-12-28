"""Every form the bot opens puts each input under a ``discord.ui.Label``.

discord.py 2.6 deprecates a text input's own label: the text above the field is now a
component of its own (type 18) that holds the input. These tests pin what each form
sends Discord, in English and Ukrainian, and that a submitted form is read back
through discord.py's own code into the inputs the handlers read.
"""

from datetime import datetime, UTC
from types import SimpleNamespace

import discord
import pytest
from discord.app_commands import Namespace

from handlers.calendar_pings import BearTrapModal
from handlers.event_handler import EventForm
from handlers.gift_panel import AddPlayerModal, SubmitCodeModal
from handlers.gift_roster import PlayerSearchModal
from handlers.guild_config_handler import TimeZoneForm
from handlers.server_setup import Draft, SetupForm
from tests.test_view_internals import PANELS

EN, UK = discord.Locale.american_english, discord.Locale.ukrainian
NOW = datetime(2026, 12, 10, 10, tzinfo=UTC)


def _bear_trap_view(locale):
    return SimpleNamespace(locale=locale, service=SimpleNamespace(now=lambda: NOW), bear_traps=[], time_zone="UTC")


# Each form: how to open it, the inputs its on_submit reads, and its labels in English and Ukrainian.
FORMS = {
    "gift_panel.AddPlayerModal": (
        lambda locale: AddPlayerModal(handler=None, locale=locale),
        lambda form: [form.player_ids],
        ["Governor ID"],
        ["ID правителя"],
    ),
    "gift_panel.SubmitCodeModal": (
        lambda locale: SubmitCodeModal(handler=None, locale=locale),
        lambda form: [form.code],
        ["Gift code"],
        ["Подарунковий код"],
    ),
    "gift_roster.PlayerSearchModal": (
        lambda locale: PlayerSearchModal(SimpleNamespace(locale=locale, query="")),
        lambda form: [form.query],
        ["Player name or ID (empty shows everyone)"],
        ["Ім'я або ID (порожнє поле показує всіх)"],
    ),
    # The kingdom alone; with its menus the form is checked in tests/test_server_setup.py.
    "server_setup.SetupForm": (
        lambda locale: SetupForm(None, Draft(kingdom_only=True), None, locale=locale),
        lambda form: [form.kingdom],
        ["Kingdom number"],
        ["Номер королівства"],
    ),
    "guild_config_handler.TimeZoneForm": (
        lambda locale: TimeZoneForm(None, locale=locale),
        lambda form: [form.time_zone],
        ["City or offset"],
        ["Місто або різниця з UTC"],
    ),
    "calendar_pings.BearTrapModal": (
        lambda locale: BearTrapModal(_bear_trap_view(locale)),
        lambda form: [form.inputs[1], form.inputs[2]],
        ["Bear Trap 1: next opening (UTC, game time)", "Bear Trap 2: next opening (UTC, game time)"],
        ["Bear Trap 1: наступне відкриття (UTC)", "Bear Trap 2: наступне відкриття (UTC)"],
    ),
    "event_handler.EventForm": (
        lambda locale: EventForm(None, 7, 123, locale=locale),
        lambda form: [form.when, form.message_input, form.roles, form.repeat],
        ["Date and time (UTC)", "Reminder message", "Who to mention (empty: nobody)", "Repeat every N days (empty: once)"],
        ["Дата й час (UTC)", "Текст нагадування", "Кого згадати (порожньо — нікого)", "Повтор кожні N днів (порожньо — один раз)"],
    ),
}

CASES = [(name, locale) for name in sorted(FORMS) for locale in (EN, UK)]


def test_every_form_in_the_handlers_is_checked_here():
    assert {name for name, cls in PANELS.items() if issubclass(cls, discord.ui.Modal)} == set(FORMS)


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "locale"), CASES, ids=[f"{name}-{locale.value}" for name, locale in CASES])
async def test_each_input_is_sent_under_a_label_in_the_readers_language(name, locale):
    open_form, inputs, english, ukrainian = FORMS[name]
    form = open_form(locale)

    components = form.to_dict()["components"]
    assert [component["type"] for component in components] == [discord.ComponentType.label.value] * len(components)
    assert [component["label"] for component in components] == (ukrainian if locale is UK else english)
    assert all(len(component["label"]) <= 45 for component in components)
    # The input inside carries no label of its own, and it is the one on_submit reads.
    assert [component["component"]["type"] for component in components] == [field.type.value for field in inputs(form)]
    assert {component["component"]["type"] for component in components} <= {4, 6}  # a text, a role menu
    assert all(component["component"].get("label") is None for component in components)
    assert [item.component for item in form.children] == inputs(form)


@pytest.mark.asyncio
@pytest.mark.parametrize("name", sorted(FORMS))
async def test_a_submitted_form_fills_the_inputs_the_handler_reads(name):
    open_form, inputs, _, _ = FORMS[name]
    form = open_form(EN)
    # What Discord sends back on submit: each label with the value of the input it holds.
    texts = [field for field in inputs(form) if isinstance(field, discord.ui.TextInput)]
    submitted = [
        {"type": 18, "id": number, "component": {"type": 4, "custom_id": field.custom_id, "value": f"typed {number}"}}
        for number, field in enumerate(texts)
    ]

    form._refresh(SimpleNamespace(), submitted, {})

    assert [field.value for field in texts] == [f"typed {number}" for number in range(len(submitted))]


@pytest.mark.asyncio
async def test_a_submitted_role_menu_gives_the_roles_picked():
    form = EventForm(None, 7, 123)
    everyone = {"id": "10", "name": "@everyone", "permissions": "0", "position": 0, "color": 0,
                "colors": {"primary_color": 0}, "hoist": False, "managed": False, "mentionable": False, "flags": 0}
    sender = SimpleNamespace(guild=SimpleNamespace(id=10), guild_id=10, _state=None, _client=None)
    form._refresh(
        sender,
        [{"type": 18, "id": 1, "component": {"type": 6, "id": 2, "custom_id": form.roles.custom_id, "values": ["10"]}}],
        Namespace._get_resolved_items(sender, {"roles": {"10": everyone}}),
    )

    # The @everyone role of the menu is stored by the name reminders have always used.
    assert form._targets() == ["everyone"]
    assert EventForm(None, 7, 123)._targets() == ["nobody"]
