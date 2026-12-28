import asyncio
from collections.abc import Coroutine
from datetime import UTC, datetime, timedelta
from random import Random
from typing import Any

import pytest

from gurtbot.core.database import Sessions
from gurtbot.features.chat.joining import JoinService
from gurtbot.features.chat.repo import ChatRepo
from gurtbot.features.chat.scoring import Cue

SERVER = 1
CHANNEL = 5
SAM = 2
ALEX = 3
# Noon in Mountain Time.
START = datetime(2026, 1, 10, 19, tzinfo=UTC)


class FixedRandom(Random):
    """Draws windows normally but always rolls the same number."""

    roll = 0.0

    def random(self) -> float:
        return self.roll

    # Without this, drawing whole numbers would use the fixed roll too and never end.
    def getrandbits(self, k: int, /) -> int:
        return super().getrandbits(k)


class Room:
    def __init__(self, sessions: Sessions, runner: asyncio.Runner) -> None:
        self.now = START
        self.rng = FixedRandom(1)
        self.sessions = sessions
        self._runner = runner
        self.joining = self.make_joining()

    def make_joining(self) -> JoinService:
        return JoinService(self.sessions, lambda: self.now, self.rng)

    # Any: the types a coroutine sends and receives don't matter here.
    def run[T](self, coroutine: Coroutine[Any, Any, T]) -> T:
        return self._runner.run(coroutine)

    def go_online(self) -> datetime:
        """Move to the start of a window and return when it ends."""
        window = self.run(self.joining.get_windows(SERVER))[1]
        self.now = window.starts_at
        return window.ends_at

    def joins(
        self,
        text: str = "gurt you up?",
        *,
        channel: int = CHANNEL,
        person: int = SAM,
        cue: Cue = Cue.NAME,
        to_other: bool = False,
    ) -> bool:
        self.joining.hear(channel, person)
        return self.run(
            self.joining.should_join(
                server_id=SERVER,
                channel_id=channel,
                person_id=person,
                text=text,
                is_to_someone_else=to_other,
                cue=cue,
            )
        )

    def follows_up(self, text: str = "what", *, person: int = SAM, to_other: bool = False) -> bool:
        return self.joins(text, person=person, cue=Cue.FOLLOW_UP, to_other=to_other)

    def reply(self, cue: Cue) -> None:
        self.run(self.joining.note_reply(SERVER, CHANNEL, SAM, cue))


@pytest.fixture
def room(sessions: Sessions, runner: asyncio.Runner) -> Room:
    return Room(sessions, runner)


def test_windows_are_kept_for_the_day_and_then_redrawn(room: Room) -> None:
    first = room.run(room.joining.get_windows(SERVER))
    room.joining = room.make_joining()

    assert room.run(room.joining.get_windows(SERVER)) == first
    assert room.run(room.joining.get_windows(2)) != first
    room.now += timedelta(days=1)
    tomorrow = room.run(room.joining.get_windows(SERVER))
    assert tomorrow[0].starts_at > first[-1].ends_at


def test_gurt_only_joins_while_online(room: Room) -> None:
    ends_at = room.go_online()

    assert room.joins()
    room.now = ends_at
    assert not room.joins()


def test_dice_decide(room: Room) -> None:
    room.go_online()
    room.rng.roll = 0.79
    assert room.joins()
    room.rng.roll = 0.80
    assert not room.joins()


def test_self_harm_talk_is_never_joined(room: Room) -> None:
    room.go_online()

    assert not room.joins("gurt this queue makes me wanna kms?")


def test_ten_minutes_pass_between_joining_in_a_channel(room: Room) -> None:
    room.go_online()
    room.reply(Cue.PING)
    room.now += timedelta(minutes=3)
    assert room.joins()
    room.reply(Cue.NAME)
    room.now += timedelta(minutes=3)
    assert not room.joins()
    assert room.joins(channel=6)

    room.now += timedelta(minutes=7)
    assert room.joins()


def test_gurt_keeps_talking_without_its_name(room: Room) -> None:
    room.go_online()
    assert not room.follows_up()
    room.reply(Cue.NAME)
    room.now += timedelta(minutes=2)
    assert room.follows_up()
    # The break is only between conversations.
    assert room.joins("where did you go gurt?")
    assert not room.follows_up(to_other=True)
    assert not room.follows_up("kms")

    room.now += timedelta(seconds=1)
    assert not room.follows_up()


def test_follow_ups_get_less_likely(room: Room) -> None:
    room.go_online()
    room.rng.roll = 0.5
    room.reply(Cue.PING)
    assert room.follows_up()
    for _ in range(4):
        room.reply(Cue.FOLLOW_UP)
    assert not room.follows_up()
    # Being addressed again starts over.
    room.reply(Cue.NAME)
    assert room.follows_up()

    room.rng.roll = 0.6
    assert not room.follows_up(person=ALEX)
    assert not room.follows_up()


def test_ping_while_offline_keeps_gurt_for_a_few_answers(room: Room) -> None:
    room.now = room.go_online()
    room.reply(Cue.PING)
    # Using the name counts too, so it can't keep Gurt forever.
    for cue in (Cue.FOLLOW_UP, Cue.NAME, Cue.FOLLOW_UP):
        assert room.follows_up()
        assert room.joins()
        room.reply(cue)
    assert not room.follows_up()
    assert not room.joins()

    room.reply(Cue.PING)
    assert room.follows_up()


def test_conversation_without_a_ping_ends_when_gurt_goes_offline(room: Room) -> None:
    # After closing time, being part of a chat doesn't keep Gurt either.
    room.now = datetime(2026, 1, 11, 10, tzinfo=UTC)
    room.reply(Cue.NAME)

    assert not room.follows_up()


def test_old_ping_does_not_keep_gurt_in_a_new_conversation(room: Room) -> None:
    room.now = room.go_online()
    room.reply(Cue.PING)
    room.now += timedelta(hours=1)
    room.reply(Cue.NAME)
    room.now = datetime(2026, 1, 11, 10, tzinfo=UTC)
    room.reply(Cue.NAME)

    assert not room.follows_up()


def test_gurt_stays_until_ten_minutes_after_its_last_message(room: Room) -> None:
    ends_at = room.go_online()
    room.now = ends_at - timedelta(minutes=1)
    room.reply(Cue.PING)
    for _ in range(3):
        room.now += timedelta(minutes=9)
        assert room.joins()
        assert not room.joins(channel=6)
        room.reply(Cue.PING)

    # What other people say doesn't make Gurt stay.
    room.now += timedelta(minutes=9)
    assert room.joins()
    assert room.run(room.joining.get_leave_time(SERVER, CHANNEL)) == room.now + timedelta(minutes=1)
    room.now += timedelta(minutes=1)
    assert not room.joins()
    assert room.run(room.joining.get_leave_time(SERVER, CHANNEL)) is None


def test_ping_while_offline_does_not_bring_gurt_online(room: Room) -> None:
    room.now = room.go_online()
    room.reply(Cue.PING)

    assert not room.run(room.joining.is_online(SERVER, CHANNEL))
    assert not room.joins(channel=6)
    room.now += timedelta(minutes=2, seconds=1)
    assert not room.joins()


def test_admin_can_force_gurt_online_for_five_minutes(room: Room) -> None:
    # 5:00 in Mountain Time, when Gurt is never online.
    room.now = datetime(2026, 1, 10, 12, tzinfo=UTC)
    assert not room.joins()

    assert room.joining.force_online(SERVER) == room.now + timedelta(minutes=5)
    assert room.joins()
    room.reply(Cue.NAME)
    assert room.joins()
    assert not room.run(room.joining.is_online(2, CHANNEL))

    # Being part of a chat doesn't make a test last longer.
    room.now += timedelta(minutes=5)
    assert not room.joins()


def test_gurt_leaves_at_night_even_from_a_busy_chat(room: Room) -> None:
    ends_at = room.run(room.joining.get_windows(SERVER))[-1].ends_at
    room.now = ends_at - timedelta(minutes=1)
    room.reply(Cue.PING)
    closes_at = datetime(2026, 1, 11, 10, tzinfo=UTC)
    while room.now < closes_at - timedelta(minutes=5):
        room.now += timedelta(minutes=5)
        room.reply(Cue.PING)
    assert room.joins()
    assert room.run(room.joining.get_leave_time(SERVER, CHANNEL)) == closes_at

    room.now = closes_at
    assert not room.run(room.joining.is_online(SERVER, CHANNEL))
    # The last ping still counts for a moment.
    room.now += timedelta(minutes=3)
    assert not room.joins()


def test_chance_falls_as_replies_run_out(room: Room) -> None:
    room.go_online()

    async def use_up(count: int) -> None:
        async with room.sessions.begin() as session:
            for _ in range(count):
                await ChatRepo(session).add_call(SERVER, 1, room.now, is_invited=True)

    room.rng.roll = 0.5
    assert room.joins()
    room.run(use_up(13))
    assert not room.joins()
    room.rng.roll = 0.0
    room.run(use_up(12))
    assert not room.joins()


def test_there_is_no_leave_time_during_a_window(room: Room) -> None:
    room.go_online()
    room.reply(Cue.PING)

    assert room.run(room.joining.get_leave_time(SERVER, CHANNEL)) is None


def test_gurt_is_online_anywhere_during_a_window_or_test(room: Room) -> None:
    def is_online(*servers: int) -> bool:
        return room.run(room.joining.is_online_anywhere(servers))

    ends_at = room.go_online()
    assert is_online(SERVER)
    room.now = ends_at
    assert not is_online(SERVER)

    # 5:00 in Mountain Time, when Gurt is never online.
    room.now = datetime(2026, 1, 11, 12, tzinfo=UTC)
    room.joining.force_online(SERVER)
    assert is_online(2, SERVER)
    assert not is_online(2)
    room.now += timedelta(minutes=5)
    assert not is_online(2, SERVER)


def test_gurt_stays_online_until_its_last_chat_goes_quiet(room: Room) -> None:
    room.now = room.go_online() - timedelta(minutes=1)
    room.reply(Cue.PING)

    room.now += timedelta(minutes=9)
    assert room.run(room.joining.is_online_anywhere([SERVER]))
    room.now += timedelta(minutes=1)
    assert not room.run(room.joining.is_online_anywhere([SERVER]))
