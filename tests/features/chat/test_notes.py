from datetime import UTC, datetime, timedelta

import pytest

from gurtbot.features.chat.notes import (
    MAX_CHAT_LENGTH,
    build_transcript,
    cut_visit,
    find_people,
    is_private,
    link_names,
)
from gurtbot.features.chat.prompt import ChatMessage

NOON = datetime(2026, 3, 12, 12, tzinfo=UTC)
GURT = 99


def say(author: int, name: str, text: str, minute: float = 0) -> ChatMessage:
    return ChatMessage(1, author, name, text, NOON + timedelta(minutes=minute))


@pytest.mark.parametrize(
    "text",
    [
        "sam is depressed",
        "alex got laid off",
        "sam's girlfriend hates soup",
        "kim makes kys jokes",
        "sam's mom is loud",
        "alex owes sam money",
    ],
)
def test_private_topics_are_recognized(text: str) -> None:
    assert is_private(text)


@pytest.mark.parametrize(
    "text",
    [
        "sam blames the controller",
        "alex is at war with the geese",
        "kim uses she/her",
        "grandmaster",
    ],
)
def test_jokes_are_not_private(text: str) -> None:
    assert not is_private(text)


def test_transcript_tells_people_with_the_same_name_apart() -> None:
    messages = [say(1, "sam", "a"), say(2, "sam", "b"), say(GURT, "Gurt", "c"), say(1, "sam", "d")]
    transcript = build_transcript(messages, GURT)

    assert transcript
    assert transcript.text == "sam: a\nsam (2): b\nGurt: c\nsam: d"
    assert transcript.people == {"sam": 1, "sam (2)": 2}


def test_transcript_needs_gurt_and_a_few_messages() -> None:
    people = [say(1, "sam", str(number)) for number in range(5)]

    assert build_transcript(people, GURT) is None
    assert build_transcript([*people[:2], say(GURT, "Gurt", "hi")], GURT) is None


def test_long_chats_are_cut_at_the_start() -> None:
    messages = [say(1, "sam", f"{number} " + "word " * 50) for number in range(99)]
    transcript = build_transcript([*messages, say(GURT, "Gurt", "last")], GURT)

    assert transcript
    assert len(transcript.text) <= MAX_CHAT_LENGTH
    assert transcript.text.endswith("Gurt: last")


def test_only_the_visited_chat_is_kept() -> None:
    minutes = (-20, -4, 1, 10, 19, 31, 32)
    messages = [say(1, "sam", str(minute), minute) for minute in minutes]

    assert [found.text for found in cut_visit(messages, NOON)] == ["-4", "1", "10", "19"]
    # After a long time off, only newer messages may be left.
    assert cut_visit(messages[-2:], NOON) == []


def test_names_become_mentions_only_as_whole_words() -> None:
    people = {"sam": 1, "sam the man": 2, "kim": 3}
    text = "sam the man beat sam at samba"
    about = find_people(text, ["kim"], people)

    assert about == {1: "sam", 2: "sam the man", 3: "kim"}
    assert link_names(text, about) == "<@2> beat <@1> at samba"
