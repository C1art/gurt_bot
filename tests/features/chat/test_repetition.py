from datetime import UTC, datetime, timedelta

from gurtbot.features.chat.prompt import ChatMessage
from gurtbot.features.chat.repetition import find_worn_out_words, hide_old_replies

NOON = datetime(2026, 3, 12, 12, tzinfo=UTC)


def make_chat(*lines: str) -> list[ChatMessage]:
    return [
        ChatMessage(id, 1, name, text, NOON + timedelta(minutes=id), is_gurt=name == "Gurt")
        for id, (name, text) in enumerate(line.split(": ", 1) for line in lines)
    ]


def get_texts(messages: list[ChatMessage]) -> list[str]:
    return [message.text for message in messages]


def test_only_the_latest_reply_is_kept() -> None:
    chat = make_chat("Gurt: a", "sam: b", "Gurt: c", "sam: d")

    assert get_texts(hide_old_replies(chat)) == ["b", "c", "d"]
    assert get_texts(hide_old_replies(chat, NOON + timedelta(minutes=2))) == ["b", "c", "d"]
    assert get_texts(hide_old_replies(chat, NOON + timedelta(minutes=3))) == ["b", "d"]


def test_words_wear_out_in_the_second_reply() -> None:
    chat = make_chat(
        "Gurt: the void doesn't want tacos",
        "sam: geese geese geese",
        "Gurt: a taco? the void doesn't",
        "Gurt: geese",
    )

    assert find_worn_out_words(chat) == {"void", "taco"}


def test_names_and_long_forgotten_words_are_fine() -> None:
    chat = make_chat("big meow: hi", "Gurt: meow, void", "Gurt: meow, void", "Gurt: no")

    assert find_worn_out_words(chat) == {"void"}
    assert find_worn_out_words([*chat, *make_chat(*["Gurt: no"] * 8)]) == set()
