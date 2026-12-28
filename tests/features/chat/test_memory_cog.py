import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from gurtbot.features.chat.memory_cog import GurtMemory

ME = MagicMock(id=99)
TIME = (datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 2, tzinfo=UTC))


class FakeChannel(discord.abc.Messageable):
    async def _get_channel(self) -> discord.TextChannel:
        raise NotImplementedError

    # Any arguments: only the messages matter here.
    async def history(self, **options: object) -> AsyncIterator[MagicMock]:  # pyright: ignore[reportIncompatibleMethodOverride]
        # Only the visit's own time is read, latest messages first.
        assert (options["after"], options["before"]) == TIME
        assert options["oldest_first"] is False
        for number in (2, 1):
            message = MagicMock(
                id=number,
                clean_content=str(number),
                type=discord.MessageType.default,
                stickers=[],
                attachments=[],
            )
            yield message


def make_cog(channel: object) -> tuple[GurtMemory, MagicMock]:
    memory = MagicMock(
        list_due_visits=AsyncMock(return_value=[MagicMock(channel_id=5)]),
        finish_visit=AsyncMock(),
        drop_visit=AsyncMock(),
        add_reaction=AsyncMock(),
        get_time=MagicMock(return_value=TIME),
    )
    fetch = AsyncMock(side_effect=channel if isinstance(channel, Exception) else None)
    bot = MagicMock(user=ME, fetch_channel=fetch)
    bot.get_channel.return_value = None if isinstance(channel, Exception) else channel
    return GurtMemory(bot, memory), memory


def test_due_chats_are_read_oldest_first() -> None:
    cog, memory = make_cog(FakeChannel())

    asyncio.run(cog.write_notes())

    _, messages, gurt_id = memory.finish_visit.await_args.args
    assert [message.id for message in messages] == [1, 2]
    assert gurt_id == 99


def test_chat_that_cannot_be_read_is_dropped() -> None:
    cog, memory = make_cog(discord.NotFound(MagicMock(status=404), "Unknown Channel"))

    asyncio.run(cog.write_notes())

    memory.drop_visit.assert_awaited_once_with(5)


def test_errors_are_logged_and_do_not_stop_the_loop(caplog: pytest.LogCaptureFixture) -> None:
    cog, memory = make_cog(FakeChannel())
    memory.finish_visit.side_effect = RuntimeError("boom")
    asyncio.run(cog.write_notes())
    memory.list_due_visits.side_effect = RuntimeError("database is down")
    asyncio.run(cog.write_notes())

    assert "Could not write notes: channel=5" in caplog.text
    assert "database is down" in caplog.text


@pytest.mark.parametrize(("bot", "counts"), [(False, 1), (True, 0)])
def test_only_reactions_from_people_count(bot: bool, counts: int) -> None:
    cog, memory = make_cog(FakeChannel())
    payload = MagicMock(message_id=7, user_id=2)
    payload.member.bot = bot
    payload.emoji.name = "😂"

    asyncio.run(cog.on_raw_reaction_add(payload))

    assert memory.add_reaction.await_count == counts
