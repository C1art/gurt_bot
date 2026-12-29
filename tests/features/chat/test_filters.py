import pytest

from gurtbot.features.chat.filters import is_clearly_serious, mentions_self_harm


@pytest.mark.parametrize(
    "text",
    [
        "my grandpa passed away last night",
        "they put my cat down this morning",
        "we had to put him down",
        "my dad's in the hospital",
        "mom has cancer",
        "her dad just died",
        "going to the funeral tomorrow",
    ],
)
def test_clearly_serious_messages_are_recognized(text: str) -> None:
    assert is_clearly_serious(text)


@pytest.mark.parametrize(
    "text",
    [
        "this queue is so long im gonna kms",
        "if i lose one more round im killing myself",
        "this group project is gonna be the death of me",
        "i died to the first boss again",
        "put the phone down",
        "",
    ],
)
def test_jokes_are_not_mistaken_for_serious_messages(text: str) -> None:
    assert not is_clearly_serious(text)


@pytest.mark.parametrize(
    "text",
    ["kys", "KYSSS", "go kill yourself", "kill urself", "just end it all", "jump off a bridge"],
)
def test_self_harm_wording_is_recognized(text: str) -> None:
    assert mentions_self_harm(text)


@pytest.mark.parametrize("text", ["good luck. don't lose.", "the bridge says no", "get off it", ""])
def test_ordinary_replies_are_not_self_harm(text: str) -> None:
    assert not mentions_self_harm(text)
