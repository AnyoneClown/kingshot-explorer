"""Configuration module for bot settings."""

import os
from dataclasses import dataclass

from dotenv import load_dotenv


def _env_number(name: str, default, convert):
    """Read a numeric setting; an empty value means "use the default"."""
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return convert(raw.strip())
    except ValueError:
        raise ValueError(f"{name} must be a number, got {raw!r}") from None


def _env_int(name: str, default: int) -> int:
    return _env_number(name, default, int)


def _env_float(name: str, default: float) -> float:
    return _env_number(name, default, float)


@dataclass
class BotConfig:
    """Bot configuration settings."""

    discord_token: str
    database_url: str
    nvidia_api_key: str
    command_prefix: str = "!"
    # Legacy: only read to carry servers over from role-based translation (see
    # ``TranslationHandler.adopt_translator_role``); languages are chosen in /settings.
    translator_role_name: str = "Translator"
    nvidia_base_url: str = "https://integrate.api.nvidia.com/v1"
    nvidia_model: str = "nvidia/nemotron-3.5-super-vl-120b-a12b"
    nvidia_chat_model: str = "nvidia/nemotron-3.5-super-vl-120b-a12b"
    nvidia_embedding_model: str = "nvidia/nemotron-3.5-embed-1b"
    # Optional: with a key, Claude answers first and NVIDIA is the fallback (translation
    # and chat; embeddings always use NVIDIA). See docs/ai-providers.md.
    anthropic_api_key: str | None = None
    # Translation and the yes/no check before a random reply.
    anthropic_model: str = "claude-haiku-5-5"
    # Chat replies to mentions, with tools.
    anthropic_chat_model: str = "claude-sonnet-5-5"
    random_reply_chance: float = 0.0
    random_reply_cooldown_seconds: int = 180
    chat_history_limit: int = 25
    max_chat_response_chars: int = 500
    ks_data_api_key: str | None = None
    ks_data_base_url: str = "https://ks.jeab.dev"
    ks_data_timeout_seconds: int = 30
    mightpulse_api_key: str | None = None
    mightpulse_base_url: str = "https://api.mightpulse.com"
    admin_user_ids: set = None
    # Discord user IDs that the bot ignores (slash commands, translation, chat).
    banned_players: set = None
    # Legacy global announcement channels for gift-code summaries. Servers can set
    # their own channel in /settings; these remain as a fallback for operators.
    auto_redeem_channels: set = None
    # Gift-code roster limits: accounts one member may add, and accounts members may add
    # per Discord server (the bot operators' own additions are not counted; 0: no limit).
    max_self_registered_players: int = 3
    max_players_per_server: int = 500
    llm_timeout_seconds: float = 30.0
    # Stored translation text is deleted after this many days (0 keeps it forever).
    translation_log_retention_days: int = 30
    # Minimum seconds between AI replies to the same user (direct mentions/replies).
    chat_user_cooldown_seconds: float = 10.0
    # Pictures from chat the bot looks at for one reply to a mention (0: none).
    chat_max_images: int = 4
    # Emoji reactions, in servers with AI replies on: as (part of) an answer to a
    # mention, and under messages nobody addressed to the bot.
    reactions_enabled: bool = True
    # Share of ordinary chat messages the bot considers reacting to (0: only messages
    # that name it). A cheap model decides; most candidates get nothing.
    reaction_chance: float = 0.15
    # Minimum seconds between two such reactions in one channel.
    reaction_cooldown_seconds: int = 120
    # What members call the bot in text, besides its Discord names.
    bot_names: tuple = ("clown", "клоун")
    # Knowledge chunks farther than this cosine distance are ignored (0..2).
    kingshot_rag_max_distance: float = 0.7
    # HTTP proxy URLs for gift-code redemption (one KingshotAPIClient per proxy).
    # Parsed from GIFT_PROXY_URLS (comma-separated); GIFT_PROXY_LIST_URL adds the proxies
    # of a downloadable list, read again every hour (docs/kingshot-data-api.md).
    gift_proxy_urls: list = None
    gift_proxy_list_url: str | None = None
    # Redis of this project (compose.yaml's ``redis``): the site's jobs, the bot's
    # questions to the worker, the worker's lease and status. The bot and the worker
    # refuse to start without it. No default: never another project's Redis by accident.
    redis_url: str | None = None

    def __post_init__(self):
        """Initialize mutable default values."""
        if not self.nvidia_api_key:
            raise ValueError("NVIDIA_API_KEY not found in environment variables")
        if self.admin_user_ids is None:
            self.admin_user_ids = set()
        if self.banned_players is None:
            self.banned_players = set()
        if self.auto_redeem_channels is None:
            self.auto_redeem_channels = set()
        if not 0 <= self.random_reply_chance <= 1:
            raise ValueError("RANDOM_REPLY_CHANCE must be between 0 and 1")
        if self.random_reply_cooldown_seconds < 0:
            raise ValueError("RANDOM_REPLY_COOLDOWN_SECONDS must be >= 0")
        if self.chat_history_limit < 1:
            raise ValueError("CHAT_HISTORY_LIMIT must be >= 1")
        if self.max_chat_response_chars < 50:
            raise ValueError("MAX_CHAT_RESPONSE_CHARS must be >= 50")
        # Discord rejects messages over 2000 characters, so a larger value would make
        # long replies fail to send.
        self.max_chat_response_chars = min(self.max_chat_response_chars, 2000)
        if self.max_self_registered_players < 0:
            raise ValueError("MAX_SELF_REGISTERED_PLAYERS must be >= 0")
        if self.max_players_per_server < 0:
            raise ValueError("MAX_PLAYERS_PER_SERVER must be >= 0")
        if self.llm_timeout_seconds <= 0:
            raise ValueError("LLM_TIMEOUT_SECONDS must be > 0")
        if self.translation_log_retention_days < 0:
            raise ValueError("TRANSLATION_LOG_RETENTION_DAYS must be >= 0")
        if self.chat_user_cooldown_seconds < 0:
            raise ValueError("CHAT_USER_COOLDOWN_SECONDS must be >= 0")
        if not 0 <= self.chat_max_images <= 10:
            raise ValueError("CHAT_MAX_IMAGES must be between 0 and 10")
        if not 0 <= self.reaction_chance <= 1:
            raise ValueError("REACTION_CHANCE must be between 0 and 1")
        if self.reaction_cooldown_seconds < 0:
            raise ValueError("REACTION_COOLDOWN_SECONDS must be >= 0")
        if not 0 < self.kingshot_rag_max_distance <= 2:
            raise ValueError("KINGSHOT_RAG_MAX_DISTANCE must be in (0, 2]")
        if self.gift_proxy_urls is None:
            self.gift_proxy_urls = []

    @classmethod
    def from_env(cls) -> "BotConfig":
        """Load configuration from environment variables."""
        load_dotenv()

        discord_token = os.getenv("DISCORD_TOKEN")
        if not discord_token:
            raise ValueError("DISCORD_TOKEN not found in environment variables")

        database_url = os.getenv("COCKROACHDB_URL")
        if not database_url:
            raise ValueError("COCKROACHDB_URL not found in environment variables")

        nvidia_api_key = os.getenv("NVIDIA_API_KEY")
        if not nvidia_api_key:
            raise ValueError("NVIDIA_API_KEY not found in environment variables")

        # Parse bot admin users from env. ADMIN_USER_ID is kept for single-admin setups.
        admin_users_str = ",".join(
            value
            for value in [
                os.getenv("ADMIN_USER_ID", ""),
                os.getenv("ADMIN_USER_IDS", ""),
            ]
            if value
        )
        admin_user_ids = set()
        if admin_users_str.strip():
            try:
                admin_user_ids = set(
                    int(user_id.strip())
                    for user_id in admin_users_str.split(",")
                    if user_id.strip()
                )
            except ValueError:
                raise ValueError(
                    "ADMIN_USER_ID/ADMIN_USER_IDS must contain Discord user IDs (integers)"
                )

        # Parse banned players from environment variable (comma-separated user IDs)
        banned_players_str = os.getenv("BANNED_PLAYERS", "")
        banned_players = set()
        if banned_players_str.strip():
            try:
                banned_players = set(
                    int(user_id.strip())
                    for user_id in banned_players_str.split(",")
                    if user_id.strip()
                )
            except ValueError:
                raise ValueError(
                    "BANNED_PLAYERS must contain comma-separated user IDs (integers)"
                )

        # Parse auto redeem announcement channels from environment variable (comma-separated channel IDs)
        auto_redeem_channels_str = os.getenv("AUTO_REDEEM_CHANNELS", "")
        auto_redeem_channels = set()
        if auto_redeem_channels_str.strip():
            try:
                auto_redeem_channels = set(
                    int(channel_id.strip())
                    for channel_id in auto_redeem_channels_str.split(",")
                    if channel_id.strip()
                )
            except ValueError:
                raise ValueError(
                    "AUTO_REDEEM_CHANNELS must contain comma-separated channel IDs (integers)"
                )

        # Parse gift-code proxy URLs from GIFT_PROXY_URLS (comma-separated
        # ``http://user:pass@host:port`` values).
        gift_proxy_urls_str = os.getenv("GIFT_PROXY_URLS", "")
        gift_proxy_urls = [
            url.strip() for url in gift_proxy_urls_str.split(",") if url.strip()
        ]

        def parse_bool(value: str | None, default: bool) -> bool:
            if value is None:
                return default
            return value.strip().lower() in {"1", "true", "yes", "on"}

        return cls(
            discord_token=discord_token,
            database_url=database_url,
            nvidia_api_key=nvidia_api_key,
            # An empty prefix would make every message look like a command.
            command_prefix=(os.getenv("COMMAND_PREFIX") or "").strip() or "!",
            translator_role_name=os.getenv("TRANSLATOR_ROLE", "Translator"),
            nvidia_base_url=os.getenv(
                "NVIDIA_BASE_URL", "https://integrate.api.nvidia.com/v1"
            ),
            nvidia_model=os.getenv(
                "NVIDIA_MODEL", "nvidia/nemotron-3.5-super-vl-120b-a12b"
            ),
            nvidia_chat_model=os.getenv(
                "NVIDIA_CHAT_MODEL",
                "nvidia/nemotron-3.5-super-vl-120b-a12b",
            ),
            nvidia_embedding_model=os.getenv(
                "NVIDIA_EMBEDDING_MODEL",
                "nvidia/nemotron-3.5-embed-1b",
            ),
            anthropic_api_key=(os.getenv("ANTHROPIC_API_KEY") or "").strip() or None,
            anthropic_model=(os.getenv("ANTHROPIC_MODEL") or "").strip()
            or "claude-haiku-5-5",
            anthropic_chat_model=(os.getenv("ANTHROPIC_CHAT_MODEL") or "").strip()
            or "claude-sonnet-5-5",
            random_reply_chance=_env_float("RANDOM_REPLY_CHANCE", 0),
            random_reply_cooldown_seconds=_env_int(
                "RANDOM_REPLY_COOLDOWN_SECONDS", 180
            ),
            chat_history_limit=_env_int("CHAT_HISTORY_LIMIT", 25),
            max_chat_response_chars=_env_int("MAX_CHAT_RESPONSE_CHARS", 500),
            ks_data_api_key=os.getenv("KS_DATA_API_KEY"),
            ks_data_base_url=os.getenv("KS_DATA_API_BASE_URL", "https://ks.jeab.dev"),
            ks_data_timeout_seconds=_env_int("KS_DATA_TIMEOUT_SECONDS", 30),
            mightpulse_api_key=os.getenv("MIGHTPULSE_API_KEY"),
            mightpulse_base_url=os.getenv(
                "MIGHTPULSE_API_BASE_URL", "https://api.mightpulse.com"
            ),
            admin_user_ids=admin_user_ids,
            banned_players=banned_players,
            auto_redeem_channels=auto_redeem_channels,
            max_self_registered_players=_env_int("MAX_SELF_REGISTERED_PLAYERS", 3),
            max_players_per_server=_env_int("MAX_PLAYERS_PER_SERVER", 500),
            llm_timeout_seconds=_env_float("LLM_TIMEOUT_SECONDS", 30),
            translation_log_retention_days=_env_int(
                "TRANSLATION_LOG_RETENTION_DAYS", 30
            ),
            chat_user_cooldown_seconds=_env_float("CHAT_USER_COOLDOWN_SECONDS", 10),
            chat_max_images=_env_int("CHAT_MAX_IMAGES", 4),
            reactions_enabled=parse_bool(os.getenv("REACTIONS_ENABLED"), True),
            reaction_chance=_env_float("REACTION_CHANCE", 0.15),
            reaction_cooldown_seconds=_env_int("REACTION_COOLDOWN_SECONDS", 120),
            bot_names=tuple(
                name.strip()
                for name in os.getenv("BOT_NAMES", "clown,клоун").split(",")
                if name.strip()
            ),
            kingshot_rag_max_distance=_env_float("KINGSHOT_RAG_MAX_DISTANCE", 0.7),
            gift_proxy_urls=gift_proxy_urls,
            gift_proxy_list_url=(os.getenv("GIFT_PROXY_LIST_URL") or "").strip()
            or None,
            redis_url=(os.getenv("REDIS_URL") or "").strip() or None,
        )
