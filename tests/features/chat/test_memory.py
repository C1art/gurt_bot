import asyncio
from collections.abc import Coroutine
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import text as sql

from gurtbot.core.database import Sessions
from gurtbot.core.errors import UserError
from gurtbot.features.chat.ai import Note, Notes
from gurtbot.features.chat.memory import MAX_KEPT_NOTES, MemoryService
from gurtbot.features.chat.memory_repo import MemoryRepo
from gurtbot.features.chat.pacing import MONTHLY_BUDGET
from gurtbot.features.chat.prompt import ChatMessage, select_chat
from gurtbot.features.chat.recall import Memory, Recall
from gurtbot.features.chat.repo import ChatRepo

SERVER = 1
CHANNEL = 5
GURT = 99
# Larger than 32 bits, like real Discord IDs.
ALEX = 900_000_000_000_000_001
SAM = 900_000_000_000_000_002
NAMES = {ALEX: "alex", SAM: "sam", GURT: "Gurt"}
START = datetime(2026, 3, 12, 12, tzinfo=UTC)


class FakeNoteTaker:
    def __init__(self) -> None:
        self.answer: Notes | None = Notes(1000)
        self.asked: list[str] = []

    async def take_notes(self, instructions: str, chat: str) -> Notes | None:
        self.asked.append(chat)
        return self.answer


class Diary:
    """Runs the service synchronously, with defaults for the details a test doesn't care about."""

    def __init__(self, sessions: Sessions, runner: asyncio.Runner) -> None:
        self.ai = FakeNoteTaker()
        self.now = START
        self.sayings = [(ALEX, "soup is a drink")]
        self.sessions = sessions
        self._runner = runner
        self.service = MemoryService(sessions, self.ai, self.get_sayings, lambda: self.now)

    async def get_sayings(self, server_id: int) -> list[tuple[int, str]]:
        return self.sayings

    # Any: the types a coroutine sends and receives don't matter here.
    def run[T](self, coroutine: Coroutine[Any, Any, T]) -> T:
        return self._runner.run(coroutine)

    def visit(self, *lines: tuple[int, str], server: int = SERVER) -> None:
        """Have a chat with Gurt that then goes quiet, and let Gurt write notes about it."""
        messages = [
            ChatMessage(number, person, NAMES[person], text, self.now)
            for number, (person, text) in enumerate(
                [(GURT, "hi"), *(lines or [(SAM, "a"), (ALEX, "b"), (SAM, "c")])]
            )
        ]
        self.run(self.service.note_visit(server, CHANNEL, CHANNEL))
        self.now += timedelta(minutes=10)
        self.finish(messages)

    def finish(self, messages: list[ChatMessage]) -> None:
        for visit in self.run(self.service.list_due_visits()):
            self.run(self.service.finish_visit(visit, messages, GURT))

    def note(self, *notes: Note, server: int = SERVER) -> None:
        self.ai.answer = Notes(1000, notes)
        self.visit(server=server)

    def list(self, person: int | None = None, *, server: int = SERVER) -> list[Memory]:
        try:
            return list(self.run(self.service.get_page(server, 1, person)).memories)
        except UserError:
            return []

    def recall(self, text: str = "hi", *, hidden: set[int] | None = None) -> Recall:
        chat = select_chat([ChatMessage(1, SAM, "samuel", text, self.now)], 1)
        assert chat
        return self.run(self.service.recall(SERVER, chat, hidden or set()))

    def laugh(self, said: str = "is soup a drink", *emoji: str) -> None:
        self.service.watch_reply(
            7, server_id=SERVER, person_id=SAM, name="sam", said=said, reply="no"
        )
        for person, found in enumerate(emoji or ("😂", "💀")):
            self.run(self.service.add_reaction(7, person, found))


@pytest.fixture
def diary(sessions: Sessions, runner: asyncio.Runner) -> Diary:
    return Diary(sessions, runner)


def test_notes_are_written_and_come_back_with_current_names(diary: Diary) -> None:
    diary.note(Note("sam puts milk in soup", ["sam"]))

    assert "sam: a\nalex: b\nsam: c" in diary.ai.asked[0]
    assert diary.recall().notes == ["samuel puts milk in soup"]
    assert [memory.text for memory in diary.list(SAM)] == [f"<@{SAM}> puts milk in soup"]
    assert diary.list(ALEX) == []
    assert diary.list(server=2) == []


def test_notes_wait_until_the_chat_is_quiet(diary: Diary) -> None:
    diary.run(diary.service.note_visit(SERVER, CHANNEL, CHANNEL))
    chat = [ChatMessage(n, p, NAMES[p], "x", START) for n, p in enumerate((GURT, SAM, ALEX, SAM))]
    diary.finish(chat)
    assert not diary.ai.asked

    # Someone wrote after 9 minutes, so it takes until minute 19.
    chat.append(ChatMessage(9, SAM, "sam", "still here", START + timedelta(minutes=9)))
    for minute, asked in ((10, 0), (18, 0), (19, 1), (30, 1)):
        diary.now = START + timedelta(minutes=minute)
        diary.finish(chat)
        assert len(diary.ai.asked) == asked


def test_busy_chat_gets_notes_after_45_minutes(diary: Diary) -> None:
    diary.run(diary.service.note_visit(SERVER, CHANNEL, CHANNEL))
    # Only the latest messages are read, and the first of those was long after the start.
    chat = [
        ChatMessage(n, (ALEX, SAM)[n % 2], "x", f"message {n}", START + timedelta(seconds=n * 6))
        for n in range(150, 450)
    ]
    diary.now += timedelta(minutes=44)
    diary.finish(chat[:-10])
    assert not diary.ai.asked

    diary.now += timedelta(minutes=10)
    diary.finish(chat)
    assert "message 449" in diary.ai.asked[0]


@pytest.mark.parametrize(
    "text",
    ["my dad passed away", "my dad's in the hospital"],
)
def test_serious_chat_is_never_sent(diary: Diary, text: str) -> None:
    diary.visit((SAM, "a"), (ALEX, text), (SAM, "b"), (ALEX, "c"))

    assert not diary.ai.asked


def test_private_messages_and_opted_out_people_are_left_out(diary: Diary) -> None:
    async def opt_out() -> None:
        async with diary.sessions.begin() as session:
            await ChatRepo(session).add_opt_out(SERVER, ALEX)

    diary.run(opt_out())
    diary.visit(
        (SAM, "one"),
        (ALEX, "secret"),
        (SAM, "i got laid off"),
        (SAM, "gonna kms"),
        (SAM, "two"),
        (SAM, "three"),
    )

    assert "sam: one\nsam: two\nsam: three" in diary.ai.asked[0]
    assert "secret" not in diary.ai.asked[0]


@pytest.mark.parametrize("table", ["server", "channel", "serious"])
def test_nothing_is_noted_where_gurt_is_off_or_it_got_serious(diary: Diary, table: str) -> None:
    async def change() -> None:
        async with diary.sessions.begin() as session:
            repo = ChatRepo(session)
            if table == "server":
                (await repo.lock_server(SERVER)).is_on = False
                return
            channel = await repo.lock_channel(SERVER, CHANNEL)
            if table == "channel":
                channel.is_on = False
            else:
                channel.serious_until = START + timedelta(hours=1)

    diary.run(change())
    diary.visit()

    assert not diary.ai.asked


def test_what_was_said_while_it_was_serious_is_left_out(diary: Diary) -> None:
    async def end_serious_time() -> None:
        async with diary.sessions.begin() as session:
            channel = await ChatRepo(session).lock_channel(SERVER, CHANNEL)
            channel.serious_until = START

    diary.run(end_serious_time())
    diary.run(diary.service.note_visit(SERVER, CHANNEL, CHANNEL))
    diary.now += timedelta(minutes=20)
    diary.finish(
        [
            ChatMessage(n, SAM, "sam", f"message {n}", START + timedelta(minutes=n))
            for n in range(-4, 5)
        ]
    )

    assert "message 0" in diary.ai.asked[0]
    assert "message -" not in diary.ai.asked[0]


def test_replacing_a_note_while_everything_is_forgotten(diary: Diary) -> None:
    diary.note(Note("soup war"))
    (old,) = diary.list()
    diary.ai.answer = Notes(1000, [Note("soup peace", replaces=old.id)])

    chat = [ChatMessage(n, SAM, "sam", "soup", diary.now) for n in range(4)]
    diary.run(diary.service.note_visit(SERVER, CHANNEL, CHANNEL))
    diary.now += timedelta(hours=1)
    (visit,) = diary.run(diary.service.list_due_visits())
    blocked = sql("SELECT EXISTS (SELECT 1 FROM pg_locks WHERE NOT granted)")

    async def forget_while_writing() -> None:
        async with diary.sessions.begin() as session:
            await ChatRepo(session).lock_server(SERVER)
            writing = asyncio.create_task(diary.service.finish_visit(visit, chat, GURT))
            async with asyncio.timeout(5):
                while not await session.scalar(blocked):  # noqa: ASYNC110 - no event for this
                    await asyncio.sleep(0.01)
            # In the wrong order, both would now wait for each other.
            await MemoryRepo(session).delete_memories(SERVER, [old.id])
        await writing

    diary.run(forget_while_writing())

    assert [memory.text for memory in diary.list()] == ["soup peace"]


def test_unwanted_notes_are_dropped(diary: Diary) -> None:
    diary.note(Note("sam is depressed"), Note(" "), Note("x" * 201), Note("soup war"))
    # Only the first three are considered.
    assert diary.list() == []

    diary.ai.answer = Notes(1000, [Note("soup war")], is_serious=True)
    diary.visit()
    assert diary.list() == []


def test_people_can_ask_gurt_to_remember_something(diary: Diary) -> None:
    messages = [ChatMessage(1, ALEX, "alex", "hi", START), ChatMessage(2, SAM, "sam", "x", START)]
    chat = select_chat(messages, 2)
    assert chat

    for text in ("alex owes sam a soup", "bob hates soup", "alex has depression"):
        diary.run(diary.service.remember(SERVER, SAM, text, chat))

    # What isn't about anyone in the chat belongs to whoever asked.
    assert [(memory.text, set(memory.people)) for memory in diary.list()] == [
        ("bob hates soup", {SAM}),
        (f"<@{ALEX}> owes <@{SAM}> a soup", {ALEX, SAM}),
    ]


def test_names_are_not_mistaken_for_private_topics(diary: Diary) -> None:
    messages = [ChatMessage(1, SAM, "soup mom", "x", START)]
    chat = select_chat(messages, 1)
    assert chat
    diary.run(diary.service.remember(SERVER, SAM, "soup mom loves soup", chat))

    assert len(diary.list(SAM)) == 1


def test_new_note_can_replace_only_an_old_one_it_saw(diary: Diary) -> None:
    diary.note(Note("sam likes soup"))
    diary.note(Note("elsewhere"), server=2)
    old, elsewhere = diary.list()[0].id, diary.list(server=2)[0].id

    diary.note(Note("sam loves soup", replaces=old), Note("soup war", replaces=elsewhere))

    assert f"{old}: sam likes soup" in diary.ai.asked[-1]
    assert [memory.text for memory in diary.list()] == ["soup war", f"<@{SAM}> loves soup"]
    assert len(diary.list(server=2)) == 1


def test_least_used_notes_make_room(diary: Diary) -> None:
    diary.note(Note("sam likes soup"))
    for start in range(0, MAX_KEPT_NOTES, 3):
        diary.note(*(Note(f"thing {number}") for number in range(start, start + 3)))
        # Keeps the oldest note in use.
        assert diary.recall().notes

    page = diary.run(diary.service.get_page(SERVER, 99))
    assert page.total == MAX_KEPT_NOTES
    assert page.memories[-1].text == f"<@{SAM}> likes soup"
    assert "thing 0" not in {memory.text for memory in page.memories}


def test_unused_notes_fade(diary: Diary) -> None:
    diary.note(Note("sam likes soup"))
    diary.now += timedelta(days=59)
    assert diary.recall().notes
    diary.now += timedelta(days=60)
    assert not diary.recall().notes

    diary.note(Note("soup war"))
    assert [memory.text for memory in diary.list()] == ["soup war"]


def test_two_laughs_make_a_reply_worth_remembering(diary: Diary) -> None:
    diary.laugh("is soup a drink", "😂", "👍", "🙄")
    assert diary.list() == []
    diary.laugh("is soup a drink", "☠️", "kekw")

    assert diary.recall().laughs == [("is soup a drink", "no")]
    # More laughs don't save it again.
    diary.run(diary.service.add_reaction(7, 5, "😂"))
    assert len(diary.list(SAM)) == 1


@pytest.mark.parametrize("said", ["im gonna kms", "my mom hates soup", "word " * 50])
def test_laughs_at_touchy_or_long_messages_are_not_kept(diary: Diary, said: str) -> None:
    diary.laugh(said)

    assert diary.list() == []


def test_sayings_leave_out_what_should_stay_out(diary: Diary) -> None:
    diary.sayings = [(ALEX, "a"), (SAM, "b"), (SAM, "im gonna kms"), (SAM, "x" * 151)]

    assert diary.recall().sayings == ["a", "b"]
    assert diary.recall(hidden={ALEX}).sayings == ["b"]


def test_people_can_only_forget_what_is_about_them(diary: Diary) -> None:
    diary.note(Note("sam likes soup"), Note("alex likes tea"))
    tea, soup = diary.list()

    with pytest.raises(UserError, match=f"no memory #{tea.id} about you"):
        diary.run(diary.service.forget(SERVER, tea.id, SAM))
    with pytest.raises(UserError, match="no memory"):
        diary.run(diary.service.forget(2, tea.id))
    diary.run(diary.service.forget(SERVER, soup.id, SAM))
    assert diary.list() == [tea]
    diary.run(diary.service.forget(SERVER, tea.id))
    assert diary.list() == []


def test_forgetting_everything_covers_pending_notes_and_laughs(diary: Diary) -> None:
    diary.note(Note("sam likes soup"), Note("alex likes tea"))
    diary.laugh("is soup a drink", "😂")
    diary.run(diary.service.note_visit(SERVER, CHANNEL, CHANNEL))
    diary.run(diary.service.forget_all(SERVER, SAM))
    diary.run(diary.service.add_reaction(7, 5, "💀"))
    diary.now += timedelta(hours=1)

    assert [memory.people for memory in diary.list()] == [{ALEX: "alex"}]
    assert not diary.run(diary.service.list_due_visits())
    diary.run(diary.service.forget_all(SERVER))
    assert diary.list() == []


def test_notes_cost_money_but_no_replies(diary: Diary) -> None:
    async def look() -> tuple[int, int]:
        async with diary.sessions() as session:
            repo = ChatRepo(session)
            before = START - timedelta(days=1)
            return (
                await repo.sum_costs(SERVER, after=before),
                len(await repo.list_call_times(SERVER, after=before)),
            )

    diary.ai.answer = Notes(MONTHLY_BUDGET)
    diary.visit()
    assert diary.run(look()) == (MONTHLY_BUDGET, 0)

    # The budget is used up now.
    diary.visit()
    assert len(diary.ai.asked) == 1


def test_problem_with_the_ai_is_not_retried(diary: Diary) -> None:
    diary.ai.answer = None
    diary.visit()

    assert len(diary.ai.asked) == 1
    assert not diary.run(diary.service.list_due_visits())
