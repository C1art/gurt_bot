import asyncio
import importlib
import importlib.util
from logging.config import fileConfig

from alembic import context
from sqlalchemy import Connection, pool
from sqlalchemy.ext.asyncio import create_async_engine

from gurtbot.core.config import get_database_url
from gurtbot.core.database import Base
from gurtbot.core.discovery import find_features


def import_feature_models() -> None:
    """Register every feature's tables on Base.metadata for autogenerate."""
    for feature in find_features():
        models = f"{feature}.models"
        if importlib.util.find_spec(models):
            importlib.import_module(models)


def run_offline() -> None:
    context.configure(
        url=get_database_url(),
        target_metadata=Base.metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_with_connection(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()


async def run_online() -> None:
    engine = create_async_engine(get_database_url(), poolclass=pool.NullPool)
    async with engine.connect() as connection:
        await connection.run_sync(run_with_connection)
    await engine.dispose()


if context.config.config_file_name is not None:
    fileConfig(context.config.config_file_name, disable_existing_loggers=False)

import_feature_models()

if context.is_offline_mode():
    run_offline()
else:
    asyncio.run(run_online())
