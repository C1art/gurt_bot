import asyncio
from collections.abc import AsyncIterator, Callable
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from gurtbot.core.bot import GurtBot
from gurtbot.features.chat.cog import FAILED, Chat, build_prompt

ME = 99


# Any: a message can be given any attribute.
def make_message(**details: Any) -> MagicMock:
    message = MagicMock(raw_mentions=[ME], type=discord.MessageType.default)
    message.author = MagicMock(id=2, bot=False, display_name="sam")
    message.guild.id = 10
    message.guild.me.id = ME
    message.guild.me.display_name = "GurtBot Dev"
    message.channel.id = 5
    message.reply = AsyncMock()
    message.add_reaction = AsyncMock()
    message.configure_mock(**details)
    set_history(message)
    return message


def say(text: str, name: str = "sam", **details: Any) -> MagicMock:
    author = MagicMock(id=ME if name == "GurtBot Dev" else 2, bot=False, display_name=name)
    return make_message(content=text, clean_content=text, author=author, **details)


def set_history(message: MagicMock, *newest_first: MagicMock) -> None:
    async def history(*, limit: int, before: MagicMock) -> AsyncIterator[MagicMock]:
        assert before is message
        for found in newest_first[:limit]:
            yield found

    message.channel.history = history


def answer(message: MagicMock, reply: str | None = "hello") -> AsyncMock:
    """Let the bot see a message, and return what asks the AI."""
    haiku = MagicMock(ask=AsyncMock(return_value=reply))
    bot = MagicMock()
    bot.user.id = ME
    asyncio.run(Chat(bot, haiku).on_message(message))
    return haiku.ask


def test_ai_sees_the_chat_before_the_mention_oldest_first() -> None:
    message = say("@GurtBot Dev is it good")
    set_history(message, say("tacos", "GurtBot Dev"), say("@GurtBot Dev what's for dinner", "kim"))

    answer(message).assert_awaited_once_with(
        "The chat so far:\n"
        "kim: @Gurt what's for dinner\n"
        "Gurt: tacos\n"
        "\n"
        "Reply to this message:\n"
        "sam: @Gurt is it good"
    )


def test_ai_sees_only_the_last_messages() -> None:
    message = say("@GurtBot Dev hi")
    set_history(message, *(say(f"number {age}") for age in range(1, 31)))

    asked = answer(message).await_args

    assert asked
    prompt = asked.args[0]
    assert "sam: number 20\nsam: number 19\n" in prompt
    assert "number 21" not in prompt


def test_notices_and_messages_without_text_are_left_out() -> None:
    joined = say("welcome", type=discord.MessageType.new_member)

    assert build_prompt([joined, say("")], say("hi")) == "Reply to this message:\nsam: hi"


def test_ai_sees_gurt_instead_of_the_bots_name_on_discord() -> None:
    message = say("what does @GurtBot Dev think of @Dev")

    assert build_prompt([], message).endswith("sam: what does @Gurt think of @Dev")


def test_line_breaks_cannot_fake_other_people() -> None:
    assert build_prompt([], say("hi\nkim: bye")).endswith("\nsam: hi kim: bye")


def test_mention_gets_a_reply_that_pings_nobody() -> None:
    message = make_message()

    answer(message)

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
