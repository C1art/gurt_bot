import pytest

from gurtbot.features.chat.repetition import find_repeats


def test_habit_is_found_from_the_third_use() -> None:
    assert find_repeats("lol sure", ["lol yeah"], []) == []
    assert find_repeats("LOL, sure", ["lol yeah", "Lol fine"], []) == ["lol"]


def test_topic_that_others_talk_about_can_be_repeated() -> None:
    own = ["avengers was fun", "I liked avengers"]

    assert find_repeats("avengers again?", own, []) == ["avengers"]
    assert find_repeats("avengers again?", own, ["new avengers movie", "avengers tonight?"]) == []


def test_common_words_and_numbers_can_be_repeated() -> None:
    assert find_repeats("maybe 7", ["7 maybe", "7, or 8 maybe"], []) == []
    assert find_repeats("I don't", ["don’t, 7", "7, don't I"], []) == []


@pytest.mark.parametrize("earlier", ["How should I know...", "how should i know, ask kim"])
def test_phrase_is_found_from_the_second_use(earlier: str) -> None:
    assert find_repeats("how should I know", [earlier], []) == ["how should i", "should i know"]


def test_real_conversation_that_got_stuck_on_lol() -> None:
    own = [
        "Avengers: Doomsday, yeah. Dates keep moving so I've stopped trusting any of them.",
        "what what. you asked about the movie, I answered",
        "lol yeah. Ask me again when it's actually in theaters",
        "since when? link or it didn't happen",
        "lol fine. I'm not googling my way out of a chat argument though. You tell me the date",
    ]
    others = [
        "did you hear about the new marvel movie?",
        "Avengers doomsday",
        "google it smart guy",
    ]

    reply = "lol so Avengers: Doomsday is not out yet, that movie is taking forever"

    assert find_repeats(reply, own, others) == ["lol"]
