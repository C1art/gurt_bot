import asyncio
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from gurtbot.core.bot import GurtBot
from gurtbot.features.replies.cog import Replies
from gurtbot.features.replies.service import ReplyService


def make_bot(*, allows_reply: bool = True) -> MagicMock:
    return MagicMock(allows_automatic_reply=AsyncMock(return_value=allows_reply))


def make_message(*, bot: bool = False, in_server: bool = True) -> MagicMock:
    message = MagicMock(content="yogurt")
    message.author.bot = bot
    message.channel.id = 5
    message.channel.send = AsyncMock()
    if in_server:
        message.guild.id = 10
    else:
        message.guild = None
    return message


def test_loaded_bot_listens_to_messages() -> None:
    async def load() -> GurtBot:
        bot = GurtBot()
        await bot.load_features()
        return bot

    cog = asyncio.run(load()).get_cog("Replies")

    assert cog is not None
    assert [name for name, _ in cog.get_listeners()] == ["on_message"]


@pytest.mark.parametrize(
    ("bot", "in_server", "replies"), [(False, True, 1), (True, True, 0), (False, False, 0)]
)
def test_only_people_in_servers_get_a_reply(bot: bool, in_server: bool, replies: int) -> None:
    message = make_message(bot=bot, in_server=in_server)

    asyncio.run(Replies(make_bot(), ReplyService()).on_message(message))

    assert message.channel.send.await_count == replies


def test_missing_send_permission_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    message = make_message()
    message.channel.send.side_effect = discord.Forbidden(MagicMock(status=403), "Missing Access")

    asyncio.run(Replies(make_bot(), ReplyService()).on_message(message))

    assert "Not allowed to send messages: server=10 channel=5" in caplog.text


def test_other_features_can_hold_back_the_reply() -> None:
    message = make_message()

    asyncio.run(Replies(make_bot(allows_reply=False), ReplyService()).on_message(message))

    message.channel.send.assert_not_awaited()
