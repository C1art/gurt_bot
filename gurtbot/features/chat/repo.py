from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from gurtbot.features.chat.models import (
    ChatCall,
    ChatChannel,
    ChatOnlineTime,
    ChatOptOut,
    ChatPersonality,
    ChatServer,
)


class ChatRepo:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def find_server(self, server_id: int) -> ChatServer | None:
        return await self._session.get(ChatServer, server_id)

    async def lock_server(self, server_id: int) -> ChatServer:
        """Return the server's row, making other changes and calls wait for this transaction."""
        await self._session.execute(
            insert(ChatServer).values(server_id=server_id).on_conflict_do_nothing()
        )
        query = select(ChatServer).where(ChatServer.server_id == server_id).with_for_update()
        return (await self._session.scalars(query)).one()

    async def find_channel(self, server_id: int, channel_id: int) -> ChatChannel | None:
        return await self._session.get(ChatChannel, (server_id, channel_id))

    async def lock_channel(self, server_id: int, channel_id: int) -> ChatChannel:
        await self._session.execute(
            insert(ChatChannel)
            .values(server_id=server_id, channel_id=channel_id)
            .on_conflict_do_nothing()
        )
        query = select(ChatChannel).where(
            ChatChannel.server_id == server_id, ChatChannel.channel_id == channel_id
        )
        return (await self._session.scalars(query.with_for_update())).one()

    async def list_channels(self, server_id: int) -> Sequence[ChatChannel]:
        query = select(ChatChannel).where(ChatChannel.server_id == server_id)
        return (await self._session.scalars(query)).all()

    async def list_opted_out(self, server_id: int) -> Sequence[int]:
        query = select(ChatOptOut.person_id).where(ChatOptOut.server_id == server_id)
        return (await self._session.scalars(query)).all()

    async def add_opt_out(self, server_id: int, person_id: int) -> None:
        await self._session.execute(
            insert(ChatOptOut)
            .values(server_id=server_id, person_id=person_id)
            .on_conflict_do_nothing()
        )

    async def delete_opt_out(self, server_id: int, person_id: int) -> None:
        await self._session.execute(
            delete(ChatOptOut).where(
                ChatOptOut.server_id == server_id, ChatOptOut.person_id == person_id
            )
        )

    async def add_call(
        self,
        server_id: int,
        person_id: int | None,
        called_at: datetime,
        *,
        is_invited: bool,
        is_counted: bool = True,
    ) -> int:
        """Return the call's ID."""
        query = (
            insert(ChatCall)
            .values(
                server_id=server_id,
                person_id=person_id,
                called_at=called_at,
                is_invited=is_invited,
                is_counted=is_counted,
            )
            .returning(ChatCall.id)
        )
        return (await self._session.scalars(query)).one()

    async def set_cost(self, call_id: int, cost: int) -> None:
        await self._session.execute(
            update(ChatCall).where(ChatCall.id == call_id).values(cost=cost)
        )

    async def stop_counting(self, server_id: int, person_id: int | None = None) -> None:
        """Exclude the calls so far, by one person or by everyone, from the reply limits."""
        query = update(ChatCall).where(ChatCall.server_id == server_id, ChatCall.is_counted)
        if person_id is not None:
            query = query.where(ChatCall.person_id == person_id)
        await self._session.execute(query.values(is_counted=False))

    async def delete_call(self, call_id: int) -> None:
        await self._session.execute(delete(ChatCall).where(ChatCall.id == call_id))

    async def delete_calls_before(self, time: datetime) -> None:
        await self._session.execute(delete(ChatCall).where(ChatCall.called_at < time))

    async def list_call_times(
        self,
        server_id: int,
        person_id: int | None = None,
        *,
        after: datetime,
        is_invited: bool | None = None,
    ) -> Sequence[datetime]:
        """Return when one person, or everyone, got an answer that counts, oldest first."""
        query = select(ChatCall.called_at).where(
            ChatCall.server_id == server_id, ChatCall.called_at > after, ChatCall.is_counted
        )
        if person_id is not None:
            query = query.where(ChatCall.person_id == person_id)
        if is_invited is not None:
            query = query.where(ChatCall.is_invited == is_invited)
        return (await self._session.scalars(query.order_by(ChatCall.called_at))).all()

    async def sum_costs(self, server_id: int | None = None, *, after: datetime) -> int:
        """Return the cost of one server, or of all of them together."""
        query = select(func.coalesce(func.sum(ChatCall.cost), 0)).where(ChatCall.called_at > after)
        if server_id is not None:
            query = query.where(ChatCall.server_id == server_id)
        return int((await self._session.scalars(query)).one())

    async def list_online_times(
        self, server_id: int, *, after: datetime
    ) -> Sequence[ChatOnlineTime]:
        query = (
            select(ChatOnlineTime)
            .where(ChatOnlineTime.server_id == server_id, ChatOnlineTime.starts_at >= after)
            .order_by(ChatOnlineTime.starts_at)
        )
        return (await self._session.scalars(query)).all()

    def add_online_times(self, times: Sequence[ChatOnlineTime]) -> None:
        self._session.add_all(times)

    async def delete_online_times(self, server_id: int) -> None:
        await self._session.execute(
            delete(ChatOnlineTime).where(ChatOnlineTime.server_id == server_id)
        )

    def add_personality(self, personality: ChatPersonality) -> None:
        self._session.add(personality)

    async def find_personality(self, server_id: int) -> ChatPersonality | None:
        """Return a server's newest version."""
        query = (
            select(ChatPersonality)
            .where(ChatPersonality.server_id == server_id)
            .order_by(ChatPersonality.id.desc())
            .limit(1)
        )
        return await self._session.scalar(query)

    async def list_personalities(self, server_id: int) -> Sequence[ChatPersonality]:
        """Return a server's versions, newest first."""
        query = (
            select(ChatPersonality)
            .where(ChatPersonality.server_id == server_id)
            .order_by(ChatPersonality.id.desc())
        )
        return (await self._session.scalars(query)).all()

    async def delete_personalities(self, ids: Sequence[int]) -> None:
        await self._session.execute(delete(ChatPersonality).where(ChatPersonality.id.in_(ids)))
