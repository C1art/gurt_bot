from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import ColumnElement, String, cast, delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from gurtbot.features.tallies.models import Tally, TallyBump, TallyPost, TallyServer


class TallyRepo:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def find_server(self, server_id: int) -> TallyServer | None:
        return await self._session.get(TallyServer, server_id)

    async def lock_server(self, server_id: int) -> TallyServer:
        """Return the server's row, making other changes to its names and settings wait."""
        await self._session.execute(
            insert(TallyServer).values(server_id=server_id).on_conflict_do_nothing()
        )
        query = select(TallyServer).where(TallyServer.server_id == server_id).with_for_update()
        return (await self._session.scalars(query)).one()

    def add(self, row: Tally | TallyBump) -> None:
        self._session.add(row)

    async def flush(self) -> None:
        """Send added rows to the database, which gives them their IDs."""
        await self._session.flush()

    async def find(self, server_id: int, number: int) -> Tally | None:
        return await self._session.get(Tally, (server_id, number))

    async def lock(self, server_id: int, number: int) -> Tally | None:
        """Return the tally, making other changes to it wait for this transaction."""
        query = select(Tally).where(Tally.server_id == server_id, Tally.number == number)
        return await self._session.scalar(query.with_for_update())

    async def find_by_name(self, server_id: int, name: str) -> Tally | None:
        query = select(Tally).where(
            Tally.server_id == server_id, func.lower(Tally.name) == func.lower(name)
        )
        return await self._session.scalar(query)

    async def count(self, server_id: int, text: str | None) -> int:
        query = select(func.count()).select_from(Tally).where(*_filters(server_id, text))
        return (await self._session.scalars(query)).one()

    async def list_highest(
        self, server_id: int, text: str | None, *, offset: int, limit: int
    ) -> Sequence[Tally]:
        query = (
            select(Tally)
            .where(*_filters(server_id, text))
            .order_by(Tally.count.desc(), Tally.number)
            .offset(offset)
            .limit(limit)
        )
        return (await self._session.scalars(query)).all()

    async def find_nth_newest_creation(
        self, server_id: int, creator_id: int, n: int, *, after: datetime
    ) -> datetime | None:
        query = (
            select(Tally.created_at)
            .where(
                Tally.server_id == server_id,
                Tally.creator_id == creator_id,
                Tally.created_at > after,
            )
            .order_by(Tally.created_at.desc())
            .offset(n - 1)
            .limit(1)
        )
        return await self._session.scalar(query)

    async def delete(self, server_id: int, number: int) -> bool:
        """Return whether the tally existed."""
        query = (
            delete(Tally)
            .where(Tally.server_id == server_id, Tally.number == number)
            .returning(Tally.number)
        )
        return await self._session.scalar(query) is not None

    async def find_last_bump(
        self, server_id: int, number: int, person_id: int | None = None
    ) -> TallyBump | None:
        """Return the newest bump by this person, or by anyone."""
        query = select(TallyBump).where(
            TallyBump.server_id == server_id, TallyBump.tally_number == number
        )
        if person_id is not None:
            query = query.where(TallyBump.person_id == person_id)
        query = query.order_by(TallyBump.bumped_at.desc(), TallyBump.id.desc()).limit(1)
        return await self._session.scalar(query)

    async def delete_bump(self, bump_id: int) -> bool:
        """Return whether the bump existed."""
        query = delete(TallyBump).where(TallyBump.id == bump_id).returning(TallyBump.id)
        return await self._session.scalar(query) is not None

    async def save_post(
        self,
        *,
        server_id: int,
        number: int,
        channel_id: int,
        message_id: int,
        used_at: datetime,
    ) -> None:
        await self._session.execute(
            insert(TallyPost)
            .values(
                message_id=message_id,
                channel_id=channel_id,
                server_id=server_id,
                tally_number=number,
                used_at=used_at,
            )
            .on_conflict_do_update(index_elements=[TallyPost.message_id], set_={"used_at": used_at})
        )

    async def list_posts(self, server_id: int, number: int) -> Sequence[TallyPost]:
        """Return the messages showing a tally, most recently used first."""
        query = (
            select(TallyPost)
            .where(TallyPost.server_id == server_id, TallyPost.tally_number == number)
            .order_by(TallyPost.used_at.desc(), TallyPost.message_id.desc())
        )
        return (await self._session.scalars(query)).all()

    async def delete_posts(self, message_ids: Sequence[int]) -> None:
        await self._session.execute(delete(TallyPost).where(TallyPost.message_id.in_(message_ids)))


def _filters(server_id: int, text: str | None) -> list[ColumnElement[bool]]:
    filters = [Tally.server_id == server_id]
    if text:
        number = text.removeprefix("#")
        filters.append(
            or_(
                Tally.name.icontains(text, autoescape=True),
                cast(Tally.number, String) == number,
            )
        )
    return filters
