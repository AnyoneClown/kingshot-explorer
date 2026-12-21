import os
import sys
from logging.config import fileConfig

from dotenv import load_dotenv
from sqlalchemy import engine_from_config, pool

from alembic import context

# Load environment variables
load_dotenv()

# Add the project root directory to Python path
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

# Import models for autogenerate support
import certifi  # noqa: E402

from db.models import Base  # noqa: E402
from db.session import verifies_tls  # noqa: E402

# this is the Alembic Config object, which provides
# access to the values within the .ini file in use.
config = context.config

# Override sqlalchemy.url with environment variable
database_url = os.getenv("COCKROACHDB_URL")
if database_url:
    # The value goes through ConfigParser interpolation: a "%" (URL-encoded password
    # characters such as %40) must be doubled or set_main_option raises ValueError.
    config.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))

# Interpret the config file for Python logging.
# This line sets up loggers basically.
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# add your model's MetaData object here
# for 'autogenerate' support
target_metadata = Base.metadata



def include_object(obj, name, type_, reflected, compare_to):
    """What ``--autogenerate`` compares. The knowledge base (``kingshot_*``) has vector and JSON
    indexes that only its migrations describe: without this it would propose to drop them.
    Read what it proposes all the same: the migrations here are written by hand."""
    return not (type_ == "index" and reflected and (obj.table.name or "").startswith("kingshot_"))


# other values from the config, defined by the needs of env.py,
# can be acquired:
# my_important_option = config.get_main_option("my_important_option")
# ... etc.


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode.

    This configures the context with just a URL
    and not an Engine, though an Engine is acceptable
    here as well.  By skipping the Engine creation
    we don't even need a DBAPI to be available.

    Calls to context.execute() here emit the given string to the
    script output.

    """
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode.

    In this scenario we need to create an Engine
    and associate a connection with the context.

    """
    # Convert async URL to sync URL for Alembic migrations
    url = config.get_main_option("sqlalchemy.url")
    if url and url.startswith("cockroachdb+asyncpg://"):
        url = url.replace("cockroachdb+asyncpg://", "cockroachdb://")
        config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))

    # Verify the server's certificate and name, as the bot does (db.session.tls_context);
    # libpq's default only encrypts.
    connect_args = {"sslmode": "verify-full", "sslrootcert": certifi.where()} if url and verifies_tls(url) else {}
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
        connect_args=connect_args,
    )

    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata, include_object=include_object)

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
