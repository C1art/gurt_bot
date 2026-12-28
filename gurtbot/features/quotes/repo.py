from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import ColumnElement, delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from gurtbot.features.quotes.models import Quote, QuoteServer, QuoteUsageReset


class QuoteRepo:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def find_server(self, server_id: int) -> QuoteServer | None:
        return await self._session.get(QuoteServer, server_id)

    async def lock_server(self, server_id: int) -> QuoteServer:
        """Return the server's row, making other saves there wait for this transaction."""
        await self._session.execute(
            insert(QuoteServer).values(server_id=server_id).on_conflict_do_nothing()
        )
        query = select(QuoteServer).where(QuoteServer.server_id == server_id).with_for_update()
        return (await self._session.scalars(query)).one()

    def add(self, quote: Quote) -> None:
        self._session.add(quote)

    async def find(self, server_id: int, number: int) -> Quote | None:
        return await self._session.get(Quote, (server_id, number))

    async def find_by_message(self, server_id: int, message_id: int) -> Quote | None:
        query = select(Quote).where(Quote.server_id == server_id, Quote.message_id == message_id)
        return await self._session.scalar(query)

    async def list_all(self, server_id: int) -> Sequence[Quote]:
        query = select(Quote).where(Quote.server_id == server_id).order_by(Quote.number)
        return (await self._session.scalars(query)).all()

    async def find_random(self, server_id: int, person_id: int | None) -> Quote | None:
        query = select(Quote).where(*_filters(server_id, person_id)).order_by(func.random())
        return await self._session.scalar(query.limit(1))

    async def list_random(self, server_id: int, limit: int) -> Sequence[Quote]:
        query = select(Quote).where(Quote.server_id == server_id).order_by(func.random())
        return (await self._session.scalars(query.limit(limit))).all()

    async def count(self, server_id: int, person_id: int | None, text: str | None) -> int:
        query = select(func.count()).select_from(Quote)
        return (
            await self._session.scalars(query.where(*_filters(server_id, person_id, text)))
        ).one()

    async def list_newest(
        self, server_id: int, person_id: int | None, text: str | None, *, offset: int, limit: int
    ) -> Sequence[Quote]:
        query = (
            select(Quote)
            .where(*_filters(server_id, person_id, text))
            .order_by(Quote.number.desc())
            .offset(offset)
            .limit(limit)
        )
        return (await self._session.scalars(query)).all()

    async def count_by_person(self, server_id: int, limit: int) -> list[tuple[int, int]]:
        """Return the most-quoted people as (person ID, number of quotes)."""
        total = func.count()
        query = (
            select(Quote.person_id, total)
            .where(Quote.server_id == server_id)
            .group_by(Quote.person_id)
            .order_by(total.desc(), Quote.person_id)
            .limit(limit)
        )
        return [(person_id, count) for person_id, count in await self._session.execute(query)]

    async def delete(self, server_id: int, number: int) -> bool:
        """Return whether the quote existed."""
        query = (
            delete(Quote)
            .where(Quote.server_id == server_id, Quote.number == number)
            .returning(Quote.number)
        )
        return await self._session.scalar(query) is not None

    async def find_nth_newest_save(
        self, server_id: int, saver_id: int, n: int, *, after: datetime
    ) -> datetime | None:
        query = (
            select(Quote.saved_at)
            .where(Quote.server_id == server_id, Quote.saver_id == saver_id, Quote.saved_at > after)
            .order_by(Quote.saved_at.desc())
            .offset(n - 1)
            .limit(1)
        )
        return await self._session.scalar(query)

    async def find_usage_reset(self, server_id: int, saver_id: int) -> datetime | None:
        reset = await self._session.get(QuoteUsageReset, (server_id, saver_id))
        return reset.reset_at if reset else None

    async def set_usage_reset(self, server_id: int, saver_id: int, reset_at: datetime) -> None:
        await self._session.execute(
            insert(QuoteUsageReset)
            .values(server_id=server_id, saver_id=saver_id, reset_at=reset_at)
            .on_conflict_do_update(
                index_elements=[QuoteUsageReset.server_id, QuoteUsageReset.saver_id],
                set_={"reset_at": reset_at},
            )
        )


def _filters(
    server_id: int, person_id: int | None, text: str | None = None
) -> list[ColumnElement[bool]]:
    filters = [Quote.server_id == server_id]
    if person_id is not None:
        filters.append(Quote.person_id == person_id)
    if text is not None:
        filters.append(Quote.text.icontains(text, autoescape=True))
    return filters
