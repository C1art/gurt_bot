import pytest

from gurtbot.features.replies.service import COOLDOWN_SECONDS, ReplyService


@pytest.mark.parametrize(
    "text",
    [
        "yo gurt",
        "Yoo gurt",
        "yoooooo gurt",
        "yogurt",
        "YO, GURT!!",
        "yo\ngurt",
        "_yo gurt_",
        "yo gurtbot",
        "yoghurt",
        "yooogurrrt",
        "I had yogurt for breakfast",
        "two frozen yogurts please",
    ],
)
def test_variations_of_yo_gurt_get_a_reply(text: str) -> None:
    assert ReplyService().get_reply(1, text) is not None


@pytest.mark.parametrize("text", ["", "gurt", "yo", "mayo gurt", "yo what's up gurt", "yo gur"])
def test_other_messages_are_ignored(text: str) -> None:
    assert ReplyService().get_reply(1, text) is None


def test_reply_is_a_yo_of_varying_length() -> None:
    replies = {ReplyService().get_reply(1, "yo gurt") for _ in range(500)}

    assert replies == {"Y" + "o" * count for count in range(3, 13)}


def test_each_channel_has_its_own_cooldown() -> None:
    now = 0.0
    service = ReplyService(lambda: now)

    assert service.get_reply(1, "yogurt")
    now = COOLDOWN_SECONDS - 0.1
    assert service.get_reply(1, "yogurt") is None
    assert service.get_reply(2, "yogurt")
    # Ignored messages don't extend the cooldown.
    now = COOLDOWN_SECONDS
    assert service.get_reply(1, "yogurt")
