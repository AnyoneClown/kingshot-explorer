import asyncio
import base64
import io
from datetime import datetime, UTC
from types import SimpleNamespace

import httpx
import pytest
from PIL import Image

from handlers.translation_handler import TranslationHandler
from services.chat_images import ChatImage, ChatImageLoader, MediaRef, render_image
from services.chat_prompts import build_gate_prompt, build_reply_prompt, claude_user_content, history_lines, openai_user_content
from services.chatbot_service import ChatbotService
from services.claude_chatbot_service import ClaudeChatbotService

BOT_USER = SimpleNamespace(id=42, display_name="AI Clown", bot=True)
CDN = "https://cdn.discordapp.com/attachments/1/2"


def picture_bytes(size=(1600, 900), color=(200, 40, 40), fmt="PNG", mode="RGB"):
    buffer = io.BytesIO()
    Image.new(mode, size, color).save(buffer, fmt)
    return buffer.getvalue()


def animation_bytes(frames=5, size=(400, 300)):
    images = [Image.new("RGB", size, (index * 50, 0, 255 - index * 50)) for index in range(frames)]
    buffer = io.BytesIO()
    images[0].save(buffer, "GIF", save_all=True, append_images=images[1:], duration=80, loop=0)
    return buffer.getvalue()


def opened(image: ChatImage) -> Image.Image:
    return Image.open(io.BytesIO(image.data))


def image(key="a", frames=1):
    return ChatImage(key=key, data=b"jpeg-" + key.encode(), frames=frames)


# ---------------------------------------------------------------- rendering


def test_a_large_picture_is_shrunk_to_a_jpeg():
    result = render_image(picture_bytes((4000, 2000)), key="k", max_side=1280)

    picture = opened(result)
    assert (result.key, result.media_type, result.frames) == ("k", "image/jpeg", 1)
    assert picture.format == "JPEG" and picture.size == (1280, 640)
    assert len(result.data) < 100_000


def _claiming_size(raw: bytes, width: int, height: int) -> bytes:
    """A PNG whose header claims another size (as a decompression bomb's does)."""
    import struct
    import zlib

    ihdr = raw[12:29]  # chunk type + 13 data bytes
    data = struct.pack(">II", width, height) + ihdr[12:]
    chunk = b"IHDR" + data
    return raw[:8] + struct.pack(">I", 13) + chunk + struct.pack(">I", zlib.crc32(chunk)) + raw[33:]


@pytest.mark.filterwarnings("ignore::PIL.Image.DecompressionBombWarning")
def test_a_small_file_claiming_a_huge_picture_is_not_decoded():
    bomb = _claiming_size(picture_bytes(size=(8, 8), mode="RGBA"), 7000, 7000)
    assert len(bomb) < 1000
    assert render_image(bomb, key="bomb", max_side=1024) is None
    # Just under the limit still works.
    fine = picture_bytes(size=(3000, 2000), mode="RGBA")
    assert opened(render_image(fine, key="ok", max_side=1024)).size == (1024, 683)


def test_a_huge_animation_shows_its_first_frame_only(monkeypatch):
    monkeypatch.setattr("services.chat_images.MAX_ANIMATION_PIXELS", 400 * 300 * 2)
    result = render_image(animation_bytes(frames=5), key="gif", max_side=1024)
    assert result is not None and result.frames == 1


def test_a_small_picture_is_not_enlarged():
    assert opened(render_image(picture_bytes((300, 200)), key="k", max_side=1280)).size == (300, 200)


def test_an_animation_becomes_a_strip_of_three_frames():
    result = render_image(animation_bytes(frames=5, size=(400, 300)), key="gif", max_side=768)

    strip = opened(result)
    assert result.frames == 3
    # Three 384-pixel frames with two 8-pixel gaps.
    assert strip.size == (3 * 384 + 2 * 8, 288)
    first, last = strip.getpixel((10, 10)), strip.getpixel((strip.width - 10, 10))
    assert first[2] > 200 and last[0] > 150  # the first frame is blue, the last one red


def test_transparency_is_shown_on_discord_dark_background():
    sticker = picture_bytes((64, 64), (255, 0, 0, 0), mode="RGBA")

    red, green, blue = opened(render_image(sticker, key="s", max_side=512)).getpixel((32, 32))

    assert abs(red - 49) < 6 and abs(green - 51) < 6 and abs(blue - 56) < 6


def test_what_is_not_a_picture_is_refused(monkeypatch):
    assert render_image(b"<html>not an image</html>", key="k", max_side=512) is None
    assert render_image(picture_bytes()[:200], key="k", max_side=512) is None
    monkeypatch.setattr("services.chat_images.MAX_PIXELS", 1000)
    assert render_image(picture_bytes((200, 200)), key="k", max_side=512) is None


# ---------------------------------------------------------------- downloading


def make_loader(handler, **kwargs):
    requests = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return handler(request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle), follow_redirects=False)
    return ChatImageLoader(client=client, **kwargs), requests


def test_loader_downloads_from_discord_and_reuses_the_picture():
    loader, requests = make_loader(lambda request: httpx.Response(200, content=picture_bytes()))
    ref = MediaRef(url=f"{CDN}/shot.png?ex=1&hm=2", key="attachment:7", name="shot.png", size=5000)

    async def run():
        first = await loader.load(ref, max_side=1280)
        # The signature in the address changes; the picture is the same.
        again = await loader.load(MediaRef(url=f"{CDN}/shot.png?ex=9&hm=8", key="attachment:7"), max_side=1280)
        smaller = await loader.load(ref, max_side=768)
        await loader.close()
        return first, again, smaller

    first, again, smaller = asyncio.run(run())
    assert opened(first).size == (1280, 720) and again is first
    assert opened(smaller).size == (768, 432)
    assert len(requests) == 2


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example/cat.png",
        "https://cdn.discordapp.com.evil.example/cat.png",
        "http://cdn.discordapp.com/attachments/1/2/cat.png",
        "https://192.168.0.1/admin.png",
        "file:///etc/passwd",
        "",
    ],
)
def test_loader_never_fetches_an_address_outside_discord(url):
    loader, requests = make_loader(lambda request: httpx.Response(200, content=picture_bytes()))

    assert asyncio.run(loader.load(MediaRef(url=url, key="x"), max_side=512)) is None
    assert requests == []


@pytest.mark.parametrize(
    "url", [f"{CDN}/a.png", "https://media.discordapp.net/stickers/5.png", "https://images-ext-1.discordapp.net/external/x/https/tenor.com/a.png"]
)
def test_loader_accepts_discord_hosts(url):
    assert ChatImageLoader.is_allowed(url) is True


def test_loader_gives_up_on_big_broken_or_redirected_downloads():
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("missing.png"):
            return httpx.Response(404)
        if request.url.path.endswith("moved.png"):
            return httpx.Response(302, headers={"location": "https://192.168.0.1/secret.png"})
        if request.url.path.endswith("down.png"):
            raise httpx.ConnectError("no route")
        return httpx.Response(200, content=b"x" * 5000)

    loader, requests = make_loader(respond, max_download_bytes=1000)

    async def run():
        return [
            await loader.load(MediaRef(url=f"{CDN}/declared.png", key="1", size=5000), max_side=512),
            await loader.load(MediaRef(url=f"{CDN}/undeclared.png", key="2"), max_side=512),
            await loader.load(MediaRef(url=f"{CDN}/missing.png", key="3"), max_side=512),
            await loader.load(MediaRef(url=f"{CDN}/moved.png", key="4"), max_side=512),
            await loader.load(MediaRef(url=f"{CDN}/down.png", key="5"), max_side=512),
        ]

    assert asyncio.run(run()) == [None] * 5
    # The declared size alone stops the first one; the redirect is not followed.
    assert [request.url.path.rsplit("/", 1)[-1] for request in requests] == [
        "undeclared.png", "missing.png", "moved.png", "down.png",
    ]


# ---------------------------------------------------------------- prompts


def prompt(message="what is this?", history=(), reply_context=None, **kwargs):
    return build_reply_prompt(
        message,
        list(history),
        reply_context,
        force_reply=True,
        with_tools=False,
        json_output=False,
        max_reply_chars=500,
        **kwargs,
    )


def test_pictures_are_numbered_where_they_were_posted():
    shot, gif, meme = image("shot"), image("gif", frames=3), image("meme")
    result = prompt(
        history=[
            {"author": "Alice", "content": "look", "attachments": [shot, "video"]},
            {"author": "Bob", "content": "", "attachments": [gif]},
            {"author": "Eve", "content": "", "attachments": ["image", "file plan.pdf"]},
        ],
        reply_context={"author": "Alice", "content": "look", "attachments": [shot, "video"]},
        attachments=[meme],
        author="Carol",
    )

    assert result.images == (shot, gif, meme)
    assert "Alice: look [image 1] [video, not shown]" in result.user
    assert "Bob: [image 2: 3 frames of an animation]" in result.user
    assert "Eve: [image, not shown] [file plan.pdf, not shown]" in result.user
    # The replied-to message is the same message as in the history: same picture, same number.
    assert "<replied_to>\nAlice: look [image 1] [video, not shown]\n</replied_to>" in result.user
    assert "<latest_message from='Carol'>\nwhat is this? [image 3]\n</latest_message>" in result.user
    assert "[image 2] is a picture attached to this request" in result.system


def test_without_pictures_the_prompt_is_plain_text():
    result = prompt(history=[{"author": "Alice", "content": "hi"}])

    assert result.images == ()
    assert claude_user_content(result) == result.user
    assert openai_user_content(result) == result.user


def test_the_yes_no_check_and_plain_history_never_show_pictures():
    history = [{"author": "Bob", "content": "", "attachments": [image("a")]}]

    assert history_lines(history) == ["Bob: [image, not shown]"]
    assert "Bob: [image, not shown]" in build_gate_prompt("lol", history_lines(history)).user


def test_pictures_are_sent_to_each_provider_in_its_own_format():
    shot = image("shot")
    result = prompt(attachments=[shot, image("second")])
    encoded = base64.standard_b64encode(b"jpeg-shot").decode()

    claude = claude_user_content(result)
    nvidia = openai_user_content(result)

    assert claude[:2] == [
        {"type": "text", "text": "Image 1:"},
        {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": encoded}},
    ]
    assert nvidia[:2] == [
        {"type": "text", "text": "Image 1:"},
        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{encoded}"}},
    ]
    for content in (claude, nvidia):
        assert len(content) == 5 and content[2]["text"] == "Image 2:"
        assert content[-1] == {"type": "text", "text": result.user}


def test_both_chat_services_send_the_pictures_with_the_question():
    shot = image("shot")
    now = lambda: datetime(2026, 11, 27, 10, 5, tzinfo=UTC)  # noqa: E731

    class ClaudeMessages:
        calls = []

        async def create(self, **kwargs):
            self.calls.append(kwargs)
            return SimpleNamespace(
                content=[SimpleNamespace(type="text", text="A red square.")], stop_reason="end_turn", usage=None
            )

    class NvidiaCompletions:
        calls = []

        async def create(self, **kwargs):
            self.calls.append(kwargs)

            async def chunks():
                yield SimpleNamespace(
                    choices=[SimpleNamespace(delta=SimpleNamespace(content='{"reply":"A red square."}'), finish_reason=None)]
                )

            return chunks()

    claude = ClaudeChatbotService(SimpleNamespace(messages=ClaudeMessages()), now_provider=now)
    nvidia = ChatbotService(SimpleNamespace(chat=SimpleNamespace(completions=NvidiaCompletions())), now_provider=now)

    async def ask(service):
        return await service.generate_contextual_reply("what is this?", [], force_reply=True, attachments=[shot])

    assert asyncio.run(ask(claude)) == "A red square."
    assert asyncio.run(ask(nvidia)) == "A red square."
    claude_content = ClaudeMessages.calls[0]["messages"][0]["content"]
    nvidia_content = NvidiaCompletions.calls[0]["messages"][1]["content"]
    assert claude_content[1]["type"] == "image" and "what is this? [image 1]" in claude_content[-1]["text"]
    assert nvidia_content[1]["type"] == "image_url" and "what is this? [image 1]" in nvidia_content[-1]["text"]


# ---------------------------------------------------------------- handler


class FakeLoader:
    def __init__(self, missing=()):
        self.calls = []
        self._missing = set(missing)

    async def load(self, ref, *, max_side):
        self.calls.append((ref.key, max_side))
        return None if ref.key in self._missing else ChatImage(key=ref.key, data=b"x")


class FakeChatbot:
    def __init__(self):
        self.calls = []

    async def generate_contextual_reply(self, message, history, **kwargs):
        self.calls.append((message, history, kwargs))
        return "Looks like a bear."


class FakeTyping:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


def attachment(attachment_id, name="shot.png", content_type="image/png", size=1000):
    return SimpleNamespace(
        id=attachment_id, filename=name, content_type=content_type, size=size, url=f"{CDN}/{attachment_id}/{name}"
    )


def chat_message(content="", *, author="Alice", attachments=(), embeds=(), stickers=(), mentions=(), reference=None):
    user = BOT_USER if author == "AI Clown" else SimpleNamespace(id=hash(author) % 1000 + 100, display_name=author, bot=False)
    return SimpleNamespace(
        id=1,
        content=content,
        clean_content=content,
        author=user,
        attachments=list(attachments),
        embeds=list(embeds),
        stickers=list(stickers),
        mentions=list(mentions),
        reference=reference,
        created_at=datetime(2026, 11, 27, 10, 0, tzinfo=UTC),
    )


def make_handler(history=(), *, loader=None, chat_max_images=4, random_reply_chance=0.0):
    chatbot = FakeChatbot()
    newest_first = list(reversed(list(history)))

    async def read_history():
        for item in newest_first:
            yield item

    channel = SimpleNamespace(id=789, typing=lambda: FakeTyping(), history=lambda **kwargs: read_history())
    config = SimpleNamespace(
        chat_history_limit=25, max_chat_response_chars=500, chat_user_cooldown_seconds=0,
        random_reply_chance=random_reply_chance, random_reply_cooldown_seconds=0, banned_players=set(),
        chat_max_images=chat_max_images,
    )

    async def settings(guild_id):
        return SimpleNamespace(use_random_replies=True)

    handler = TranslationHandler(
        translation_service=SimpleNamespace(),
        chatbot_service=chatbot,
        bot=SimpleNamespace(user=BOT_USER),
        config=config,
        interaction_tracking_service=SimpleNamespace(),
        guild_configuration_service=SimpleNamespace(get_or_create_for_guild=settings),
        image_loader=loader,
    )
    return handler, chatbot, channel


def ask_bot(handler, channel, message):
    replies = []

    async def reply(**kwargs):
        replies.append(kwargs)

    message.channel = channel
    message.guild = SimpleNamespace(id=456)
    message.reply = reply
    asyncio.run(handler._handle_contextual_chat(message))
    return replies


def test_mentioning_the_bot_with_a_picture_shows_it_the_picture():
    loader = FakeLoader()
    handler, chatbot, channel = make_handler(loader=loader)
    message = chat_message("@AI Clown what is this?", attachments=[attachment(7)], mentions=[BOT_USER])

    replies = ask_bot(handler, channel, message)

    (_, _, options) = chatbot.calls[0]
    assert replies[0]["content"] == "Looks like a bear."
    assert options["attachments"] == [ChatImage(key="attachment:7", data=b"x")]
    assert loader.calls == [("attachment:7", TranslationHandler.DIRECT_IMAGE_SIDE)]


def test_pictures_are_chosen_newest_first_within_the_limit():
    loader = FakeLoader(missing={"attachment:3"})
    replied = chat_message("see this", author="Bob", attachments=[attachment(2), attachment(3)])
    history = [
        chat_message("old meme", author="Eve", attachments=[attachment(1)]),
        chat_message("", author="AI Clown", attachments=[attachment(90, "calendar.png")]),
        replied,
        chat_message("", author="Dan", attachments=[attachment(4), attachment(5, "clip.mp4", "video/mp4")]),
    ]
    handler, chatbot, channel = make_handler(history, loader=loader, chat_max_images=4)
    message = chat_message(
        "@AI Clown thoughts?",
        attachments=[attachment(6)],
        mentions=[BOT_USER],
        reference=SimpleNamespace(message_id=2, resolved=None),
    )

    async def fetch_message(message_id):
        return replied

    channel.fetch_message = fetch_message
    ask_bot(handler, channel, message)

    (_, sent_history, options) = chatbot.calls[0]
    # The question's own picture, the replied-to pictures, then the newest earlier one.
    assert loader.calls == [
        ("attachment:6", 1280), ("attachment:2", 1280), ("attachment:3", 1280), ("attachment:4", 768),
    ]
    by_author = {entry["author"]: entry for entry in sent_history}
    assert by_author["Bob"]["attachments"] == [ChatImage(key="attachment:2", data=b"x"), "image"]
    assert options["reply_context"]["attachments"] == by_author["Bob"]["attachments"]
    assert by_author["Dan"]["attachments"] == [ChatImage(key="attachment:4", data=b"x"), "video"]
    # Over the limit: the model is only told that a picture was there.
    assert by_author["Eve"]["attachments"] == ["image"]
    # The bot's own picture cards are not looked at again (a card without text is not
    # chat at all), and no bookkeeping leaks out.
    assert "AI Clown" not in by_author
    assert all("media" not in entry and "notes" not in entry for entry in sent_history)


def test_a_picture_only_message_stays_in_the_history():
    handler, chatbot, channel = make_handler(
        [chat_message("", author="Bob", attachments=[attachment(1)]), chat_message("", author="Eve")],
        loader=FakeLoader(),
    )

    ask_bot(handler, channel, chat_message("@AI Clown what did Bob post?", mentions=[BOT_USER]))

    (_, sent_history, _) = chatbot.calls[0]
    assert [entry["author"] for entry in sent_history] == ["Bob"]
    assert sent_history[0]["content"] == "" and isinstance(sent_history[0]["attachments"][0], ChatImage)


def test_gifs_stickers_and_files_are_recognised():
    tenor = SimpleNamespace(
        type="gifv",
        thumbnail=SimpleNamespace(proxy_url="https://images-ext-1.discordapp.net/external/abc/https/media.tenor.com/x.png"),
        image=None,
    )
    link = SimpleNamespace(type="article", thumbnail=SimpleNamespace(proxy_url="https://images-ext-1.discordapp.net/y.png"))
    message = chat_message(
        "",
        attachments=[
            attachment(1, "photo.JPG", content_type=None),
            attachment(2, "voice.ogg", "audio/ogg"),
            attachment(3, "plan.pdf", "application/pdf"),
        ],
        embeds=[tenor, link],
        stickers=[
            SimpleNamespace(id=5, name="Wave", format=SimpleNamespace(name="apng"), url="https://media.discordapp.net/stickers/5.png"),
            SimpleNamespace(id=6, name="Dance", format=SimpleNamespace(name="lottie"), url="https://cdn.discordapp.com/stickers/6.json"),
        ],
    )

    entry = TranslationHandler._with_media({}, message)

    assert [ref.key for ref in entry["media"]] == [
        "attachment:1", "embed:/external/abc/https/media.tenor.com/x.png", "sticker:5",
    ]
    assert entry["notes"] == ["audio", "file plan.pdf", "sticker Dance"]


def test_without_a_loader_or_with_a_zero_limit_pictures_are_only_mentioned():
    for loader, limit in ((None, 4), (FakeLoader(), 0)):
        handler, chatbot, channel = make_handler(loader=loader, chat_max_images=limit)

        ask_bot(handler, channel, chat_message("@AI Clown look", attachments=[attachment(7)], mentions=[BOT_USER]))

        assert chatbot.calls[0][2]["attachments"] == ["image"]
        assert loader is None or loader.calls == []


def test_a_random_reply_candidate_never_downloads_pictures(monkeypatch):
    loader = FakeLoader()
    handler, chatbot, channel = make_handler(loader=loader, random_reply_chance=1.0)
    monkeypatch.setattr("handlers.translation_handler.random.random", lambda: 0.0)

    ask_bot(handler, channel, chat_message("what do you all think about this one", attachments=[attachment(7)]))

    assert chatbot.calls[0][2]["force_reply"] is False
    assert chatbot.calls[0][2]["attachments"] == ["image"]
    assert loader.calls == []
