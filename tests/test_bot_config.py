import pytest

from config.bot_config import BotConfig
from tests.redis_helpers import fake_redis


def test_bot_requires_nvidia_api_key():
    with pytest.raises(ValueError, match="NVIDIA_API_KEY"):
        BotConfig(
            discord_token="discord-token",
            database_url="cockroachdb+asyncpg://user:pass@localhost:26257/db",
            nvidia_api_key="",
        )


def test_claude_is_optional_and_defaults_to_haiku_and_sonnet(monkeypatch):
    for name, value in {
        "DISCORD_TOKEN": "discord-token",
        "COCKROACHDB_URL": "cockroachdb+asyncpg://user:pass@localhost:26257/db",
        "NVIDIA_API_KEY": "nvidia-key",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr("config.bot_config.load_dotenv", lambda: None)

    # An empty value, as in a copied example file, means "not configured".
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_MODEL", "ANTHROPIC_CHAT_MODEL"):
        monkeypatch.setenv(name, " ")
    without_key = BotConfig.from_env()
    assert without_key.anthropic_api_key is None
    assert without_key.anthropic_model == "claude-haiku-5-5"
    assert without_key.anthropic_chat_model == "claude-sonnet-5-5"

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    monkeypatch.setenv("ANTHROPIC_CHAT_MODEL", "claude-opus-5-5")
    with_key = BotConfig.from_env()
    assert with_key.anthropic_api_key == "sk-ant-test"
    assert with_key.anthropic_chat_model == "claude-opus-5-5"


def test_redis_has_no_default_so_another_projects_redis_is_never_used(monkeypatch):
    for name, value in {
        "DISCORD_TOKEN": "discord-token",
        "COCKROACHDB_URL": "cockroachdb+asyncpg://user:pass@localhost:26257/db",
        "NVIDIA_API_KEY": "nvidia-key",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr("config.bot_config.load_dotenv", lambda: None)

    monkeypatch.setenv("REDIS_URL", " ")
    assert BotConfig.from_env().redis_url is None
    monkeypatch.setenv("REDIS_URL", "redis://redis:6379/0")
    assert BotConfig.from_env().redis_url == "redis://redis:6379/0"


@pytest.mark.asyncio
async def test_bot_puts_claude_in_front_of_nvidia_when_a_key_is_configured():
    from main import TranslatorBot
    from services.chatbot_service import ChatbotService, FallbackChatbotService
    from services.claude_chatbot_service import ClaudeChatbotService
    from services.llm_client import ClaudeLLM, FallbackLLM, NvidiaLLM

    def build(**extra):
        return TranslatorBot(
            BotConfig(
                discord_token="test-token",
                database_url="postgresql+asyncpg://user:pass@localhost/test",
                nvidia_api_key="test-key",
                **extra,
            ),
            redis=fake_redis(),
        )

    async def close(app):
        await app.bot.close()
        await app.db_manager.close()

    plain = build()
    assert plain.claude_client is None and plain.claude_health is None
    assert isinstance(plain.chatbot_service, ChatbotService)
    assert isinstance(plain.translation_service._llm, NvidiaLLM)
    await close(plain)

    both = build(anthropic_api_key="sk-ant-test")
    chat = both.chatbot_service
    assert isinstance(chat, FallbackChatbotService)
    assert isinstance(chat._primary, ClaudeChatbotService) and isinstance(chat._secondary, ChatbotService)
    assert chat._primary._model == "claude-sonnet-5-5"
    claude, nvidia = both.translation_service._llm._clients
    assert isinstance(both.translation_service._llm, FallbackLLM)
    assert isinstance(claude, ClaudeLLM) and claude.model == "claude-haiku-5-5"
    assert isinstance(nvidia, NvidiaLLM) and nvidia.health is None
    # Translation and chat share one view of Claude's health: the credit is one balance.
    assert claude.health is chat._health is both.claude_health
    await close(both)
