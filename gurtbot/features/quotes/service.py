import math
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from gurtbot.core.database import Sessions
from gurtbot.core.errors import UserError
from gurtbot.features.quotes.models import Quote, QuoteServer
from gurtbot.features.quotes.repo import QuoteRepo

MAX_TEXT_LENGTH = 1000
PAGE_SIZE = 10
TOP_SIZE = 10
SAYINGS_SIZE = 10
DAY = timedelta(days=1)
MONTH = timedelta(days=30)


@dataclass(frozen=True)
class Limits:
    """Saves allowed per person; 0 means no limit."""

    daily: int
    monthly: int


DEFAULT_LIMITS = Limits(daily=5, monthly=30)


@dataclass(frozen=True)
class SourceMessage:
    channel_id: int
    message_id: int
    sent_at: datetime


@dataclass(frozen=True)
class SaveResult:
    quote: Quote
    already_saved: bool


@dataclass(frozen=True)
class QuotePage:
    quotes: Sequence[Quote]
    total: int
    number: int
    count: int


class QuoteService:
    def __init__(
        self, sessions: Sessions, now: Callable[[], datetime] = lambda: datetime.now(UTC)
    ) -> None:
        self._sessions = sessions
        self._now = now

    async def save(
        self,
        *,
        server_id: int,
        saver_id: int,
        person_id: int,
        text: str,
        source: SourceMessage | None = None,
        unlimited: bool = False,
    ) -> SaveResult:
        if person_id == saver_id:
            raise UserError("You can't quote yourself. Leave that to others.")
        text = text.strip()
        if not text:
            raise UserError("There's no text to quote.")
        if len(text) > MAX_TEXT_LENGTH:
            raise UserError(
                f"That's too long to quote: {len(text)} characters, and the most is "
                f"{MAX_TEXT_LENGTH}."
            )

        async with self._sessions.begin() as session:
            repo = QuoteRepo(session)
            server = await repo.lock_server(server_id)
            if source:
                existing = await repo.find_by_message(server_id, source.message_id)
                if existing:
                    return SaveResult(existing, already_saved=True)
            wording = _wording(text)
            for quote in await repo.list_all(server_id):
                if _wording(quote.text) == wording:
                    return SaveResult(quote, already_saved=True)

            # Read after taking the lock, so saves are timed in the order they happen.
            now = self._now()
            if not unlimited:
                await _check_limits(repo, server, saver_id, now)

            server.last_number += 1
            quote = Quote(
                server_id=server_id,
                number=server.last_number,
                text=text,
                person_id=person_id,
                saver_id=saver_id,
                said_at=source.sent_at if source else now,
                saved_at=now,
                channel_id=source.channel_id if source else None,
                message_id=source.message_id if source else None,
            )
            repo.add(quote)
            return SaveResult(quote, already_saved=False)

    async def get(self, server_id: int, number: int) -> Quote:
        async with self._sessions() as session:
            quote = await QuoteRepo(session).find(server_id, number)
        if quote is None:
            raise _no_such_quote(number)
        return quote

    async def get_random(self, server_id: int, person_id: int | None = None) -> Quote:
        async with self._sessions() as session:
            quote = await QuoteRepo(session).find_random(server_id, person_id)
        if quote is None:
            raise _nothing_found(person_id, None)
        return quote

    async def get_sayings(self, server_id: int) -> Sequence[tuple[int, str]]:
        """Return a few random quotes as pairs of a person and a text."""
        async with self._sessions() as session:
            quotes = await QuoteRepo(session).list_random(server_id, SAYINGS_SIZE)
        return [(quote.person_id, quote.text) for quote in quotes]

    async def get_page(
        self, server_id: int, number: int, *, person_id: int | None = None, text: str | None = None
    ) -> QuotePage:
        """Return a page of quotes, newest first, or the last page if there are fewer."""
        async with self._sessions() as session:
            repo = QuoteRepo(session)
            total = await repo.count(server_id, person_id, text)
            if total == 0:
                raise _nothing_found(person_id, text)
            count = math.ceil(total / PAGE_SIZE)
            number = min(number, count)
            quotes = await repo.list_newest(
                server_id, person_id, text, offset=(number - 1) * PAGE_SIZE, limit=PAGE_SIZE
            )
        return QuotePage(quotes, total, number, count)

    async def get_most_quoted(self, server_id: int) -> list[tuple[int, int]]:
        """Return the most-quoted people as (person ID, number of quotes)."""
        async with self._sessions() as session:
            top = await QuoteRepo(session).count_by_person(server_id, TOP_SIZE)
        if not top:
            raise _nothing_found(None, None)
        return top

    async def delete(self, server_id: int, number: int) -> None:
        async with self._sessions.begin() as session:
            if not await QuoteRepo(session).delete(server_id, number):
                raise _no_such_quote(number)

    async def get_limits(self, server_id: int) -> Limits:
        async with self._sessions() as session:
            server = await QuoteRepo(session).find_server(server_id)
        return _limits_of(server) if server else DEFAULT_LIMITS

    async def set_limits(
        self, server_id: int, *, daily: int | None = None, monthly: int | None = None
    ) -> Limits:
        """Change the given limits and leave the others as they are."""
        async with self._sessions.begin() as session:
            server = await QuoteRepo(session).lock_server(server_id)
            if daily is not None:
                server.daily_limit = daily
            if monthly is not None:
                server.monthly_limit = monthly
            limits = _limits_of(server)
            if 0 < limits.monthly < limits.daily:
                raise UserError(
                    f"The monthly limit ({limits.monthly}) can't be lower than the daily limit "
                    f"({limits.daily}). Nothing was changed."
                )
        return limits

    async def reset_limits(self, server_id: int) -> Limits:
        async with self._sessions.begin() as session:
            server = await QuoteRepo(session).lock_server(server_id)
            server.daily_limit = None
            server.monthly_limit = None
        return DEFAULT_LIMITS

    async def reset_usage(self, server_id: int, saver_id: int | None = None) -> None:
        """Give one person, or everyone, their full allowance again."""
        async with self._sessions.begin() as session:
            repo = QuoteRepo(session)
            server = await repo.lock_server(server_id)
            if saver_id is None:
                server.usage_reset_at = self._now()
            else:
                await repo.set_usage_reset(server_id, saver_id, self._now())


def _wording(text: str) -> str:
    """Reduce text to its letters and digits, so quotes that only look different match."""
    folded = unicodedata.normalize("NFKC", text).casefold()
    # Text without any, such as emoji, only matches itself.
    return "".join(character for character in folded if character.isalnum()) or text


async def _check_limits(repo: QuoteRepo, server: QuoteServer, saver_id: int, now: datetime) -> None:
    limits = _limits_of(server)
    personal_reset = await repo.find_usage_reset(server.server_id, saver_id)
    resets = [reset for reset in (server.usage_reset_at, personal_reset) if reset]

    reached: list[tuple[datetime, str]] = []
    for name, limit, window in (("daily", limits.daily, DAY), ("monthly", limits.monthly, MONTH)):
        if limit == 0:
            continue
        # Saving is possible again once the save that filled the limit leaves the window.
        filled_at = await repo.find_nth_newest_save(
            server.server_id, saver_id, limit, after=max([now - window, *resets])
        )
        if filled_at:
            reached.append((filled_at + window, f"{name} limit for saving quotes ({limit})"))

    if reached:
        available_at, limit_name = max(reached)
        timestamp = math.ceil(available_at.timestamp())
        raise UserError(
            f"You've reached this server's {limit_name}. "
            f"You can save again <t:{timestamp}:R> (<t:{timestamp}:f>)."
        )


def _limits_of(server: QuoteServer) -> Limits:
    return Limits(
        daily=DEFAULT_LIMITS.daily if server.daily_limit is None else server.daily_limit,
        monthly=DEFAULT_LIMITS.monthly if server.monthly_limit is None else server.monthly_limit,
    )


def _no_such_quote(number: int) -> UserError:
    return UserError(f"There's no quote #{number}. It may have been deleted.")


def _nothing_found(person_id: int | None, text: str | None) -> UserError:
    if text is not None:
        whose = "" if person_id is None else " from that person"
        return UserError(f"No quotes{whose} contain that text.")
    if person_id is not None:
        return UserError("That person hasn't been quoted yet.")
    return UserError(
        "There are no quotes yet. Right-click a message and choose Apps > Save quote, "
        "or use `/quote add`."
    )
