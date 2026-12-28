import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from discord.ext import commands

from gurtbot.core import bot as bot_module
from gurtbot.core.bot import GurtBot


def test_message_content_is_the_only_privileged_intent_requested() -> None:
    intents = GurtBot().intents

    assert intents.message_content
    assert not (intents.members or intents.presences)


def test_broken_feature_stops_startup(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / "broken_feature.py").write_text("raise RuntimeError('broken')")
    monkeypatch.setattr(sys, "path", [str(tmp_path), *sys.path])
    monkeypatch.setattr(bot_module, "find_features", lambda: ["broken_feature"])
    bot = GurtBot()
    sync = AsyncMock()
    monkeypatch.setattr(bot.tree, "sync", sync)

    with pytest.raises(commands.ExtensionFailed):
        asyncio.run(bot.setup_hook())
    sync.assert_not_awaited()


def test_commands_sync_once_after_features_load(monkeypatch: pytest.MonkeyPatch) -> None:
    bot = GurtBot()
    synced: list[list[str]] = []

    async def record_sync() -> list[object]:
        synced.append([command.name for command in bot.tree.get_commands()])
        return []

    monkeypatch.setattr(bot.tree, "sync", record_sync)
    asyncio.run(bot.setup_hook())

    assert len(synced) == 1
    assert "ping" in synced[0]


def test_sync_remembers_slash_command_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    slash = MagicMock(id=11, type=discord.AppCommandType.chat_input)
    slash.name = "ping"
    menu = MagicMock(id=22, type=discord.AppCommandType.message)
    menu.name = "Save quote"
    bot = GurtBot()
    monkeypatch.setattr(bot.tree, "sync", AsyncMock(return_value=[slash, menu]))

    asyncio.run(bot.sync_commands())

    assert bot.command_ids == {"ping": 11}


def test_failed_sync_is_logged_and_does_not_stop_startup(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    bot = GurtBot()
    monkeypatch.setattr(bot.tree, "sync", AsyncMock(side_effect=RuntimeError("discord is down")))

    asyncio.run(bot.setup_hook())

    assert "Command sync failed" in caplog.text
    assert "discord is down" in caplog.text


def test_disabled_features_are_skipped(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("DISABLED_FEATURES", "quotes, qoutes")
    bot = GurtBot()

    asyncio.run(bot.load_features())

    names = {command.name for command in bot.tree.get_commands()}
    assert "quote" not in names
    assert "ping" in names
    assert "DISABLED_FEATURES has an unknown feature: qoutes" in caplog.text


def test_any_feature_can_hold_back_automatic_replies() -> None:
    bot = GurtBot()
    message = MagicMock()

    assert asyncio.run(bot.allows_automatic_reply(message))
    bot.reply_checks += [AsyncMock(return_value=True), AsyncMock(return_value=False)]
    assert not asyncio.run(bot.allows_automatic_reply(message))


def test_sayings_come_from_every_source() -> None:
    bot = GurtBot()
    bot.saying_sources += [AsyncMock(return_value=[(1, "a")]), AsyncMock(return_value=[(2, "b")])]

    assert asyncio.run(bot.get_sayings(10)) == [(1, "a"), (2, "b")]
