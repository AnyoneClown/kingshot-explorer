"""Logging configuration for the Discord bot and the web site."""

import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path


class BotContextFilter(logging.Filter):
    """Attach bot instance metadata to every log record."""

    def __init__(self, instance: str | None = None) -> None:
        super().__init__()
        self.bot_instance = instance or os.getenv("BOT_INSTANCE", "bot")

    def filter(self, record: logging.LogRecord) -> bool:
        record.bot_instance = self.bot_instance
        return True


def describe_error(error: BaseException) -> str:
    """An exception for a log line: its type, and its text when it has one.

    ``str()`` of many network errors is empty (``TimeoutError()``), which left lines such as
    "Database session error: " with nothing after the colon.
    """
    text = str(error).strip()
    name = type(error).__name__
    return f"{name}: {text}" if text else name


def setup_logging(log_level: str = "INFO", instance: str | None = None) -> None:
    """
    Configure logging for the application.

    Creates both console and file handlers with proper formatting.
    Logs are saved to logs/<instance>.log with rotation.

    Args:
        log_level: Logging level (DEBUG, INFO, WARNING, ERROR, CRITICAL)
        instance: Name of the log file and of the process in every line; defaults to
            ``BOT_INSTANCE``.
    """
    # Create logs directory if it doesn't exist
    log_dir = Path("logs")
    try:
        log_dir.mkdir(exist_ok=True)
    except OSError as e:  # no permission, read-only filesystem, or "logs" is a file
        print(f"Warning: Cannot create logs directory: {e}")
        print("Logging to console only")
        log_dir = None

    # Configure root logger
    root_logger = logging.getLogger()
    root_logger.setLevel(getattr(logging, log_level.upper(), logging.INFO))

    # Remove existing handlers to avoid duplicates
    root_logger.handlers.clear()

    context_filter = BotContextFilter(instance)

    # Create formatters
    detailed_formatter = logging.Formatter(
        fmt=(
            "%(asctime)s | %(levelname)-8s | %(bot_instance)s | %(name)s:%(funcName)s:%(lineno)d | "
            "%(message)s"
        ),
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    console_formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname).1s | %(bot_instance)s | %(name)s | %(message)s",
        datefmt="%H:%M:%S",
    )

    # File handler with rotation (10MB max, keep 5 backup files) - only if we can create the directory
    if log_dir:
        try:
            # One fixed name, so rotation caps the directory at ~60 MB. A date in the
            # name started a new, never-pruned file family after every restart.
            log_file = log_dir / f"{context_filter.bot_instance}.log"
            file_handler = RotatingFileHandler(
                log_file,
                maxBytes=10 * 1024 * 1024,  # 10 MB
                backupCount=5,
                encoding="utf-8",
            )
            # The root logger's level (LOG_LEVEL) decides what reaches the file.
            file_handler.setLevel(logging.DEBUG)
            file_handler.setFormatter(detailed_formatter)
            file_handler.addFilter(context_filter)
            root_logger.addHandler(file_handler)
        except Exception as e:
            print(f"Warning: Cannot create log file: {e}")
            print("Logging to console only")

    # Console handler (less verbose)
    console_handler = logging.StreamHandler()
    console_handler.setLevel(getattr(logging, log_level.upper(), logging.INFO))
    console_handler.setFormatter(console_formatter)
    console_handler.addFilter(context_filter)

    # Add handlers
    root_logger.addHandler(console_handler)

    # Uvicorn (the web site) gives its loggers their own console handlers: send their lines,
    # server errors included, through the handlers above so they reach the file too.
    # Not "uvicorn.access": uvicorn writes the access log whenever that logger has a handler
    # up its chain, so routing it to the root would undo --no-access-log.
    for name in ("uvicorn", "uvicorn.error"):
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers.clear()
        uvicorn_logger.propagate = True

    # Reduce noise from discord.py and aiohttp
    logging.getLogger("discord").setLevel(logging.WARNING)
    logging.getLogger("discord.http").setLevel(logging.WARNING)
    logging.getLogger("discord.gateway").setLevel(logging.INFO)
    logging.getLogger("aiohttp").setLevel(logging.WARNING)
    # httpx2 and httpcore2 are the same libraries under new names, used by the AI SDKs.
    for name in ("httpx", "httpcore", "httpx2", "httpcore2"):
        logging.getLogger(name).setLevel(logging.WARNING)
    # The cockroachdb dialect imports Alembic, which lists its plugins at INFO on every start.
    logging.getLogger("alembic.runtime.plugins").setLevel(logging.WARNING)

    # Log startup message
    root_logger.info("=" * 80)
    root_logger.info("Logging system initialized")
    root_logger.info(f"Bot instance: {context_filter.bot_instance}")
    root_logger.info(f"Log level: {log_level.upper()}")
    if log_dir:
        root_logger.info(f"Log file: {log_file}")
    else:
        root_logger.info("Console logging only (no file logging)")
    root_logger.info("=" * 80)
