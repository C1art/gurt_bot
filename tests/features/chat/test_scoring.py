import pytest

from gurtbot.features.chat.scoring import get_join_chance


@pytest.mark.parametrize(
    ("text", "chance"),
    [
        ("i saw gurt eat a whole tire", 0.15),
        ("gurt is so stupid", 0.45),
        ("nobody asked you gurt", 0.45),
        ("hey gurt, you up?", 0.80),
        ("gurt who won", 0.80),
        ("gurt can you not", 0.80),
        ("is gurt awake today", 0.50),
        ("GurtBot what is this", 0.80),
        ("yo gurt, who's winning tonight?", 0.80),
        ("did gurt ever answer you?", 0.50),
    ],
)
def test_messages_that_sound_meant_for_gurt_score_higher(text: str, chance: float) -> None:
    assert get_join_chance(text, spoke_recently=False, is_to_someone_else=False) == chance


@pytest.mark.parametrize("text", ["", "hello", "yogurt?", "yo gurt", "YOOO, GURT!!", "gurtrude"])
def test_messages_without_the_name_or_with_just_a_greeting_never_count(text: str) -> None:
    assert get_join_chance(text, spoke_recently=True, is_to_someone_else=False) == 0


def test_chance_depends_on_the_chat_and_stays_within_bounds() -> None:
    def score(text: str, *, spoke: bool = False, to_other: bool = False) -> float:
        return get_join_chance(text, spoke_recently=spoke, is_to_someone_else=to_other)

    assert score("i like gurt a lot", spoke=True) == 0.40
    assert score("gurt you up?", to_other=True) == 0.50
    assert score("i like gurt a lot", to_other=True) == 0.05
    assert score("gurt you up?", spoke=True) == 0.90
