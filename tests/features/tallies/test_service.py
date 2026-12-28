import asyncio
from collections.abc import Awaitable, Callable, Coroutine
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from gurtbot.core.database import Sessions
from gurtbot.core.errors import UserError
from gurtbot.features.tallies.service import (
    Bumped,
    NeedsConfirmation,
    TallyDetails,
    TallyService,
)

SERVER = 1
# Larger than 32 bits, like real Discord IDs.
ALEX = 900_000_000_000_000_001
SAM = 900_000_000_000_000_002
START = datetime(2026, 3, 12, 12, tzinfo=UTC)


class Board:
    """Runs the service synchronously, with a clock that tests can move."""

    def __init__(self, sessions: Sessions, runner: asyncio.Runner) -> None:
        self.now = START
        self.service = TallyService(sessions, lambda: self.now)
        self._runner = runner

    # Any: the types a coroutine sends and receives don't matter here.
    def run[T](self, coroutine: Coroutine[Any, Any, T]) -> T:
        return self._runner.run(coroutine)

    def wait(self, **duration: float) -> None:
        self.now += timedelta(**duration)

    def create(
        self,
        name: str = "eating on call",
        *,
        server: int = SERVER,
        start: int = 0,
        unlimited: bool = True,
    ) -> TallyDetails:
        return self.run(
            self.service.create(
                server_id=server, creator_id=SAM, name=name, start=start, unlimited=unlimited
            )
        )

    def try_bump(
        self, person: int = SAM, number: int = 1, *, confirmed: bool = False
    ) -> Bumped | NeedsConfirmation:
        return self.run(
            self.service.bump(
                server_id=SERVER, number=number, person_id=person, confirmed=confirmed
            )
        )

    def bump(self, person: int = SAM, number: int = 1, *, confirmed: bool = False) -> Bumped:
        result = self.try_bump(person, number, confirmed=confirmed)
        assert isinstance(result, Bumped)
        return result

    def count(self, number: int = 1) -> int:
        return self.run(self.service.get(SERVER, number)).tally.count

    def names(self, search: str | None = None) -> list[str]:
        page = self.run(self.service.get_page(SERVER, 1, search))
        return [tally.name for tally in page.tallies]


@pytest.fixture
def board(sessions: Sessions, runner: asyncio.Runner) -> Board:
    return Board(sessions, runner)


def test_new_tally_starts_where_asked(board: Board) -> None:
    board.create("  Alex   eating ", start=14)

    details = board.run(board.service.get(SERVER, 1))
    assert (details.tally.name, details.tally.count) == ("Alex eating", 14)
    assert details.last_bump is None


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        (" ", "needs a name"),
        ("a" * 81, "too long"),
        ("8", "just a number"),
        ("#8", "just a number"),
        ("<@123> eating", "mentions"),
        ("<:yum:123> eating", "custom emoji"),
    ],
)
def test_unusable_names_are_refused(board: Board, name: str, expected: str) -> None:
    with pytest.raises(UserError, match=expected):
        board.create(name)


def test_names_are_unique_per_server_ignoring_case(board: Board) -> None:
    board.create("Eating")

    with pytest.raises(UserError, match="Tally #1 already has that name"):
        board.create("eating")
    board.create("eating", server=2)


def test_numbers_are_never_reused(board: Board) -> None:
    board.create("one")
    board.create("two")
    board.run(board.service.delete(SERVER, 2))

    assert board.create("three").tally.number == 3


def test_new_tallies_are_limited_per_day_unless_unlimited(board: Board) -> None:
    for number in range(5):
        board.create(f"tally {number}", unlimited=False)
        board.wait(hours=1)

    with pytest.raises(UserError, match="5 tallies a day"):
        board.create("another", unlimited=False)
    board.create("by an admin", unlimited=True)

    board.now = START + timedelta(days=1)
    with pytest.raises(UserError):
        # The admin's tally counts too, so the first slot to free up is already taken.
        board.create("another", unlimited=False)
    board.wait(hours=1)
    board.create("another", unlimited=False)


def test_bumping_counts_and_remembers_who_was_last(board: Board) -> None:
    board.create(start=2)
    board.bump(SAM)
    board.wait(minutes=2)
    board.bump(ALEX)

    details = board.run(board.service.get(SERVER, 1))
    assert details.tally.count == 4
    assert details.last_bump is not None
    assert (details.last_bump.person_id, details.last_bump.bumped_at) == (ALEX, board.now)


def test_cooldown_is_per_person_and_per_tally(board: Board) -> None:
    board.create("one")
    board.create("two")
    board.bump(SAM, 1)

    available = int((START + timedelta(minutes=5)).timestamp())
    board.wait(minutes=4, seconds=59)
    with pytest.raises(UserError, match=f"<t:{available}:R>"):
        board.bump(SAM, 1)
    board.bump(SAM, 2)
    board.bump(ALEX, 1)

    board.now = START + timedelta(minutes=5)
    board.bump(SAM, 1, confirmed=True)
    assert (board.count(1), board.count(2)) == (3, 1)


def test_confirming_does_not_bypass_the_cooldown(board: Board) -> None:
    board.create()
    board.bump()

    with pytest.raises(UserError, match="already added"):
        board.bump(confirmed=True)


def test_unlimited_bumps_skip_the_cooldown_but_not_the_confirmation(board: Board) -> None:
    board.create()
    for _ in range(2):
        board.run(board.service.bump(server_id=SERVER, number=1, person_id=SAM, unlimited=True))
    assert board.count() == 2

    result = board.run(
        board.service.bump(server_id=SERVER, number=1, person_id=ALEX, unlimited=True)
    )
    assert isinstance(result, NeedsConfirmation)


def test_cooldown_can_be_changed_and_turned_off(board: Board) -> None:
    board.create()
    assert board.run(board.service.get_cooldown_minutes(SERVER)) == 5

    board.run(board.service.set_cooldown_minutes(SERVER, 10))
    board.bump()
    board.wait(minutes=9)
    with pytest.raises(UserError):
        board.bump()

    board.run(board.service.set_cooldown_minutes(SERVER, 0))
    board.bump()
    board.bump()
    assert board.run(board.service.get_cooldown_minutes(SERVER)) == 0
    assert board.run(board.service.get_cooldown_minutes(2)) == 5


def test_someone_else_bumping_within_a_minute_must_confirm(board: Board) -> None:
    board.create()
    board.bump(SAM)
    board.wait(seconds=59)

    result = board.try_bump(ALEX)
    assert isinstance(result, NeedsConfirmation)
    assert result.last_bump.person_id == SAM
    assert board.count() == 1

    board.bump(ALEX, confirmed=True)
    assert board.count() == 2


def test_no_confirmation_is_needed_after_a_minute(board: Board) -> None:
    board.create()
    board.bump(SAM)
    board.wait(minutes=1)

    board.bump(ALEX)


def test_simultaneous_bumps_by_one_person_count_once(board: Board) -> None:
    board.create()

    async def bump_at_once() -> list[object]:
        bumps = (board.service.bump(server_id=SERVER, number=1, person_id=SAM) for _ in range(5))
        return await asyncio.gather(*bumps, return_exceptions=True)

    results = board.run(bump_at_once())

    assert sum(isinstance(result, Bumped) for result in results) == 1
    assert sum(isinstance(result, UserError) for result in results) == 4
    assert board.count() == 1


def test_undo_restores_the_count_last_bump_and_cooldown(board: Board) -> None:
    board.create()
    board.bump(ALEX)
    board.wait(minutes=2)
    bumped = board.bump(SAM)

    details = board.run(board.service.undo(SERVER, 1, bumped.bump_id))

    assert details.tally.count == 1
    assert details.last_bump is not None
    assert details.last_bump.person_id == ALEX
    with pytest.raises(UserError, match="already undone"):
        board.run(board.service.undo(SERVER, 1, bumped.bump_id))
    board.bump(SAM)


def test_undo_never_goes_below_zero(board: Board) -> None:
    board.create()
    bumped = board.bump()
    board.run(board.service.edit(SERVER, 1, count=0))

    assert board.run(board.service.undo(SERVER, 1, bumped.bump_id)).tally.count == 0


def test_bumps_continue_from_a_corrected_count(board: Board) -> None:
    board.create()
    board.run(board.service.edit(SERVER, 1, count=20))

    assert board.bump().details.tally.count == 21


def test_renaming_keeps_names_unique_but_allows_changing_case(board: Board) -> None:
    board.create("eating")
    board.create("sleeping")

    with pytest.raises(UserError, match="#2 already has"):
        board.run(board.service.edit(SERVER, 1, name="Sleeping", count=5))
    assert board.count() == 0
    edited = board.run(board.service.edit(SERVER, 1, name="EATING", count=5)).tally
    assert (edited.name, edited.count) == ("EATING", 5)


def test_editing_needs_a_name_or_a_count(board: Board) -> None:
    board.create()

    with pytest.raises(UserError, match="a new name, a new count, or both"):
        board.run(board.service.edit(SERVER, 1))


def test_deleting_a_tally_with_bumps_removes_it(board: Board) -> None:
    board.create()
    board.bump()
    board.run(board.service.delete(SERVER, 1))

    with pytest.raises(UserError, match="no tally #1"):
        board.bump()


@pytest.mark.parametrize(
    ("text", "number"),
    [("2", 2), ("#2", 2), ("eating", 1), ("EATING  on call", 2), ("call", 2), ("sleep", 3)],
)
def test_tallies_are_found_by_number_name_or_part_of_a_name(
    board: Board, text: str, number: int
) -> None:
    for name in ("eating", "eating on call", "sleeping"):
        board.create(name)

    assert board.run(board.service.resolve(SERVER, text)) == number


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("9", "no tally #9"),
        ("9" * 20, "no tally"),
        # The most Discord allows in an option.
        ("9" * 6000, "no tally like"),
        ("nope", "no tally like"),
        ("ing", "Several"),
    ],
)
def test_unclear_tallies_are_refused(board: Board, text: str, expected: str) -> None:
    board.create("eating")
    board.create("sleeping")

    with pytest.raises(UserError, match=expected):
        board.run(board.service.resolve(SERVER, text))


def test_list_is_highest_first_and_can_be_searched(board: Board) -> None:
    board.create("eating", start=1)
    board.create("sleeping", start=5)
    board.create("100% late", start=3)

    assert board.names() == ["sleeping", "100% late", "eating"]
    assert board.names("ING") == ["sleeping", "eating"]
    assert board.names("0%") == ["100% late"]
    assert board.names("#1") == ["eating"]
    with pytest.raises(UserError, match="match"):
        board.names("nope")


def test_pages_stop_at_the_last_one(board: Board) -> None:
    for number in range(12):
        board.create(f"tally {number}")

    page = board.run(board.service.get_page(SERVER, 99))
    assert (len(page.tallies), page.total, page.number, page.count) == (2, 12, 2, 2)


def test_most_recently_used_posts_are_remembered(board: Board) -> None:
    board.create()
    board.create("another")

    def track(message: int, number: int = 1) -> None:
        board.wait(seconds=1)
        board.run(
            board.service.track_post(
                server_id=SERVER, number=number, channel_id=7, message_id=message
            )
        )

    def tracked(number: int = 1) -> list[int]:
        posts = board.run(board.service.get_posts(SERVER, number))
        return [post.message_id for post in posts]

    for message in (101, 102, 103, 104, 105):
        track(message)
    track(201, number=2)
    track(101)
    track(106)
    assert tracked() == [106, 101, 105, 104, 103]
    assert tracked(2) == [201]

    board.run(board.service.forget_post(101))
    assert tracked() == [106, 105, 104, 103]

    board.run(board.service.delete(SERVER, 1))
    assert tracked() == []
    # Someone can delete a tally while it's being posted.
    track(107)
    assert tracked() == []


def test_other_servers_never_see_the_tally(board: Board) -> None:
    board.create()
    service = board.service
    lookups: list[Callable[[], Awaitable[object]]] = [
        lambda: service.get(2, 1),
        lambda: service.resolve(2, "eating"),
        lambda: service.get_page(2, 1),
        lambda: service.bump(server_id=2, number=1, person_id=SAM),
        lambda: service.edit(2, 1, count=9),
        lambda: service.edit(2, 1, name="x"),
        lambda: service.delete(2, 1),
    ]

    async def try_all() -> None:
        assert not await service.suggest(2, "", 25)
        assert not await service.get_posts(2, 1)
        for look_up in lookups:
            with pytest.raises(UserError):
                await look_up()

    board.run(try_all())
    assert board.count() == 0
