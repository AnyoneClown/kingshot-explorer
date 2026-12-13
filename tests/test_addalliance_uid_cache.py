import asyncio
from types import SimpleNamespace

from handlers.gift_code_handler import GiftCodeHandler
from services.player_registry_service import RegistrationOutcome


class FakeResponse:
    def __init__(self):
        self.deferred = None

    async def defer(self, *, thinking=False, ephemeral=False):
        self.deferred = (thinking, ephemeral)


class FakeFollowup:
    def __init__(self):
        self.messages = []

    async def send(self, content=None, **kwargs):
        self.messages.append({"content": content, **kwargs})


class FakeInteraction:
    def __init__(self):
        self.guild_id = 999
        self.user = SimpleNamespace(
            id=111,
            name="tester",
            discriminator="0",
            display_name="Tester",
        )
        self.response = FakeResponse()
        self.followup = FakeFollowup()
        # The private reply: progress lines, then the result or the refusal.
        self.edits = []
        self.shown_embed = None

    async def edit_original_response(self, **kwargs):
        self.edits.append(kwargs)
        if "embed" in kwargs:
            self.shown_embed = kwargs["embed"]


class FakeTrackingService:
    def __init__(self):
        self.tracked_users = []

    async def track_user(self, **kwargs):
        self.tracked_users.append(kwargs)


class FakeRegistryService:
    def __init__(self, cached_by_uid=None):
        self.cached_by_uid = cached_by_uid or {}
        self.added_players = []
        self.added_player_batches = []

    async def get_registered_player_by_uid(self, player_uid):
        return self.cached_by_uid.get(str(player_uid))

    async def get_registered_players_by_uids(self, player_uids):
        return {
            str(player_uid): self.cached_by_uid[str(player_uid)]
            for player_uid in player_uids
            if str(player_uid) in self.cached_by_uid
        }

    async def register_players(self, profiles, **kwargs):
        # An import has no personal cap; the accounts belong to the server it ran in,
        # whose limit the registry applies.
        assert set(kwargs) == {"added_by_user_id", "added_in_guild_id", "enable_existing"}
        assert kwargs["added_by_user_id"] == 111 and kwargs["enable_existing"] is True
        self.added_player_batches.append(profiles)
        self.added_players.extend(profiles)
        # The UID cache is the gift-code list itself, so a cached account is already on it.
        listed = {str(player.player_id): player for player in self.cached_by_uid.values()}
        outcome = RegistrationOutcome()
        for profile in profiles:
            player = listed.get(profile["player_id"])
            if player is None:
                outcome.added.append(profile["player_id"])
                continue
            outcome.already_registered.append(profile["player_id"])
            # Unless a test says otherwise, the cached accounts are this server's own.
            if getattr(player, "here", True):
                outcome.already_here.append(profile["player_id"])
            if not player.enabled:
                outcome.reenabled.append(profile["player_id"])
        return outcome


class FakeKingshotDataService:
    def __init__(self, alliance_payload, profiles_by_uid=None):
        self.alliance_payload = alliance_payload
        self.profiles_by_uid = profiles_by_uid or {}
        self.player_calls = []
        self.full_alliance_calls = []

    async def get_alliance(self, aid, kid):
        return {"success": True, "data": self.alliance_payload}

    async def get_alliance_full(self, aid, kid):
        self.full_alliance_calls.append((aid, kid))
        full_members = []
        for member in self.alliance_payload.get("members", []):
            uid = str(member.get("uid"))
            full_member = dict(member)
            if uid in self.profiles_by_uid:
                full_member["player"] = self.profiles_by_uid[uid]
            full_members.append(full_member)
        return {"success": True, "data": {**self.alliance_payload, "members": full_members}}

    async def get_player(self, uid):
        self.player_calls.append(str(uid))
        profile = self.profiles_by_uid.get(str(uid))
        if profile is None:
            return {"success": True, "data": {"uid": uid, "fid": None}}
        return {"success": True, "data": profile}


async def no_active_codes():
    return {"success": True, "data": []}


def build_handler(registry, kingshot, mightpulse=None):
    return GiftCodeHandler(
        gift_code_service=SimpleNamespace(get_available_gift_codes=no_active_codes),
        player_info_service=SimpleNamespace(),
        bot=SimpleNamespace(),
        config=SimpleNamespace(),
        interaction_tracking_service=FakeTrackingService(),
        player_registry_service=registry,
        kingshot_data_service=kingshot,
        mightpulse_service=mightpulse,
    )


def test_addalliance_uses_cached_uid_without_resolving_profile():
    cached_player = SimpleNamespace(
        player_id="123456789",
        player_name="Cached Name",
        kingdom="830",
        castle_level="30",
        enabled=True,
    )
    registry = FakeRegistryService(cached_by_uid={"30669791": cached_player})
    kingshot = FakeKingshotDataService(
        alliance_payload={"name": "Test Alliance", "members": [{"uid": 30669791, "rank": 4}]}
    )
    handler = build_handler(registry, kingshot)
    interaction = FakeInteraction()

    asyncio.run(handler._handle_add_alliance_slash(interaction, aid="83900009", kid=830))

    assert kingshot.player_calls == []
    assert kingshot.full_alliance_calls == []
    # The cached fid is sent to the gift-code list without an API lookup.
    assert registry.added_players == [
        {
            "player_id": "123456789",
            "player_uid": "30669791",
            "player_name": "Cached Name",
            "kingdom": "830",
            "castle_level": "30",
        }
    ]
    embed = interaction.shown_embed
    assert embed.title == "ℹ️ Alliance already on the gift-code list"
    assert "The new accounts belong to this server: its managers manage them in `/giftadmin roster`" in embed.description
    assert [(field.name, field.value) for field in embed.fields] == [
        ("Already on this server's list (1)", "Kept as they are."),
    ]


def test_addalliance_resolves_uncached_uid_and_stores_uid_mapping():
    registry = FakeRegistryService()
    kingshot = FakeKingshotDataService(
        alliance_payload={"name": "Test Alliance", "members": [{"uid": 30669791, "rank": 4}]},
        profiles_by_uid={
            "30669791": {
                "uid": 30669791,
                "fid": 123456789,
                "name": "Resolved Name",
                "kid": 830,
                "stove_lv": 30,
            }
        },
    )
    handler = build_handler(registry, kingshot)
    interaction = FakeInteraction()

    asyncio.run(handler._handle_add_alliance_slash(interaction, aid="83900009", kid=830))

    assert kingshot.player_calls == ["30669791"]
    assert kingshot.full_alliance_calls == []
    assert len(registry.added_player_batches) == 1
    assert registry.added_players == [
        {
            "player_id": "123456789",
            "player_uid": "30669791",
            "player_name": "Resolved Name",
            "kingdom": "830",
            "castle_level": "30",
            # Looked up, and the profile has no uploaded photo.
            "avatar_url": "",
        }
    ]
    embed = interaction.shown_embed
    assert "Added 1 alliance member" in embed.title
    assert "The new accounts belong to this server: its managers manage them in `/giftadmin roster`" in embed.description
    assert [field.name for field in embed.fields] == ["Added (1)"]
    # The private reply showed each step before the result, and the result carries no
    # internal counters.
    assert interaction.response.deferred == (True, True)
    progress = [edit["content"] for edit in interaction.edits if edit.get("content")]
    assert progress == [
        "⏳ Reading the alliance's member list…",
        "⏳ Finding Governor IDs: 1 of 1 members looked up…",
        "⏳ Saving the accounts…",
    ]
    assert interaction.edits[-1]["content"] is None and embed.footer.text is None
    # Only one public line, without names or IDs.
    (note,) = interaction.followup.messages
    assert note["content"] == "📥 Imported 1 account from **Test Alliance** into this server's gift-code list."
    assert "ephemeral" not in note and "123456789" not in note["content"]


def test_import_progress_shows_new_steps_and_throttles_counts():
    from handlers.gift_alliances import import_progress

    interaction = FakeInteraction()
    progress = import_progress(interaction, every=3600)

    async def run():
        await progress("roster")
        await progress("ids", 1, 50)
        await progress("ids", 2, 50)
        await progress("saving", 50, 50)

    asyncio.run(run())
    assert [edit["content"] for edit in interaction.edits] == [
        "⏳ Reading the alliance's member list…",
        "⏳ Finding Governor IDs: 1 of 50 members looked up…",
        "⏳ Saving the accounts…",
    ]


def test_addalliance_only_resolves_cache_misses():
    cached_player = SimpleNamespace(
        player_id="123456789",
        player_name="Cached Name",
        kingdom="830",
        castle_level="30",
        enabled=True,
    )
    registry = FakeRegistryService(cached_by_uid={"30669791": cached_player})
    kingshot = FakeKingshotDataService(
        alliance_payload={
            "name": "Test Alliance",
            "members": [
                {"uid": 30669791, "rank": 4},
                {"uid": 30669792, "rank": 3},
            ],
        },
        profiles_by_uid={
            "30669792": {
                "uid": 30669792,
                "fid": 987654321,
                "name": "Missing Cache Name",
                "kid": 830,
                "stove_lv": 29,
            }
        },
    )
    handler = build_handler(registry, kingshot)
    interaction = FakeInteraction()

    asyncio.run(handler._handle_add_alliance_slash(interaction, aid="83900009", kid=830))

    assert kingshot.player_calls == ["30669792"]
    assert kingshot.full_alliance_calls == []
    assert len(registry.added_player_batches) == 1
    assert [player["player_id"] for player in registry.added_players] == ["123456789", "987654321"]
    assert registry.added_players[1] == {
        "player_id": "987654321",
        "player_uid": "30669792",
        "player_name": "Missing Cache Name",
        "kingdom": "830",
        "castle_level": "29",
        "avatar_url": "",
    }
    embed = interaction.shown_embed
    assert "Added 1 alliance member" in embed.title
    assert [field.name for field in embed.fields] == ["Added (1)", "Already on this server's list (1)"]


def test_addalliance_switches_a_cached_disabled_player_back_on():
    cached_player = SimpleNamespace(
        player_id="123456789",
        player_name="Cached Name",
        kingdom="830",
        castle_level="30",
        enabled=False,
    )
    registry = FakeRegistryService(cached_by_uid={"30669791": cached_player})
    kingshot = FakeKingshotDataService(
        alliance_payload={"name": "Test Alliance", "members": [{"uid": 30669791, "rank": 4}]}
    )
    handler = build_handler(registry, kingshot)
    interaction = FakeInteraction()

    asyncio.run(handler._handle_add_alliance_slash(interaction, aid="83900009", kid=830))

    assert kingshot.player_calls == []
    assert kingshot.full_alliance_calls == []
    assert len(registry.added_player_batches) == 1
    assert registry.added_players == [
        {
            "player_id": "123456789",
            "player_uid": "30669791",
            "player_name": "Cached Name",
            "kingdom": "830",
            "castle_level": "30",
        }
    ]
    already = interaction.shown_embed.fields[0]
    assert (already.name, already.value) == ("Already on this server's list (1)", "Kept as they are; codes switched on again for 1.")


def test_addalliance_says_no_more_of_an_account_on_another_servers_list():
    elsewhere = SimpleNamespace(
        player_id="123456789", player_name="Cached Name", kingdom="830", castle_level="30", enabled=False, here=False,
    )
    registry = FakeRegistryService(cached_by_uid={"30669791": elsewhere})
    kingshot = FakeKingshotDataService(
        alliance_payload={"name": "Test Alliance", "members": [{"uid": 30669791, "rank": 4}]}
    )
    interaction = FakeInteraction()

    asyncio.run(build_handler(registry, kingshot)._handle_add_alliance_slash(interaction, aid="83900009", kid=830))

    (field,) = interaction.shown_embed.fields
    assert field.name == "Already on another list (1)"
    assert "managed where they were added" in field.value
    assert "123456789" not in field.value and "Cached Name" not in field.value


def test_addalliance_uses_external_governor_ids_only_for_current_roster_uids():
    class FakeMightPulse:
        def __init__(self):
            self.calls = []

        async def get_alliance_roster_by_aid(self, kid, aid):
            self.calls.append((kid, aid))
            return {
                "name": "Known Alliance",
                "members_by_uid": {
                    "30669791": {
                        "uid": 30669791,
                        "governor_id": 123456789,
                        "nick_name": "Known Governor",
                        "town_center_level": 30,
                        "kid": 830,
                    },
                    "99999999": {"uid": 99999999, "governor_id": 999999999, "kid": 830},
                },
            }

    provider = FakeMightPulse()
    registry = FakeRegistryService()
    kingshot = FakeKingshotDataService(
        alliance_payload={
            "aid": None,
            "name": None,
            "members": [{"uid": 30669791, "rank": 4}, {"uid": 30669792, "rank": 3}],
        }
    )
    handler = build_handler(registry, kingshot, provider)
    interaction = FakeInteraction()

    asyncio.run(handler._handle_add_alliance_slash(interaction, aid="83900009", kid=830))

    assert provider.calls == [(830, "83900009")]
    assert kingshot.player_calls == ["30669792"]
    assert registry.added_players == [{
        "player_id": "123456789",
        "player_uid": "30669791",
        "player_name": "Known Governor",
        "kingdom": "830",
        "castle_level": "30",
    }]
    assert "Known Alliance" in interaction.shown_embed.description
    skipped = interaction.shown_embed.fields[-1]
    assert skipped.name == "Skipped (1)"
    assert "No Governor ID was found for these members" in skipped.value


def test_addalliance_reports_missing_governor_ids_without_claiming_success():
    registry = FakeRegistryService()
    kingshot = FakeKingshotDataService(
        alliance_payload={"members": [{"uid": 30669791, "rank": 4}]}
    )
    handler = build_handler(registry, kingshot)
    interaction = FakeInteraction()

    asyncio.run(handler._handle_add_alliance_slash(interaction, aid="83900009", kid=830))

    assert registry.added_players == []
    assert interaction.shown_embed.title == "⚠️ No Governor IDs available"
    assert "**Add my ID** in `/gift`" in interaction.shown_embed.description


def test_addalliance_rejects_mismatched_alliance_payload():
    registry = FakeRegistryService()
    kingshot = FakeKingshotDataService(
        alliance_payload={"aid": 83900010, "members": [{"uid": 30669791, "fid": 123456789}]}
    )
    interaction = FakeInteraction()

    asyncio.run(build_handler(registry, kingshot)._handle_add_alliance_slash(
        interaction, aid="83900009", kid=830,
    ))

    assert registry.added_players == []
    assert "does not match" in interaction.shown_embed.description
