from datetime import UTC, datetime, timedelta

from gurtbot.features.chat.recall import Memory, Recall, format_recall, pick_notes

NOON = datetime(2026, 3, 12, 12, tzinfo=UTC)
SAM, ALEX, KIM = 1, 2, 3


def note(id: int, text: str, *people: int, age: int = 0) -> Memory:
    return Memory(
        id, text, None, NOON, NOON - timedelta(days=age), {person: "x" for person in people}
    )


def pick(notes: list[Memory], text: str = "hi", limit: int = 15) -> list[int]:
    picked = pick_notes(notes, target_id=SAM, people={SAM, ALEX}, text=text, limit=limit)
    return [found.id for found in picked]


def test_notes_about_the_people_and_topics_are_picked_best_first() -> None:
    notes = [
        note(1, "likes chess", KIM),
        note(2, "likes chess", ALEX),
        note(3, "likes chess", SAM),
        note(4, "the great soup war of march"),
        note(5, "everyone hates mondays"),
    ]

    assert pick(notes) == [3, 2]
    assert pick(notes, "who started the soup thing") == [3, 2, 4]
    # Common words don't make a topic.
    assert pick([note(6, "they said that about what")], "what about that") == []


def test_recently_used_notes_win_when_there_are_too_many() -> None:
    notes = [note(1, "a", SAM, age=3), note(2, "b", SAM, age=1), note(3, "c", SAM, age=2)]

    assert pick(notes, limit=2) == [2, 3]


def test_notes_use_current_names() -> None:
    memory = Memory(1, "<@1> beat <@2> and <@3>", None, NOON, NOON, {1: "sam", 2: "alex"})

    assert memory.describe({1: "samuel"}) == "samuel beat alex and someone"


def test_remembering_nothing_adds_nothing() -> None:
    assert format_recall(Recall()) == ""
    assert format_recall(Recall(notes=["a"])).endswith("- a\n\nThe chat:\n")
