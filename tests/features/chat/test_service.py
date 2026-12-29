import asyncio
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from gurtbot.features.chat.service import ChatMessage, ChatService

NOW = datetime(2026, 12, 29, 15, 10, tzinfo=UTC)
HI = ChatMessage("sam", "hi")
LOLS = [ChatMessage("Gurt", "lol yeah", is_gurt=True), ChatMessage("Gurt", "lol ok", is_gurt=True)]


def respond(
    history: list[ChatMessage], *replies: str | None, message: ChatMessage = HI
) -> tuple[str | None, list[str]]:
    """Return the reply, and what the AI was asked to get it."""
    ask = AsyncMock(side_effect=replies)
    reply = asyncio.run(ChatService(MagicMock(ask=ask), lambda: NOW).respond(history, message))
    return reply, [call.args[0] for call in ask.await_args_list]


def test_ai_gets_the_date_and_the_chat() -> None:
    history = [ChatMessage("kim", "@Gurt dinner?"), ChatMessage("Gurt", "tacos", is_gurt=True)]

    reply, asked = respond(history, "yeah", message=ChatMessage("sam", "@Gurt is it good"))

    assert reply == "yeah"
    assert asked == [
        "It's Tuesday, December 29, 2026, 03:10 PM UTC.\n"
        "\n"
        "The chat so far:\n"
        "kim: @Gurt dinner?\n"
        "Gurt: tacos\n"
        "\n"
        "Reply to this message:\n"
        "sam: @Gurt is it good"
    ]


def test_message_without_a_chat_before_it() -> None:
    _, [asked] = respond([], "sup")

    assert asked.endswith("UTC.\n\nReply to this message:\nsam: hi")


def test_repeated_reply_is_asked_for_again() -> None:
    reply, asked = respond(LOLS, "lol sure", "sure")

    assert reply == "sure"
    first, second = asked
    assert second.startswith(first)
    assert "You were about to write: lol sure\n" in second
    assert 'earlier messages: "lol".' in second


def test_ai_decides_once_whether_a_repeated_word_can_stay() -> None:
    reply, asked = respond(LOLS, "lol sure", "lol fine")

    assert reply == "lol fine"
    assert len(asked) == 2


@pytest.mark.parametrize(
    ("replies", "expected"), [((None,), None), (("lol sure", None), "lol sure")]
)
def test_problem_with_the_ai(replies: tuple[str | None, ...], expected: str | None) -> None:
    reply, asked = respond(LOLS, *replies)

    assert reply == expected
    assert len(asked) == len(replies)
