import asyncio
from collections.abc import Coroutine
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from gurtbot.core.database import Sessions
from gurtbot.core.errors import UserError
from gurtbot.features.chat.ai import Answer, Notes
from gurtbot.features.chat.memory import MemoryService
from gurtbot.features.chat.pacing import MONTHLY_BUDGET
from gurtbot.features.chat.prompt import DEFAULT_PERSONALITY, ChatMessage
from gurtbot.features.chat.scoring import Cue
from gurtbot.features.chat.service import (
    MAX_UNINVITED_PER_DAY,
    NOTHING,
    ChatService,
    Reply,
)

SERVER = 1
CHANNEL = 5
# Larger than 32 bits, like real Discord IDs.
ALEX = 900_000_000_000_000_001
SAM = 900_000_000_000_000_002
START = datetime(2026, 3, 12, 12, tzinfo=UTC)


class FakeAi:
    def __init__(self) -> None:
        self.answer: Answer | None = Answer(cost=100_000, text="no")
        # Given before the usual answer.
        self.first_answers: list[Answer] = []
        self.asked: list[tuple[str, str]] = []

    async def ask(self, instructions: str, chat: str) -> Answer | None:
        self.asked.append((instructions, chat))
        return self.first_answers.pop(0) if self.first_answers else self.answer

    async def take_notes(self, instructions: str, chat: str) -> Notes | None:
        raise AssertionError("Only the memory service takes notes")


class Room:
    """Runs the service synchronously, with defaults for the details a test doesn't care about."""

    def __init__(self, sessions: Sessions, runner: asyncio.Runner) -> None:
        self.ai = FakeAi()
        self.now = START
        self.roll = 1.0
        self._sessions = sessions
        self._runner = runner
        self.memory = MemoryService(sessions, self.ai, self.get_sayings, lambda: self.now)
        self.service = self.make_service()

    def make_service(self) -> ChatService:
        return ChatService(
            self._sessions, self.ai, self.memory, lambda: self.now, lambda: self.roll
        )

    async def get_sayings(self, server_id: int) -> list[tuple[int, str]]:
        return [(ALEX, "soup is a drink")]

    # Any: the types a coroutine sends and receives don't matter here.
    def run[T](self, coroutine: Coroutine[Any, Any, T]) -> T:
        return self._runner.run(coroutine)

    def say(
        self,
        text: str = "hi",
        *,
        person: int = SAM,
        server: int = SERVER,
        before: tuple[int, str] | None = None,
        cue: Cue = Cue.PING,
    ) -> Reply:
        messages = [ChatMessage(1, before[0], "alex", before[1], self.now)] if before else []
        messages.append(ChatMessage(2, person, "sam", text, self.now))
        return self.run(
            self.service.respond(
                server_id=server,
                channel_id=CHANNEL,
                person_id=person,
                messages=messages,
                target_id=2,
                cue=cue,
            )
        )

    def say_after(self, *replies: str, text: str = "hi") -> Reply:
        """Say something after a few messages of Gurt's, which were a minute apart."""
        start = self.now - timedelta(minutes=len(replies))
        messages = [
            ChatMessage(id, 99, "Gurt", reply, start + timedelta(minutes=id), is_gurt=True)
            for id, reply in enumerate(replies)
        ]
        messages.append(ChatMessage(50, SAM, "sam", text, self.now))
        return self.run(
            self.service.respond(
                server_id=SERVER,
                channel_id=CHANNEL,
                person_id=SAM,
                messages=messages,
                target_id=50,
            )
        )

    def can_answer(self, *, server: int = SERVER, person: int = SAM) -> bool:
        return self.run(self.service.can_answer(server, CHANNEL, person))

    def is_serious(self) -> bool:
        return self.run(self.service.get_channel_state(SERVER, CHANNEL)).is_serious

    def personality(self) -> str:
        return self.run(self.service.get_personality(SERVER))

    def set_personality(self, text: str) -> None:
        self.run(self.service.set_personality(SERVER, ALEX, text))


@pytest.fixture
def room(sessions: Sessions, runner: asyncio.Runner) -> Room:
    return Room(sessions, runner)


def test_answer_is_posted_and_its_cost_is_counted(room: Room) -> None:
    assert room.say("gurt?") == Reply("no")
    assert "sam: gurt?" in room.ai.asked[0][1]

    status = room.run(room.service.get_status(SERVER))
    assert (status.is_on, status.replies_today, status.cost) == (True, 1, 0.0001)


def test_emoji_only_sometimes_comes_with_text(room: Room) -> None:
    room.ai.answer = Answer(0, text="no", emoji="💀")
    assert room.say() == Reply("no")
    room.roll = 0.0
    assert room.say() == Reply("no", "💀")
    room.roll = 1.0
    room.ai.answer = Answer(0, emoji="💀")
    assert room.say() == Reply("", "💀")


def test_reply_is_one_line_of_limited_length(room: Room) -> None:
    room.ai.answer = Answer(0, text="Gurt: a\nb " + "c" * 1000)

    text = room.say().text

    assert text.startswith("a b ccc")
    assert len(text) == 300


def test_reply_with_self_harm_wording_is_dropped(room: Room) -> None:
    room.ai.answer = Answer(0, text="ok go kys then", emoji="💀")

    assert room.say() == NOTHING


def test_ai_noticing_something_serious_silences_the_channel_for_an_hour(room: Room) -> None:
    room.ai.answer = Answer(0, is_real=True, text="oh no")

    assert room.say() == NOTHING
    assert room.is_serious()
    room.now += timedelta(hours=1)
    assert not room.is_serious()


@pytest.mark.parametrize("opted_out", [False, True])
def test_clearly_serious_chat_is_never_sent(room: Room, opted_out: bool) -> None:
    if opted_out:
        room.run(room.service.opt_out(SERVER, ALEX))

    assert room.say("gurt say something", before=(ALEX, "my dad passed away")) == NOTHING
    assert not room.ai.asked
    assert room.is_serious()


def test_opting_out_hides_messages_until_opting_in(room: Room) -> None:
    room.run(room.service.opt_out(SERVER, ALEX))
    room.say("hi", before=(ALEX, "secret"))
    assert "secret" not in room.ai.asked[-1][1]
    assert not room.can_answer(person=ALEX)
    assert room.can_answer(person=SAM)
    assert room.can_answer(server=2, person=ALEX)
    assert room.run(room.service.is_opted_out(SERVER, ALEX))

    room.run(room.service.opt_in(SERVER, ALEX))
    assert not room.run(room.service.is_opted_out(SERVER, ALEX))
    room.say("hi", before=(ALEX, "secret"))
    assert "secret" in room.ai.asked[-1][1]
    assert room.can_answer(person=ALEX)


def test_running_out_of_replies_is_shown_once(room: Room) -> None:
    for _ in range(8):
        assert room.say().text
    assert room.say() == Reply(emoji="💤")
    # The limit is kept across restarts.
    room.service = room.make_service()
    assert room.say() == Reply(emoji="💤")
    assert room.say() == NOTHING
    assert len(room.ai.asked) == 8

    assert room.say(person=ALEX).text
    room.now += timedelta(minutes=90)
    assert room.say().text


def test_no_reaction_to_a_dark_message_when_out_of_replies(room: Room) -> None:
    for _ in range(8):
        room.say()

    assert room.say("im gonna kms") == NOTHING


def test_server_limit_is_shared_but_not_across_servers(room: Room) -> None:
    for number in range(25):
        assert room.say(person=number).text

    assert room.say(person=100) == Reply(emoji="💤")
    assert room.say(person=100, server=2).text


def test_admin_can_give_one_person_their_replies_back(room: Room) -> None:
    for person in (SAM, ALEX):
        for _ in range(9):
            room.say(person=person)
    room.run(room.service.reset_usage(2))
    assert room.say() == NOTHING

    room.run(room.service.reset_usage(SERVER, SAM))

    assert [bool(room.say().text) for _ in range(9)] == [True] * 8 + [False]
    assert room.say(person=ALEX) == NOTHING


def test_admin_can_reset_everyone_without_resetting_the_cost(room: Room) -> None:
    for person in range(25):
        room.say(person=person)
    assert not room.say().text

    room.run(room.service.reset_usage(SERVER))

    assert room.say().text
    status = room.run(room.service.get_status(SERVER))
    assert (status.replies_today, status.cost) == (1, 0.0026)


def test_people_can_see_their_own_usage(room: Room) -> None:
    usage = room.run(room.service.get_usage(SERVER, SAM))
    assert (usage.used_today, usage.ready, usage.next_at) == (0, 8, START)
    assert usage.resets_at == START + timedelta(hours=22)

    for _ in range(8):
        room.say()
    # Neither someone else's replies nor joining in uninvited count.
    room.say(person=ALEX)
    room.say(cue=Cue.NAME)

    usage = room.run(room.service.get_usage(SERVER, SAM))
    assert (usage.used_today, usage.ready) == (8, 0)
    assert usage.next_at == START + timedelta(minutes=90)
    assert usage.server_next_at is None
    assert not usage.is_budget_used_up


def test_usage_shows_when_nobody_can_get_replies(room: Room) -> None:
    room.ai.answer = Answer(MONTHLY_BUDGET // 25, text="no")
    for person in range(25):
        room.say(person=person)

    usage = room.run(room.service.get_usage(SERVER, SAM))
    assert (usage.used_today, usage.ready) == (0, 8)
    assert usage.server_next_at == START + timedelta(minutes=15)
    assert usage.is_budget_used_up


def test_usage_is_not_shown_to_those_who_get_no_replies(room: Room) -> None:
    room.run(room.service.opt_out(SERVER, SAM))
    with pytest.raises(UserError, match="opted out"):
        room.run(room.service.get_usage(SERVER, SAM))
    room.run(room.service.turn(SERVER, on=False))
    with pytest.raises(UserError, match="turned off"):
        room.run(room.service.get_usage(SERVER, ALEX))


def test_reset_does_not_raise_the_monthly_budget(room: Room) -> None:
    room.ai.answer = Answer(MONTHLY_BUDGET, text="no")
    room.say()
    room.run(room.service.reset_usage(SERVER))

    assert not room.say().text


def test_monthly_budget_covers_all_servers(room: Room) -> None:
    room.ai.answer = Answer(MONTHLY_BUDGET, text="no")
    assert room.say().text
    assert not room.say(server=2).text

    room.now += timedelta(days=30, seconds=1)
    assert room.say(server=2).text


def test_problem_with_the_ai_is_silent_and_uses_nothing_up(room: Room) -> None:
    room.ai.answer = None
    for _ in range(10):
        assert room.say() == NOTHING

    room.ai.answer = Answer(0, text="no")
    assert room.say().text


def test_joining_in_uses_the_servers_replies_but_not_the_persons(room: Room) -> None:
    for _ in range(8):
        assert room.say(cue=Cue.NAME).text
    for _ in range(8):
        assert room.say().text

    assert room.say() == Reply(emoji="💤")
    assert room.run(room.service.get_status(SERVER)).replies_today == 16


def test_joining_in_has_its_own_daily_limit_and_ends_silently(room: Room) -> None:
    for _ in range(MAX_UNINVITED_PER_DAY):
        assert room.say(cue=Cue.NAME).text
        room.now += timedelta(minutes=15)

    assert room.say(cue=Cue.NAME) == NOTHING
    assert room.say().text


def test_joining_in_stays_out_of_self_harm_talk_and_serious_channels(room: Room) -> None:
    before = (ALEX, "this queue is so long im gonna kms")
    assert room.say("gurt you up?", before=before, cue=Cue.NAME) == NOTHING
    assert not room.ai.asked
    assert room.say("gurt you up?", before=before).text

    room.ai.answer = Answer(0, is_real=True)
    room.say()
    assert room.can_answer()
    assert not room.run(room.service.can_answer(SERVER, CHANNEL, SAM, is_invited=False))


def test_ping_about_something_harmless_ends_the_serious_time(room: Room) -> None:
    joke = room.ai.answer
    room.ai.answer = Answer(0, is_real=True)
    room.say()
    room.say()
    assert room.is_serious()

    room.ai.answer = joke
    room.now += timedelta(minutes=5)
    # Nobody asked Gurt, or the joke is a dark one, so this doesn't tell enough.
    room.say(cue=Cue.NAME)
    room.say(before=(ALEX, "this queue is so long im gonna kms"))
    assert room.is_serious()
    assert room.say() == Reply("no")
    assert not room.is_serious()


def test_follow_ups_use_the_persons_replies_and_end_silently(room: Room) -> None:
    for _ in range(4):
        assert room.say().text
        assert room.say(cue=Cue.FOLLOW_UP).text

    assert room.say(cue=Cue.FOLLOW_UP) == NOTHING
    assert room.say() == Reply(emoji="💤")


def test_ai_is_told_when_nobody_pinged(room: Room) -> None:
    room.say()
    room.say(cue=Cue.NAME)

    (pinged, _), (joining, _) = room.ai.asked
    assert "nobody pinged you" not in pinged
    assert "nobody pinged you" in joining


def make_memory(room: Room) -> None:
    """Let ALEX's message get an answer that makes people laugh."""
    room.memory.watch_reply(
        9, server_id=SERVER, person_id=ALEX, name="alex", said="is soup a drink", reply="no"
    )
    for person in (SAM, ALEX):
        room.run(room.memory.add_reaction(9, person, "😂"))


def test_ai_sees_what_gurt_remembers(room: Room) -> None:
    make_memory(room)
    room.say("hi gurt")

    _, chat = room.ai.asked[0]
    assert "- them: is soup a drink / you: no" in chat
    assert "- soup is a drink" in chat
    assert chat.index("soup is a drink") < chat.index("The chat:") < chat.index("sam: hi gurt")


def test_gurt_remembers_what_it_is_asked_to(room: Room) -> None:
    room.ai.first_answers = [Answer(cost=0, text="fine", remember="sam hates soup")]

    assert room.say("remember that i hate soup") == Reply("fine")
    room.say("hi")
    assert "- sam hates soup" in room.ai.asked[1][1]


def test_nothing_is_remembered_from_a_serious_message(room: Room) -> None:
    room.ai.answer = Answer(cost=0, is_real=True, remember="sam hates soup")
    room.say()

    page = room.run(room.memory.get_page(SERVER, 1))
    assert (page.memories, page.total, page.number, page.count) == ([], 0, 1, 1)


def test_opting_out_makes_gurt_forget(room: Room) -> None:
    make_memory(room)
    room.run(room.service.opt_out(SERVER, ALEX))
    room.say("hi gurt")

    assert "soup" not in room.ai.asked[0][1]
    page = room.run(room.memory.get_page(SERVER, 1))
    assert (page.memories, page.total, page.number, page.count) == ([], 0, 1, 1)


def test_nothing_is_noted_about_a_chat_that_turned_serious(room: Room) -> None:
    room.run(room.memory.note_visit(SERVER, CHANNEL, CHANNEL))
    room.run(room.memory.note_visit(SERVER, 6, 6))
    room.ai.answer = Answer(0, is_real=True)
    room.say()
    room.now += timedelta(minutes=10)

    assert [visit.channel_id for visit in room.run(room.memory.list_due_visits())] == [6]


def test_server_can_be_turned_off_and_on_keeping_its_settings(room: Room) -> None:
    room.set_personality("Be a pirate.")
    room.run(room.service.turn(SERVER, on=False))
    assert not room.can_answer()
    assert room.can_answer(server=2)

    room.run(room.service.turn(SERVER, on=True))
    assert room.can_answer()
    assert room.personality() == "Be a pirate."


def test_channel_can_be_turned_off(room: Room) -> None:
    room.run(room.service.turn_channel(SERVER, CHANNEL, on=False))

    assert not room.can_answer()
    assert room.run(room.service.can_answer(SERVER, 6, SAM))
    assert not room.run(room.service.list_channel_states(SERVER))[CHANNEL].is_on


def test_quiet_ends_by_itself(room: Room) -> None:
    until = room.run(room.service.quiet(SERVER, CHANNEL, SAM, 3))

    assert until == START + timedelta(hours=3)
    assert not room.can_answer()
    room.now = until
    assert room.can_answer()


def test_asking_for_quiet_again_only_extends_it_with_a_time(room: Room) -> None:
    until = room.run(room.service.quiet(SERVER, CHANNEL, SAM))
    assert until == START + timedelta(hours=3)

    room.now += timedelta(hours=1)
    assert room.run(room.service.quiet(SERVER, CHANNEL, SAM)) == until
    assert room.run(room.service.quiet(SERVER, CHANNEL, SAM, 3)) == until + timedelta(hours=1)


def test_quiet_cannot_be_ended_or_shortened_by_others(room: Room) -> None:
    room.run(room.service.quiet(SERVER, CHANNEL, SAM, 3))

    assert room.run(room.service.quiet(SERVER, CHANNEL, ALEX, 1)) == START + timedelta(hours=3)
    with pytest.raises(UserError, match="Only an admin"):
        room.run(room.service.wake(SERVER, CHANNEL, ALEX, is_admin=False))
    room.run(room.service.wake(SERVER, CHANNEL, ALEX, is_admin=True))
    assert room.can_answer()
    with pytest.raises(UserError, match="Nobody asked"):
        room.run(room.service.wake(SERVER, CHANNEL, SAM, is_admin=False))


def test_ai_sees_only_the_latest_of_its_own_messages(room: Room) -> None:
    room.say_after("the void waits", "the geese won")

    chat = room.ai.asked[0][1]
    assert "Gurt: the geese won" in chat
    assert "void" not in chat


def test_reply_that_repeats_itself_is_asked_for_again(room: Room) -> None:
    room.ai.first_answers = [Answer(cost=100_000, text="the void says hi")]

    assert room.say_after("ask the void", "no", "void noted") == Reply("no")
    assert "too often: void." in room.ai.asked[1][1]
    # Both tries cost money, but only one reply is counted.
    status = room.run(room.service.get_status(SERVER))
    assert (status.replies_today, status.cost) == (1, 0.0002)


def test_repeating_once_is_fine(room: Room) -> None:
    room.ai.answer = Answer(cost=0, text="the void says hi")

    assert room.say_after("ask the void", "no") == Reply("the void says hi")
    assert len(room.ai.asked) == 1


def test_first_try_is_used_if_the_second_fails(room: Room) -> None:
    room.ai.first_answers = [Answer(cost=0, text="the void says hi")]
    room.ai.answer = None

    assert room.say_after("ask the void", "void noted") == Reply("the void says hi")


def test_new_personality_is_not_shown_what_the_old_one_said(room: Room) -> None:
    make_memory(room)
    room.now += timedelta(minutes=5)
    room.set_personality("Be a pirate.")
    room.say_after("dont care")

    instructions, chat = room.ai.asked[0]
    assert "Be a pirate." in instructions
    assert "dont care" not in chat
    assert "you: no" not in chat


def test_worn_out_memories_are_left_out(room: Room) -> None:
    make_memory(room)
    room.say_after("soup", "soup again")

    assert "is soup a drink" not in room.ai.asked[0][1]


def test_personality_changes_apply_and_can_be_undone(room: Room) -> None:
    assert room.personality() == DEFAULT_PERSONALITY
    room.set_personality("Be a pirate.")
    room.say()
    assert "Be a pirate." in room.ai.asked[0][0]

    room.run(room.service.reset_personality(SERVER, ALEX))
    assert room.personality() == DEFAULT_PERSONALITY
    room.run(room.service.undo_personality(SERVER))
    assert room.personality() == "Be a pirate."
    room.run(room.service.undo_personality(SERVER))
    assert room.personality() == DEFAULT_PERSONALITY
    with pytest.raises(UserError, match="no change to undo"):
        room.run(room.service.undo_personality(SERVER))


def test_moods_from_the_personality_change_over_time(room: Room) -> None:
    room.set_personality("Be a pirate.\nMoods: happy, seasick")
    seen: list[str] = []
    for _ in range(3):
        for _ in range(2):
            room.say()
            instructions = room.ai.asked[-1][0]
            assert "Moods:" not in instructions
            seen.append("seasick" if "right now: seasick" in instructions else "happy")
        room.now += timedelta(minutes=15)

    # The same for a whole conversation, and never twice in a row after that.
    assert seen[::2] == seen[1::2]
    assert seen[0] == seen[4] != seen[2]


def test_last_five_personality_changes_can_be_undone(room: Room) -> None:
    for number in range(10):
        room.set_personality(f"version {number}")
    for _ in range(5):
        room.run(room.service.undo_personality(SERVER))

    assert room.personality() == "version 4"


def test_empty_personality_is_rejected(room: Room) -> None:
    with pytest.raises(UserError, match="can't be empty"):
        room.set_personality("  ")
