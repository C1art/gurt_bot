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
        "Today is Tuesday, December 29, 2026, in case it comes up.\n"
        "\n"
        "The chat so far:\n"
        "kim: @Gurt dinner?\n"
        "Gurt: tacos\n"
        "\n"
        "Reply to this message:\n"
        "sam: @Gurt is it good"
    ]


def test_ai_sees_which_messages_were_replied_to() -> None:
    fact = ChatMessage("kim", "sharks are older than trees " + "really " * 20)
    lunch = ChatMessage("sam", "lunch?")
    history = [
        fact,
        lunch,
        ChatMessage("Gurt", "no way", is_gurt=True, replied_to=fact),
        ChatMessage("kim", "look it up", replied_to=ChatMessage("Gurt", "no way", is_gurt=True)),
    ]
    message = ChatMessage("sam", "@Gurt is this true", replied_to=fact)

    _, [asked] = respond(history, "yeah", message=message)

    assert asked.split("\n")[3:] == [
        f"kim: {fact.text}",
        "sam: lunch?",
        f'Gurt (replying to kim: "{fact.text[:100]}..."): no way',
        # Without a quote, because it replies to the message right above it.
        "kim: look it up",
        "",
        "Reply to this message:",
        f'sam (replying to kim: "{fact.text}"): @Gurt is this true',
    ]


def test_replied_to_message_without_text_is_shown_by_name() -> None:
    image = ChatMessage("kim", "")

    _, [asked] = respond([HI], "nice", message=ChatMessage("sam", "@Gurt look", replied_to=image))

    assert asked.endswith("\nsam (replying to kim): @Gurt look")


def test_message_without_a_chat_before_it() -> None:
    _, [asked] = respond([], "sup")

    assert asked.endswith("comes up.\n\nReply to this message:\nsam: hi")


def test_repeated_reply_is_asked_for_again() -> None:
    reply, asked = respond(LOLS, "lol sure", "<message>sure</message>")

    assert reply == "sure"
    first, second = asked
    assert second.startswith(first)
    assert "You were about to write: lol sure\n" in second
    assert 'earlier messages: "lol".' in second


def test_ai_decides_once_whether_a_repeated_word_can_stay() -> None:
    reply, asked = respond(LOLS, "lol sure", "<message>lol fine</message>")

    assert reply == "lol fine"
    assert len(asked) == 2


@pytest.mark.parametrize(
    ("rewrite", "expected"),
    [
        ('Avoid "lol".\n\n<message>sure</message>', "sure"),
        ("<message> lol sure </message> or <message>\nGurt: sure\n</message>", "sure"),
        # Without a clear message, repeating a word is better than showing the thoughts.
        ('Clart is repeating the line. Rewrite without "lol".\n\nsure', "lol sure"),
        ("<message></message>", "lol sure"),
    ],
)
def test_thoughts_about_the_rewrite_are_not_shown(rewrite: str, expected: str) -> None:
    reply, _ = respond(LOLS, "lol sure", rewrite)

    assert reply == expected


@pytest.mark.parametrize("name", ["Gurt: ", 'Gurt (replying to sam: "when (roughly)"): '])
def test_own_name_is_left_out_of_the_reply(name: str) -> None:
    reply, _ = respond([], f"{name}1789")

    assert reply == "1789"


@pytest.mark.parametrize(
    ("replies", "expected"), [((None,), None), (("lol sure", None), "lol sure")]
)
def test_problem_with_the_ai(replies: tuple[str | None, ...], expected: str | None) -> None:
    reply, asked = respond(LOLS, *replies)

    assert reply == expected
    assert len(asked) == len(replies)
