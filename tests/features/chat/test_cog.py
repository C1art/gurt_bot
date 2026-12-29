import asyncio
from collections.abc import Callable
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from gurtbot.core.bot import GurtBot
from gurtbot.features.chat.cog import FAILED, Chat

ME = 99


# Any: a message can be given any attribute.
def make_message(**details: Any) -> MagicMock:
    message = MagicMock(raw_mentions=[ME], clean_content="@GurtBot Dev hi")
    message.author.bot = False
    message.guild.id = 10
    message.guild.me.display_name = "GurtBot Dev"
    message.channel.id = 5
    message.reply = AsyncMock()
    message.add_reaction = AsyncMock()
    message.configure_mock(**details)
    return message


def answer(message: MagicMock, reply: str | None = "hello") -> AsyncMock:
    """Let the bot see a message, and return what asks the AI."""
    haiku = MagicMock(ask=AsyncMock(return_value=reply))
    bot = MagicMock()
    bot.user.id = ME
    asyncio.run(Chat(bot, haiku).on_message(message))
    return haiku.ask


def test_ai_sees_gurt_instead_of_the_bots_name_on_discord() -> None:
    message = make_message(clean_content="what does @GurtBot Dev think of @Dev")

    answer(message).assert_awaited_once_with("what does @Gurt think of @Dev")


def test_mention_gets_a_reply_that_pings_nobody() -> None:
    message = make_message()

    ask = answer(message)

    ask.assert_awaited_once_with("@Gurt hi")
    message.reply.assert_awaited_once()
    assert message.reply.await_args.args == ("hello",)
    allowed = message.reply.await_args.kwargs["allowed_mentions"]
    assert allowed.to_dict() == discord.AllowedMentions.none().to_dict()


@pytest.mark.parametrize(
    "details",
    [
        {"raw_mentions": []},
        # A reply to the bot, which pings it without a mention in the text.
        {"raw_mentions": [], "mentions": [MagicMock(id=ME)]},
        {"raw_mentions": [7]},
        {"author": MagicMock(bot=True)},
        {"guild": None},
    ],
)
def test_only_mentions_by_people_in_servers_are_sent(details: dict[str, Any]) -> None:
    message = make_message(**details)

    answer(message).assert_not_awaited()

    message.reply.assert_not_awaited()


def test_failure_is_shown_with_a_reaction() -> None:
    message = make_message()

    answer(message, None)

    message.add_reaction.assert_awaited_once_with(FAILED)
    message.reply.assert_not_awaited()


def test_reply_fits_in_a_message() -> None:
    message = make_message()

    answer(message, "a" * 3000)

    assert len(message.reply.await_args.args[0]) == 2000


def test_missing_permission_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    error = discord.Forbidden(MagicMock(status=403), "Missing Access")
    message = make_message(reply=AsyncMock(side_effect=error))

    answer(message)

    assert "Could not answer a mention: server=10 channel=5" in caplog.text


def test_mention_gets_no_other_automatic_reply() -> None:
    bot = MagicMock()
    bot.user.id = ME
    chat = Chat(bot, MagicMock())

    assert not asyncio.run(chat.allows_automatic_reply(make_message()))
    assert asyncio.run(chat.allows_automatic_reply(make_message(raw_mentions=[])))


def test_chat_has_no_commands(load_bot: Callable[[], GurtBot]) -> None:
    bot = load_bot()

    assert bot.get_cog("Chat")
    assert not {"gurt", "gurt-admin"} & {command.name for command in bot.tree.get_commands()}


def test_without_a_key_only_chat_is_off(
    load_bot: Callable[[], GurtBot],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("INFO")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")

    bot = load_bot()

    assert bot.get_cog("quote")
    assert bot.get_cog("Chat") is None
    assert "Chat is off because ANTHROPIC_API_KEY is not set" in caplog.text
