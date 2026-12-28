import asyncio
import os
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from dotenv import dotenv_values
from sqlalchemy import URL, make_url, text
from sqlalchemy.ext.asyncio import create_async_engine

from gurtbot.core.bot import GurtBot
from gurtbot.core.database import Base, Sessions, create_engine, create_sessions

ROOT = Path(__file__).parent.parent


def _development_url() -> URL:
    # Read without loading .env, which would also expose the developer's real token.
    for settings in (
        os.environ,
        dotenv_values(ROOT / ".env"),
        dotenv_values(ROOT / ".env.example"),
    ):
        if url := settings.get("DATABASE_URL"):
            return make_url(url)
    raise RuntimeError("DATABASE_URL is missing from .env.example")


DEVELOPMENT_URL = _development_url()
# A separate database, so tests never touch development data.
TEST_URL = DEVELOPMENT_URL.set(database=f"{DEVELOPMENT_URL.database}_test")


@pytest.fixture(autouse=True)
def outside_project(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # Keeps the developer's real .env out of the tests.
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", TEST_URL.render_as_string(hide_password=False))
    # Loads every feature. No test makes a request with it.
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.delenv("DISABLED_FEATURES", raising=False)


@pytest.fixture(scope="session")
def migrated_database() -> None:
    asyncio.run(_recreate_test_database())
    config = Config()
    config.set_main_option("script_location", str(ROOT / "migrations"))
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setenv("DATABASE_URL", TEST_URL.render_as_string(hide_password=False))
        command.upgrade(config, "head")


async def _recreate_test_database() -> None:
    engine = create_async_engine(DEVELOPMENT_URL, isolation_level="AUTOCOMMIT")
    async with engine.connect() as connection:
        await connection.execute(
            text(f'DROP DATABASE IF EXISTS "{TEST_URL.database}" WITH (FORCE)')
        )
        await connection.execute(text(f'CREATE DATABASE "{TEST_URL.database}"'))
    await engine.dispose()


@pytest.fixture
def load_bot() -> Callable[[], GurtBot]:
    """Makes a bot with every feature that is enabled when it's called."""

    async def load() -> GurtBot:
        bot = GurtBot()
        await bot.load_features()
        return bot

    return lambda: asyncio.run(load())


@pytest.fixture
def runner() -> Iterator[asyncio.Runner]:
    """Runs coroutines on one event loop, which database connections are tied to."""
    with asyncio.Runner() as runner:
        yield runner


@pytest.fixture
def sessions(migrated_database: None, runner: asyncio.Runner) -> Iterator[Sessions]:
    """Sessions on a migrated database that is emptied after the test."""
    engine = create_engine()
    yield create_sessions(engine)
    runner.run(_empty(create_sessions(engine)))
    runner.run(engine.dispose())


async def _empty(sessions: Sessions) -> None:
    tables = ", ".join(f'"{table.name}"' for table in Base.metadata.sorted_tables)
    async with sessions.begin() as session:
        await session.execute(text(f"TRUNCATE {tables}"))
