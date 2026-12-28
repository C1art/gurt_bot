import logging
import random
import re
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping, Sequence, Set
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from gurtbot.core.database import Sessions
from gurtbot.core.errors import UserError
from gurtbot.features.chat.ai import Note, NoteTaker
from gurtbot.features.chat.filters import is_clearly_serious
from gurtbot.features.chat.memory_repo import MemoryRepo
from gurtbot.features.chat.models import ChatMemory, ChatVisit
from gurtbot.features.chat.notes import (
    LEAD_TIME,
    MAX_NOTE_LENGTH,
    MAX_NOTES,
    MAX_VISIT_TIME,
    NOTE_INSTRUCTIONS,
    QUIET_TIME,
    Transcript,
    build_transcript,
    cut_visit,
    find_people,
    format_note_request,
    is_private,
    link_names,
)
from gurtbot.features.chat.pacing import MONTH, MONTHLY_BUDGET
from gurtbot.features.chat.prompt import Chat, ChatMessage
from gurtbot.features.chat.recall import Memory, Recall, get_words, pick_notes
from gurtbot.features.chat.repo import ChatRepo

logger = logging.getLogger(__name__)


MAX_KEPT_NOTES = 100
MAX_KEPT_LAUGHS = 50
UNUSED_TIME = timedelta(days=60)

MAX_RECALLED_NOTES = 15
MAX_OLD_NOTES = 30
RECALLED_LAUGHS = 4
RECALLED_SAYINGS = 5
MAX_SAYING_LENGTH = 150

LAUGHS_NEEDED = 2
MAX_WATCHED_REPLIES = 500
_LAUGHS = frozenset("😂🤣😆😹💀☠😭")
_LAUGH_NAMES = re.compile(r"lol|lmf?ao|rofl|kek|haha|laugh|joy|skull|xd|dead", re.IGNORECASE)

PAGE_SIZE = 8

# Returns random things that people said in a server, with who said them.
type GetSayings = Callable[[int], Awaitable[Sequence[tuple[int, str]]]]


@dataclass
class WatchedReply:
    server_id: int
    person_id: int
    name: str
    said: str
    reply: str
    laughs: set[tuple[int, str]] = field(default_factory=set[tuple[int, str]])


@dataclass(frozen=True)
class MemoryPage:
    memories: Sequence[Memory]
    total: int
    number: int
    count: int


class MemoryService:
    """Remembers running jokes and what made people laugh."""

    def __init__(
        self,
        sessions: Sessions,
        ai: NoteTaker,
        get_sayings: GetSayings,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        rng: random.Random | None = None,
    ) -> None:
        self._sessions = sessions
        self._ai = ai
        self._get_sayings = get_sayings
        self._now = now
        self._rng = rng or random.Random()
        # Recent replies by message ID. After a restart, laughs at older ones aren't noticed.
        self._watched: OrderedDict[int, WatchedReply] = OrderedDict()

    async def recall(
        self,
        server_id: int,
        chat: Chat,
        hidden: set[int],
        worn_out: Set[str] = frozenset(),
        since: datetime | None = None,
    ) -> Recall:
        """Return what's worth remembering for a chat.

        Leaves out hidden people, worn out words, and replies of Gurt's from before since.
        """
        now = self._now()
        async with self._sessions() as session:
            memories = await _load(MemoryRepo(session), server_id)
        memories = [
            memory
            for memory in memories
            if memory.used_at > now - UNUSED_TIME
            and not hidden & memory.people.keys()
            and not worn_out & get_words(f"{memory.text} {memory.reply or ''}")
        ]
        names = {message.author_id: message.name for message in chat.messages}
        notes = pick_notes(
            [memory for memory in memories if memory.reply is None],
            target_id=chat.target.author_id,
            people=set(names),
            text=" ".join(message.text for message in chat.messages),
            limit=MAX_RECALLED_NOTES,
        )
        laughs = [
            memory
            for memory in memories
            if memory.reply is not None and (since is None or memory.created_at >= since)
        ]
        laughs = self._rng.sample(laughs, min(len(laughs), RECALLED_LAUGHS))
        if used := [memory.id for memory in (*notes, *laughs)]:
            async with self._sessions.begin() as session:
                await MemoryRepo(session).mark_used(used, now)

        sayings = [
            " ".join(text.split())
            for person_id, text in await self._get_sayings(server_id)
            if person_id not in hidden and len(text) <= MAX_SAYING_LENGTH
        ]
        return Recall(
            [note.describe(names) for note in notes],
            [(memory.text, memory.reply or "") for memory in laughs],
            [saying for saying in sayings if not _is_touchy(saying)][:RECALLED_SAYINGS],
        )

    def watch_reply(
        self, message_id: int, *, server_id: int, person_id: int, name: str, said: str, reply: str
    ) -> None:
        """Start looking for laughs at a reply."""
        self._watched[message_id] = WatchedReply(server_id, person_id, name, said, reply)
        if len(self._watched) > MAX_WATCHED_REPLIES:
            self._watched.popitem(last=False)

    async def add_reaction(self, message_id: int, person_id: int, emoji: str) -> None:
        """Remember a reply once it got enough laughs."""
        watched = self._watched.get(message_id)
        if watched is None or not _is_laugh(emoji):
            return
        watched.laughs.add((person_id, emoji))
        if len(watched.laughs) < LAUGHS_NEEDED:
            return
        del self._watched[message_id]
        said = " ".join(watched.said.split())
        if len(said) > MAX_SAYING_LENGTH or _is_touchy(said):
            return
        async with self._sessions.begin() as session:
            await self._add(
                session,
                watched.server_id,
                text=said,
                reply=watched.reply,
                people={watched.person_id: watched.name},
            )

    async def note_visit(self, server_id: int, settings_channel_id: int, channel_id: int) -> None:
        """Plan to write notes about a chat that Gurt just took part in."""
        now = self._now()
        async with self._sessions.begin() as session:
            await MemoryRepo(session).save_visit(
                server_id=server_id,
                settings_channel_id=settings_channel_id,
                channel_id=channel_id,
                started_at=now,
                due_at=now + QUIET_TIME,
            )

    async def list_due_visits(self) -> Sequence[ChatVisit]:
        async with self._sessions() as session:
            return await MemoryRepo(session).list_due_visits(self._now())

    def get_time(self, visit: ChatVisit) -> tuple[datetime, datetime]:
        """Return from when until when a chat's messages are worth reading."""
        return visit.started_at - LEAD_TIME, visit.started_at + MAX_VISIT_TIME

    async def drop_visit(self, channel_id: int) -> None:
        async with self._sessions.begin() as session:
            await MemoryRepo(session).delete_visit(channel_id)

    async def finish_visit(
        self, visit: ChatVisit, messages: Sequence[ChatMessage], gurt_id: int
    ) -> None:
        """Write notes about a chat, given the messages in its time, unless it's still going on."""
        now = self._now()
        quiet_at = messages[-1].sent_at + QUIET_TIME if messages else now
        if quiet_at > now and now - visit.started_at < MAX_VISIT_TIME:
            async with self._sessions.begin() as session:
                await MemoryRepo(session).postpone_visit(visit.channel_id, quiet_at)
            return
        # Dropped first, so that a problem can't make Gurt pay for the same chat forever.
        await self.drop_visit(visit.channel_id)

        messages = cut_visit(messages)
        if any(is_clearly_serious(message.text) for message in messages):
            logger.info("No notes about a serious chat: channel=%s", visit.channel_id)
            return
        since = await self._find_note_start(visit)
        if since is None:
            logger.info("No notes, because chatting is off here: channel=%s", visit.channel_id)
            return
        async with self._sessions() as session:
            hidden = set(await ChatRepo(session).list_opted_out(visit.server_id))
            memories = await _load(MemoryRepo(session), visit.server_id)
        transcript = build_transcript(
            [
                message
                for message in messages
                if message.sent_at >= since
                and message.author_id not in hidden
                and not is_private(message.text)
            ],
            gurt_id,
        )
        if transcript is None:
            logger.info("No notes about a short chat: channel=%s", visit.channel_id)
            return
        old = pick_notes(
            [memory for memory in memories if memory.reply is None],
            target_id=0,
            people=set(transcript.people.values()),
            text=transcript.text,
            limit=MAX_OLD_NOTES,
        )
        await self._write_notes(visit.server_id, transcript, old)

    async def _find_note_start(self, visit: ChatVisit) -> datetime | None:
        """Return from when on a chat may be noted, or None if it may not be at all."""
        async with self._sessions() as session:
            repo = ChatRepo(session)
            server = await repo.find_server(visit.server_id)
            channel = await repo.find_channel(visit.server_id, visit.settings_channel_id)
        if (server and not server.is_on) or (channel and not channel.is_on):
            return None
        # Nothing from a serious conversation is remembered.
        serious_until = channel.serious_until if channel else None
        if serious_until is None:
            return visit.started_at - LEAD_TIME
        return serious_until if serious_until <= self._now() else None

    async def _write_notes(
        self, server_id: int, transcript: Transcript, old: Sequence[Memory]
    ) -> None:
        async with self._sessions.begin() as session:
            repo = ChatRepo(session)
            if await repo.sum_costs(after=self._now() - MONTH) >= MONTHLY_BUDGET:
                return
            call_id = await repo.add_call(
                server_id, None, self._now(), is_invited=False, is_counted=False
            )
        answer = await self._ai.take_notes(NOTE_INSTRUCTIONS, format_note_request(transcript, old))
        async with self._sessions.begin() as session:
            repo = ChatRepo(session)
            if answer is None:
                await repo.delete_call(call_id)
                return
            await repo.set_cost(call_id, answer.cost)
            notes: Sequence[Note] = [] if answer.is_serious else answer.notes[:MAX_NOTES]
            old_ids = {memory.id for memory in old}
            saved = [
                await self._save_note(session, server_id, note, transcript.people, old_ids)
                for note in notes
            ]
        logger.info(
            "Kept %s of %s notes about a chat%s: server=%s",
            sum(saved),
            len(answer.notes),
            " that got serious" if answer.is_serious else "",
            server_id,
        )

    async def remember(self, server_id: int, person_id: int, text: str, chat: Chat) -> None:
        """Keep something that someone asked Gurt to remember."""
        people = {
            message.name: message.author_id
            for message in (*chat.messages, chat.target)
            if not message.is_gurt
        }
        async with self._sessions.begin() as session:
            is_kept = await self._save_note(
                session, server_id, Note(text), people, set(), asked_by=person_id
            )
        logger.info(
            "%s a note someone asked for: server=%s", "Kept" if is_kept else "Dropped", server_id
        )

    async def _save_note(
        self,
        session: AsyncSession,
        server_id: int,
        note: Note,
        people: dict[str, int],
        old_ids: set[int],
        asked_by: int | None = None,
    ) -> bool:
        text = " ".join(note.text.split())
        if not text or len(text) > MAX_NOTE_LENGTH:
            return False
        about = find_people(text, note.about, people)
        text = link_names(text, about)
        # Checked without the names, because those can be anything.
        if is_private(text):
            return False
        if asked_by and not about:
            # Otherwise only admins could see and delete it.
            about = {id: name for name, id in people.items() if id == asked_by}
        # Before touching any memories, like everything else that deletes them.
        await ChatRepo(session).lock_server(server_id)
        if note.replaces in old_ids:
            await MemoryRepo(session).delete_memories(server_id, [note.replaces])
        return await self._add(session, server_id, text=text, reply=None, people=about)

    async def _add(
        self,
        session: AsyncSession,
        server_id: int,
        *,
        text: str,
        reply: str | None,
        people: dict[int, str],
    ) -> bool:
        """Return whether the memory was added, making room for it if needed."""
        now = self._now()
        chat_repo, repo = ChatRepo(session), MemoryRepo(session)
        await chat_repo.lock_server(server_id)
        # Someone may have opted out since the chat was read.
        if people.keys() & set(await chat_repo.list_opted_out(server_id)):
            return False
        limit = MAX_KEPT_NOTES if reply is None else MAX_KEPT_LAUGHS
        alike = [
            memory
            for memory in await repo.list_memories(server_id)
            if (memory.reply is None) == (reply is None)
        ]
        alike.sort(key=lambda memory: memory.used_at, reverse=True)
        stale = [memory.id for memory in alike if memory.used_at <= now - UNUSED_TIME]
        await repo.delete_memories(
            server_id, [*stale, *(memory.id for memory in alike[limit - 1 :])]
        )
        await repo.add_memory(
            ChatMemory(server_id=server_id, text=text, reply=reply, created_at=now, used_at=now),
            people,
        )
        return True

    async def get_page(
        self, server_id: int, number: int, person_id: int | None = None
    ) -> MemoryPage:
        """Return a page of memories about one person, or all of them, newest first."""
        async with self._sessions() as session:
            memories = await _load(MemoryRepo(session), server_id)
        if person_id is not None:
            memories = [memory for memory in memories if person_id in memory.people]
        if not memories:
            raise UserError(
                "I don't remember anything yet."
                if person_id is None
                else "I don't remember anything about you."
            )
        count = (len(memories) + PAGE_SIZE - 1) // PAGE_SIZE
        number = min(number, count)
        start = (number - 1) * PAGE_SIZE
        return MemoryPage(memories[start : start + PAGE_SIZE], len(memories), number, count)

    async def forget(self, server_id: int, memory_id: int, person_id: int | None = None) -> None:
        """Delete one memory. With a person, only if it's about them."""
        async with self._sessions.begin() as session:
            repo = MemoryRepo(session)
            memory = next(
                (found for found in await _load(repo, server_id) if found.id == memory_id), None
            )
            if memory is None or (person_id is not None and person_id not in memory.people):
                about = "" if person_id is None else " about you"
                raise UserError(f"There's no memory #{memory_id}{about}.")
            await repo.delete_memories(server_id, [memory_id])

    async def forget_all(self, server_id: int, person_id: int | None = None) -> None:
        """Delete every memory, or those about one person."""
        for message_id, watched in list(self._watched.items()):
            if watched.server_id == server_id and person_id in (None, watched.person_id):
                del self._watched[message_id]
        async with self._sessions.begin() as session:
            await ChatRepo(session).lock_server(server_id)
            repo = MemoryRepo(session)
            ids = [
                memory.id
                for memory in await _load(repo, server_id)
                if person_id is None or person_id in memory.people
            ]
            await repo.delete_memories(server_id, ids)
            # Otherwise notes about the chats right before this would still follow.
            await repo.delete_visits(server_id)


async def _load(repo: MemoryRepo, server_id: int) -> list[Memory]:
    people: dict[int, dict[int, str]] = {}
    for person in await repo.list_people(server_id):
        people.setdefault(person.memory_id, {})[person.person_id] = person.name
    return [
        Memory(
            memory.id,
            memory.text,
            memory.reply,
            memory.created_at,
            memory.used_at,
            _get(people, memory.id),
        )
        for memory in await repo.list_memories(server_id)
    ]


def _get(people: Mapping[int, Mapping[int, str]], memory_id: int) -> Mapping[int, str]:
    return people.get(memory_id, {})


def _is_touchy(text: str) -> bool:
    return is_private(text) or is_clearly_serious(text)


def _is_laugh(emoji: str) -> bool:
    # Some emoji come with an invisible character that asks for the colored version.
    return emoji.removesuffix("\ufe0f") in _LAUGHS or _LAUGH_NAMES.search(emoji) is not None
