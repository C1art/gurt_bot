from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from gurtbot.features.chat.models import ChatMemory, ChatMemoryPerson, ChatVisit


class MemoryRepo:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_memories(self, server_id: int) -> Sequence[ChatMemory]:
        """Return a server's memories, newest first."""
        query = (
            select(ChatMemory)
            .where(ChatMemory.server_id == server_id)
            .order_by(ChatMemory.id.desc())
        )
        return (await self._session.scalars(query)).all()

    async def list_people(self, server_id: int) -> Sequence[ChatMemoryPerson]:
        """Return who a server's memories are about."""
        query = (
            select(ChatMemoryPerson)
            .join(ChatMemory, ChatMemory.id == ChatMemoryPerson.memory_id)
            .where(ChatMemory.server_id == server_id)
        )
        return (await self._session.scalars(query)).all()

    async def add_memory(self, memory: ChatMemory, people: dict[int, str]) -> None:
        self._session.add(memory)
        await self._session.flush()
        self._session.add_all(
            ChatMemoryPerson(memory_id=memory.id, person_id=person_id, name=name)
            for person_id, name in people.items()
        )

    async def delete_memories(self, server_id: int, ids: Sequence[int]) -> None:
        await self._session.execute(
            delete(ChatMemory).where(ChatMemory.server_id == server_id, ChatMemory.id.in_(ids))
        )

    async def mark_used(self, ids: Sequence[int], used_at: datetime) -> None:
        await self._session.execute(
            update(ChatMemory).where(ChatMemory.id.in_(ids)).values(used_at=used_at)
        )

    async def save_visit(
        self,
        *,
        server_id: int,
        settings_channel_id: int,
        channel_id: int,
        started_at: datetime,
        due_at: datetime,
    ) -> None:
        """Start a visit, or put off the end of the one that's already going on."""
        await self._session.execute(
            insert(ChatVisit)
            .values(
                channel_id=channel_id,
                server_id=server_id,
                settings_channel_id=settings_channel_id,
                started_at=started_at,
                due_at=due_at,
            )
            .on_conflict_do_update(index_elements=[ChatVisit.channel_id], set_={"due_at": due_at})
        )

    async def list_due_visits(self, now: datetime) -> Sequence[ChatVisit]:
        query = select(ChatVisit).where(ChatVisit.due_at <= now).order_by(ChatVisit.due_at)
        return (await self._session.scalars(query)).all()

    async def postpone_visit(self, channel_id: int, due_at: datetime) -> None:
        await self._session.execute(
            update(ChatVisit).where(ChatVisit.channel_id == channel_id).values(due_at=due_at)
        )

    async def delete_visit(self, channel_id: int) -> None:
        await self._session.execute(delete(ChatVisit).where(ChatVisit.channel_id == channel_id))

    async def delete_visits(self, server_id: int) -> None:
        await self._session.execute(delete(ChatVisit).where(ChatVisit.server_id == server_id))

    async def delete_visits_under(self, server_id: int, settings_channel_id: int) -> None:
        """Delete the visits to a channel and its threads."""
        await self._session.execute(
            delete(ChatVisit).where(
                ChatVisit.server_id == server_id,
                ChatVisit.settings_channel_id == settings_channel_id,
            )
        )
