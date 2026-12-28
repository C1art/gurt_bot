import math
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from gurtbot.core.database import Sessions
from gurtbot.core.errors import UserError
from gurtbot.features.tallies.models import Tally, TallyBump, TallyPost
from gurtbot.features.tallies.repo import TallyRepo

MAX_NAME_LENGTH = 80
MAX_NUMBER = 2_147_483_647
PAGE_SIZE = 10
NEW_TALLIES_PER_DAY = 5
# Every change edits all of these messages, and Discord limits how fast that can go.
MAX_POSTS = 5
DAY = timedelta(days=1)
DEFAULT_COOLDOWN_MINUTES = 5
# Two people adding to a tally this close together probably saw the same thing.
DOUBLE_COUNT_WINDOW = timedelta(minutes=1)


@dataclass(frozen=True)
class TallyDetails:
    tally: Tally
    last_bump: TallyBump | None


@dataclass(frozen=True)
class Bumped:
    details: TallyDetails
    bump_id: int


@dataclass(frozen=True)
class NeedsConfirmation:
    """Someone else just added to the tally, so this may be the same occasion."""

    last_bump: TallyBump


@dataclass(frozen=True)
class TallyPage:
    tallies: Sequence[Tally]
    total: int
    number: int
    count: int


class TallyService:
    def __init__(
        self, sessions: Sessions, now: Callable[[], datetime] = lambda: datetime.now(UTC)
    ) -> None:
        self._sessions = sessions
        self._now = now

    async def create(
        self,
        *,
        server_id: int,
        creator_id: int,
        name: str,
        start: int = 0,
        unlimited: bool = False,
    ) -> TallyDetails:
        name = _clean_name(name)
        async with self._sessions.begin() as session:
            repo = TallyRepo(session)
            server = await repo.lock_server(server_id)
            await _check_name_is_free(repo, server_id, name)
            now = self._now()
            if not unlimited:
                await _check_creation_limit(repo, server_id, creator_id, now)
            server.last_number += 1
            tally = Tally(
                server_id=server_id,
                number=server.last_number,
                name=name,
                count=start,
                creator_id=creator_id,
                created_at=now,
            )
            repo.add(tally)
        return TallyDetails(tally, last_bump=None)

    async def resolve(self, server_id: int, text: str) -> int:
        """Return the number of the tally someone means by a number, a name or part of one."""
        text = " ".join(text.split())
        if len(text) > MAX_NAME_LENGTH:
            raise _nothing_matches()
        async with self._sessions() as session:
            repo = TallyRepo(session)
            digits = text.removeprefix("#")
            if _is_number(digits):
                number = int(digits)
                tally = await repo.find(server_id, number) if number <= MAX_NUMBER else None
                if tally is None:
                    raise _no_such_tally(digits)
                return tally.number

            tally = await repo.find_by_name(server_id, text)
            if tally:
                return tally.number
            matches = await repo.list_highest(server_id, text, offset=0, limit=2)
        if not matches:
            raise _nothing_matches()
        if len(matches) > 1:
            raise UserError("Several tallies match that. Pick one from the list as you type.")
        return matches[0].number

    async def suggest(self, server_id: int, text: str, limit: int) -> Sequence[Tally]:
        async with self._sessions() as session:
            return await TallyRepo(session).list_highest(
                server_id, text.strip(), offset=0, limit=limit
            )

    async def get(self, server_id: int, number: int) -> TallyDetails:
        async with self._sessions() as session:
            repo = TallyRepo(session)
            tally = await repo.find(server_id, number)
            if tally is None:
                raise _no_such_tally(number)
            return TallyDetails(tally, await repo.find_last_bump(server_id, number))

    async def get_page(self, server_id: int, number: int, text: str | None = None) -> TallyPage:
        """Return a page of tallies, highest first, or the last page if there are fewer."""
        async with self._sessions() as session:
            repo = TallyRepo(session)
            total = await repo.count(server_id, text)
            if total == 0:
                raise UserError(
                    "No tallies match that."
                    if text
                    else "There are no tallies yet. Make one with `/tally create`."
                )
            count = math.ceil(total / PAGE_SIZE)
            number = min(number, count)
            tallies = await repo.list_highest(
                server_id, text, offset=(number - 1) * PAGE_SIZE, limit=PAGE_SIZE
            )
        return TallyPage(tallies, total, number, count)

    async def bump(
        self,
        *,
        server_id: int,
        number: int,
        person_id: int,
        confirmed: bool = False,
        unlimited: bool = False,
    ) -> Bumped | NeedsConfirmation:
        async with self._sessions.begin() as session:
            repo = TallyRepo(session)
            tally = await _lock_tally(repo, server_id, number)
            # Read after taking the lock, so bumps are timed in the order they happen.
            now = self._now()
            if not unlimited:
                await _check_cooldown(repo, tally, person_id, now)

            last_bump = await repo.find_last_bump(server_id, number)
            if (
                last_bump
                and not confirmed
                and last_bump.person_id != person_id
                and now - last_bump.bumped_at < DOUBLE_COUNT_WINDOW
            ):
                return NeedsConfirmation(last_bump)

            tally.count += 1
            bump = TallyBump(
                server_id=server_id, tally_number=number, person_id=person_id, bumped_at=now
            )
            repo.add(bump)
            await repo.flush()
            return Bumped(TallyDetails(tally, bump), bump.id)

    async def undo(self, server_id: int, number: int, bump_id: int) -> TallyDetails:
        async with self._sessions.begin() as session:
            repo = TallyRepo(session)
            tally = await _lock_tally(repo, server_id, number)
            if not await repo.delete_bump(bump_id):
                raise UserError("That was already undone.")
            # An admin may have set the count to 0 since.
            tally.count = max(tally.count - 1, 0)
            return TallyDetails(tally, await repo.find_last_bump(server_id, number))

    async def edit(
        self, server_id: int, number: int, *, name: str | None = None, count: int | None = None
    ) -> TallyDetails:
        """Change the name, the count, or both, or nothing if one of them is refused."""
        if name is None and count is None:
            raise UserError("Give the tally a new name, a new count, or both.")
        async with self._sessions.begin() as session:
            repo = TallyRepo(session)
            if name is not None:
                name = _clean_name(name)
                await repo.lock_server(server_id)
            tally = await _lock_tally(repo, server_id, number)
            if name is not None:
                await _check_name_is_free(repo, server_id, name, except_number=number)
                tally.name = name
            if count is not None:
                tally.count = count
            return TallyDetails(tally, await repo.find_last_bump(server_id, number))

    async def delete(self, server_id: int, number: int) -> None:
        async with self._sessions.begin() as session:
            if not await TallyRepo(session).delete(server_id, number):
                raise _no_such_tally(number)

    async def track_post(
        self, *, server_id: int, number: int, channel_id: int, message_id: int
    ) -> None:
        """Remember a message that shows a tally, and forget the least recently used ones."""
        async with self._sessions.begin() as session:
            repo = TallyRepo(session)
            if await repo.lock(server_id, number) is None:
                return
            await repo.save_post(
                server_id=server_id,
                number=number,
                channel_id=channel_id,
                message_id=message_id,
                used_at=self._now(),
            )
            posts = await repo.list_posts(server_id, number)
            await repo.delete_posts([post.message_id for post in posts[MAX_POSTS:]])

    async def get_posts(self, server_id: int, number: int) -> Sequence[TallyPost]:
        async with self._sessions() as session:
            return await TallyRepo(session).list_posts(server_id, number)

    async def forget_post(self, message_id: int) -> None:
        async with self._sessions.begin() as session:
            await TallyRepo(session).delete_posts([message_id])

    async def get_cooldown_minutes(self, server_id: int) -> int:
        async with self._sessions() as session:
            return await _get_cooldown_minutes(TallyRepo(session), server_id)

    async def set_cooldown_minutes(self, server_id: int, minutes: int) -> None:
        async with self._sessions.begin() as session:
            server = await TallyRepo(session).lock_server(server_id)
            server.cooldown_minutes = minutes


async def _lock_tally(repo: TallyRepo, server_id: int, number: int) -> Tally:
    tally = await repo.lock(server_id, number)
    if tally is None:
        raise _no_such_tally(number)
    return tally


async def _check_cooldown(repo: TallyRepo, tally: Tally, person_id: int, now: datetime) -> None:
    cooldown = timedelta(minutes=await _get_cooldown_minutes(repo, tally.server_id))
    own_bump = await repo.find_last_bump(tally.server_id, tally.number, person_id)
    if own_bump and now - own_bump.bumped_at < cooldown:
        available_at = math.ceil((own_bump.bumped_at + cooldown).timestamp())
        raise UserError(
            f"You already added to this tally. You can add to it again <t:{available_at}:R>."
        )


async def _get_cooldown_minutes(repo: TallyRepo, server_id: int) -> int:
    server = await repo.find_server(server_id)
    if server is None or server.cooldown_minutes is None:
        return DEFAULT_COOLDOWN_MINUTES
    return server.cooldown_minutes


async def _check_creation_limit(
    repo: TallyRepo, server_id: int, creator_id: int, now: datetime
) -> None:
    filled_at = await repo.find_nth_newest_creation(
        server_id, creator_id, NEW_TALLIES_PER_DAY, after=now - DAY
    )
    if filled_at:
        available_at = math.ceil((filled_at + DAY).timestamp())
        raise UserError(
            f"You can make {NEW_TALLIES_PER_DAY} tallies a day. "
            f"You can make another <t:{available_at}:R>."
        )


async def _check_name_is_free(
    repo: TallyRepo, server_id: int, name: str, *, except_number: int | None = None
) -> None:
    existing = await repo.find_by_name(server_id, name)
    if existing and existing.number != except_number:
        raise UserError(f"Tally #{existing.number} already has that name.")


def _clean_name(name: str) -> str:
    name = " ".join(name.split())
    if not name:
        raise UserError("A tally needs a name.")
    if len(name) > MAX_NAME_LENGTH:
        raise UserError(f"That name is too long. The most is {MAX_NAME_LENGTH} characters.")
    if _is_number(name.removeprefix("#")):
        raise UserError("A name can't be just a number, because tallies have numbers of their own.")
    # Discord shows these as raw IDs in the suggestions.
    if re.search(r"<(@|#|a?:)", name):
        raise UserError("Names can't contain mentions or custom emoji. Write the name out instead.")
    return name


def _is_number(text: str) -> bool:
    return text.isascii() and text.isdigit()


def _no_such_tally(number: int | str) -> UserError:
    return UserError(f"There's no tally #{number}. It may have been deleted.")


def _nothing_matches() -> UserError:
    return UserError("There's no tally like that. Find one with `/tally list`.")
