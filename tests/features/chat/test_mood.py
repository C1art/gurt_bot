from collections.abc import Sequence
from datetime import UTC, datetime

import pytest

from gurtbot.features.chat.mood import NEUTRAL_MOODS, MoodPicker, split_moods
from gurtbot.features.chat.prompt import DEFAULT_PERSONALITY, build_instructions

NOON = datetime(2026, 3, 12, 12, tzinfo=UTC)


@pytest.mark.parametrize(
    ("personality", "text", "moods"),
    [
        (
            "Be nice.\nMoods: happy, a bit sad.\nBe short.",
            "Be nice.\n\nBe short.",
            ["happy", "a bit sad"],
        ),
        ("mood : happy,, \r\nBe nice.", "Be nice.", ["happy"]),
        ("Be nice.\nMoods: none", "Be nice.", []),
        ("Be nice.\nMoods:", "Be nice.", []),
        ("Be nice in all moods: always.", "Be nice in all moods: always.", NEUTRAL_MOODS),
    ],
)
def test_moods_come_from_their_line(personality: str, text: str, moods: Sequence[str]) -> None:
    assert split_moods(personality) == (text, moods)


def test_default_personality_has_its_own_moods() -> None:
    text, moods = split_moods(DEFAULT_PERSONALITY)

    assert "Moods:" not in text
    assert len(moods) >= 6
    assert moods != NEUTRAL_MOODS


def test_channels_have_their_own_mood_and_new_moods_apply_at_once() -> None:
    picker = MoodPicker(lambda: NOON)

    assert picker.pick(1, []) is None
    assert picker.pick(1, ["happy"]) == "happy"
    assert picker.pick(2, ["sad"]) == "sad"
    assert picker.pick(1, ["happy", "sad"]) == "happy"
    assert picker.pick(1, ["sad"]) == "sad"


def test_without_a_mood_there_is_no_word_about_it() -> None:
    assert "Your mood right now: sleepy." in build_instructions("Be nice.", mood="sleepy")
    assert "Your mood right now" not in build_instructions("Be nice.")
