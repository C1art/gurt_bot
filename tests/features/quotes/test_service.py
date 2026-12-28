import asyncio
from collections.abc import Callable, Coroutine
from datetime import UTC, datetime, timedelta
from itertools import count
from typing import Any

import pytest

from gurtbot.core.database import Sessions
from gurtbot.core.errors import UserError
from gurtbot.features.quotes.service import (
    DEFAULT_LIMITS,
    Limits,
    QuoteService,
    SaveResult,
    SourceMessage,
)

SERVER = 1
# Larger than 32 bits, like real Discord IDs.
ALEX = 900_000_000_000_000_001
SAM = 900_000_000_000_000_002
KIM = 900_000_000_000_000_003
START = datetime(2026, 3, 12, 12, tzinfo=UTC)


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now


class Book:
    """Runs the service synchronously, with defaults for the details a test doesn't care about."""

    def __init__(self, service: QuoteService, runner: asyncio.Runner, clock: Clock) -> None:
        self.service = service
        self.clock = clock
        self._runner = runner
        self._unique = count(1)

    # Any: the types a coroutine sends and receives don't matter here.
    def run[T](self, coroutine: Coroutine[Any, Any, T]) -> T:
        return self._runner.run(coroutine)

    def save(
        self,
        text: str | None = None,
        *,
        server: int = SERVER,
        saver: int = SAM,
        person: int = KIM,
        message: int | None = None,
        unlimited: bool = False,
    ) -> SaveResult:
        source = SourceMessage(5, message, START - timedelta(days=9)) if message else None
        return self.run(
            self.service.save(
                server_id=server,
                saver_id=saver,
                person_id=person,
                text=f"quote {next(self._unique)}" if text is None else text,
                source=source,
                unlimited=unlimited,
            )
        )

    def save_many(self, count: int) -> None:
        for number in range(1, count + 1):
            self.save(f"text {number}", unlimited=True)

    def set_limits(self, *, daily: int | None = None, monthly: int | None = None) -> Limits:
        return self.run(self.service.set_limits(SERVER, daily=daily, monthly=monthly))

    def delete(self, number: int) -> None:
        self.run(self.service.delete(SERVER, number))


@pytest.fixture
def book(sessions: Sessions, runner: asyncio.Runner) -> Book:
    clock = Clock()
    return Book(QuoteService(sessions, clock), runner, clock)


def test_saved_message_keeps_its_details(book: Book) -> None:
    book.save("  I have instincts.\n", message=77)

    quote = book.run(book.service.get(SERVER, 1))
    assert quote.text == "I have instincts."
    assert (quote.person_id, quote.saver_id) == (KIM, SAM)
    assert (quote.channel_id, quote.message_id) == (5, 77)
    assert (quote.said_at, quote.saved_at) == (START - timedelta(days=9), START)


def test_typed_quote_is_dated_when_it_was_added(book: Book) -> None:
    quote = book.save().quote

    assert quote.said_at == START
    assert quote.message_id is None


@pytest.mark.parametrize(("text", "expected"), [(" \n", "no text"), ("a" * 1001, "1001")])
def test_unusable_text_is_refused(book: Book, text: str, expected: str) -> None:
    with pytest.raises(UserError, match=expected):
        book.save(text)


@pytest.mark.parametrize("message", [None, 77])
@pytest.mark.parametrize("unlimited", [False, True])
def test_quoting_yourself_is_refused(book: Book, message: int | None, unlimited: bool) -> None:
    with pytest.raises(UserError, match="can't quote yourself"):
        book.save(saver=SAM, person=SAM, message=message, unlimited=unlimited)


def test_longest_text_is_accepted(book: Book) -> None:
    assert len(book.save("a" * 1000).quote.text) == 1000


def test_numbers_count_per_server_and_are_never_reused(book: Book) -> None:
    book.save()
    book.save()
    book.delete(2)

    assert book.save().quote.number == 3
    assert book.save(server=2).quote.number == 1


def test_saving_a_message_twice_returns_the_first_quote_without_using_a_save(book: Book) -> None:
    book.set_limits(daily=1)
    first = book.save(message=77)
    again = book.save(message=77)

    assert not first.already_saved
    assert again.already_saved
    assert again.quote.number == 1


@pytest.mark.parametrize(
    ("first", "again"),
    [
        ("I don't need a map.", "i dont need  a MAP"),
        ("Straße!", "STRASSE"),
        ("caf\u00e9", "cafe\u0301"),
        ("😂", "😂"),
    ],
)
def test_same_wording_is_a_duplicate_whoever_said_it(book: Book, first: str, again: str) -> None:
    book.set_limits(daily=1)
    book.save(first)

    # Neither the limit nor being exempt from it changes this.
    for unlimited in (False, True):
        for person in (KIM, ALEX):
            result = book.save(again, person=person, message=77, unlimited=unlimited)
            assert result.already_saved
            assert (result.quote.number, result.quote.text) == (1, first)
            assert result.quote.person_id == KIM


@pytest.mark.parametrize(
    ("first", "other"), [("I need a map", "I need two maps"), ("😂", "🔥"), ("...", "!?")]
)
def test_different_wording_is_not_a_duplicate(book: Book, first: str, other: str) -> None:
    book.save(first)

    assert not book.save(other).already_saved


def test_same_wording_can_be_saved_in_another_server(book: Book) -> None:
    book.save("hello")

    assert not book.save("hello", server=2).already_saved


def test_simultaneous_saves_respect_the_limit(book: Book) -> None:
    async def save_at_once() -> list[SaveResult | BaseException]:
        saves = (
            book.service.save(server_id=SERVER, saver_id=SAM, person_id=ALEX, text=str(number))
            for number in range(8)
        )
        return await asyncio.gather(*saves, return_exceptions=True)

    results = book.run(save_at_once())

    saved = [result.quote.number for result in results if isinstance(result, SaveResult)]
    assert sorted(saved) == [1, 2, 3, 4, 5]
    assert sum(isinstance(result, UserError) for result in results) == 3


def test_daily_limit_frees_up_24_hours_after_the_oldest_save(book: Book) -> None:
    book.set_limits(daily=2)
    book.save()
    book.clock.now += timedelta(hours=10)
    book.save()

    available = int((START + timedelta(days=1)).timestamp())
    with pytest.raises(UserError, match=rf"daily limit.*\(2\).*<t:{available}:R>"):
        book.save()

    book.clock.now = START + timedelta(days=1)
    book.save()
    with pytest.raises(UserError, match="daily"):
        book.save()


def test_monthly_limit_frees_up_after_30_days(book: Book) -> None:
    book.set_limits(daily=1, monthly=2)
    book.save()
    book.clock.now += timedelta(days=2)
    book.save()
    book.clock.now += timedelta(days=2)

    with pytest.raises(UserError, match="monthly limit"):
        book.save()

    book.clock.now = START + timedelta(days=30)
    book.save()


def test_reaching_both_limits_reports_the_later_time(book: Book) -> None:
    book.set_limits(daily=1, monthly=1)
    book.save()

    with pytest.raises(UserError, match="monthly limit"):
        book.save()


def test_limits_apply_to_each_person_and_server_separately(book: Book) -> None:
    book.set_limits(daily=1)
    book.save()

    book.save(saver=ALEX)
    book.save(server=2)
    with pytest.raises(UserError):
        book.save()


def test_unlimited_saves_ignore_the_limits(book: Book) -> None:
    book.set_limits(daily=1)
    book.save()

    book.save(unlimited=True)


def test_zero_turns_a_limit_off(book: Book) -> None:
    book.set_limits(daily=0, monthly=7)
    for _ in range(7):
        book.save()

    with pytest.raises(UserError, match="monthly"):
        book.save()
    book.set_limits(monthly=0)
    book.save()


def test_deleting_a_quote_gives_the_save_back(book: Book) -> None:
    book.set_limits(daily=1)
    book.save()
    book.delete(1)

    book.save()


def test_usage_can_be_reset_for_one_person(book: Book) -> None:
    book.set_limits(daily=1)
    book.save(saver=SAM)
    book.save(saver=ALEX)

    # Twice, because the second reset replaces the first.
    for _ in range(2):
        book.run(book.service.reset_usage(SERVER, SAM))

    book.save(saver=SAM)
    with pytest.raises(UserError):
        book.save(saver=ALEX)


def test_usage_can_be_reset_for_everyone_without_deleting_quotes(book: Book) -> None:
    book.set_limits(daily=1)
    book.save(saver=SAM)
    book.save(saver=ALEX)

    book.run(book.service.reset_usage(SERVER))

    book.save(saver=SAM)
    book.save(saver=ALEX)
    assert book.run(book.service.get_page(SERVER, 1)).total == 4


def test_limits_change_one_at_a_time_and_reset_to_the_defaults(book: Book) -> None:
    assert book.run(book.service.get_limits(SERVER)) == DEFAULT_LIMITS == Limits(5, 30)

    book.set_limits(daily=3)
    assert book.set_limits(monthly=9) == Limits(3, 9)
    assert book.run(book.service.get_limits(SERVER)) == Limits(3, 9)
    assert book.run(book.service.get_limits(2)) == DEFAULT_LIMITS

    book.run(book.service.reset_limits(SERVER))
    assert book.run(book.service.get_limits(SERVER)) == DEFAULT_LIMITS


def test_monthly_limit_below_the_daily_one_is_refused(book: Book) -> None:
    with pytest.raises(UserError, match=r"\(30\).*\(31\)"):
        book.set_limits(daily=31)

    assert book.run(book.service.get_limits(SERVER)) == DEFAULT_LIMITS


def test_pages_are_newest_first_and_stop_at_the_last_one(book: Book) -> None:
    book.save_many(12)

    first = book.run(book.service.get_page(SERVER, 1))
    last = book.run(book.service.get_page(SERVER, 99))

    assert [quote.number for quote in first.quotes] == list(range(12, 2, -1))
    assert [quote.number for quote in last.quotes] == [2, 1]
    assert (last.total, last.number, last.count) == (12, 2, 2)


def test_search_ignores_case_and_treats_wildcards_literally(book: Book) -> None:
    book.save("I am 100% SURE")
    book.save("I am 100 years old")

    def search(text: str) -> list[int]:
        page = book.run(book.service.get_page(SERVER, 1, text=text))
        return [quote.number for quote in page.quotes]

    assert search("sur") == [1]
    assert search("100%") == [1]
    assert search("100") == [2, 1]


def test_quotes_can_be_filtered_by_person(book: Book) -> None:
    book.save(person=ALEX)
    book.save(person=KIM)

    page = book.run(book.service.get_page(SERVER, 1, person_id=KIM))
    assert [quote.number for quote in page.quotes] == [2]
    assert book.run(book.service.get_random(SERVER, KIM)).number == 2


def test_search_and_person_can_be_combined(book: Book) -> None:
    book.save("soup is a drink", person=ALEX)
    book.save("soup is a meal", person=KIM)
    book.save("tea is a drink", person=KIM)

    page = book.run(book.service.get_page(SERVER, 1, person_id=KIM, text="soup"))
    assert [quote.number for quote in page.quotes] == [2]
    with pytest.raises(UserError, match="No quotes from that person contain"):
        book.run(book.service.get_page(SERVER, 1, person_id=ALEX, text="tea"))


def test_most_quoted_people_come_first(book: Book) -> None:
    for person in (ALEX, KIM, KIM):
        book.save(person=person)

    assert book.run(book.service.get_most_quoted(SERVER)) == [(KIM, 2), (ALEX, 1)]


def test_other_servers_never_see_the_quote(book: Book) -> None:
    book.save("hello")
    service = book.service
    lookups: list[Callable[[], Coroutine[Any, Any, object]]] = [
        lambda: service.get(2, 1),
        lambda: service.get_random(2),
        lambda: service.get_page(2, 1),
        lambda: service.get_page(2, 1, text="hello"),
        lambda: service.get_most_quoted(2),
        lambda: service.delete(2, 1),
    ]

    for look_up in lookups:
        with pytest.raises(UserError):
            book.run(look_up())
    assert book.run(service.get(SERVER, 1)).text == "hello"


def test_sayings_are_random_quotes_from_one_server(book: Book) -> None:
    book.save_many(30)
    book.save("elsewhere", server=2)

    sayings = book.run(book.service.get_sayings(SERVER))

    assert len(set(sayings)) == 10
    assert {person for person, _ in sayings} == {KIM}
    assert "elsewhere" not in {text for _, text in sayings}
