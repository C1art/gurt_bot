import logging
import random
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from gurtbot.core.database import Sessions
from gurtbot.core.errors import UserError
from gurtbot.features.chat.ai import Ai, Answer
from gurtbot.features.chat.filters import is_clearly_serious, mentions_self_harm
from gurtbot.features.chat.memory import MemoryService
from gurtbot.features.chat.memory_repo import MemoryRepo
from gurtbot.features.chat.models import ChatChannel, ChatPersonality
from gurtbot.features.chat.mood import MoodPicker, split_moods
from gurtbot.features.chat.pacing import (
    DAY,
    MONTH,
    MONTHLY_BUDGET,
    PERSON_PACE,
    SERVER_PACE,
    count_today,
    get_next_reset,
)
from gurtbot.features.chat.prompt import (
    DEFAULT_PERSONALITY,
    ChatMessage,
    build_instructions,
    format_chat,
    select_chat,
)
from gurtbot.features.chat.recall import format_recall
from gurtbot.features.chat.repetition import (
    ask_without_repeating,
    find_worn_out_words,
    hide_old_replies,
)
from gurtbot.features.chat.repo import ChatRepo
from gurtbot.features.chat.scoring import Cue

logger = logging.getLogger(__name__)

SERIOUS_TIME = timedelta(hours=1)
MAX_REPLY_LENGTH = 300
# How often a reply with text may also come with an emoji.
EMOJI_CHANCE = 0.25
OUT_OF_REPLIES = "💤"
MAX_UNDOS = 5
DEFAULT_QUIET_HOURS = 3
MAX_UNINVITED_PER_DAY = 25


@dataclass(frozen=True)
class Reply:
    """What to post. Without text and emoji, that's nothing."""

    text: str = ""
    emoji: str = ""


NOTHING = Reply()


@dataclass(frozen=True)
class ChannelState:
    is_on: bool = True
    is_quiet: bool = False
    is_serious: bool = False

    @property
    def allows_uninvited(self) -> bool:
        return self.is_on and not self.is_quiet and not self.is_serious


@dataclass(frozen=True)
class Status:
    is_on: bool
    replies_today: int
    # In dollars, over the last 30 days.
    cost: float


@dataclass(frozen=True)
class Usage:
    """How many replies someone got and can still get."""

    used_today: int
    ready: int
    next_at: datetime
    resets_at: datetime
    # When the server gets replies again, or None if it has some left.
    server_next_at: datetime | None
    is_budget_used_up: bool


class ChatService:
    def __init__(
        self,
        sessions: Sessions,
        ai: Ai,
        memory: MemoryService,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        roll: Callable[[], float] = random.random,
        rng: random.Random | None = None,
    ) -> None:
        self._sessions = sessions
        self._ai = ai
        self._memory = memory
        self._now = now
        self._roll = roll
        self._moods = MoodPicker(now, rng)
        # When each person was last told that there are no replies left.
        self._told_at: dict[tuple[int, int], datetime] = {}

    async def respond(
        self,
        *,
        server_id: int,
        channel_id: int,
        person_id: int,
        messages: Sequence[ChatMessage],
        target_id: int,
        earlier: Sequence[ChatMessage] = (),
        cue: Cue = Cue.PING,
    ) -> Reply:
        """Decide what to say to a message, given the ones around it, oldest first."""
        async with self._sessions() as session:
            hidden = set(await ChatRepo(session).list_opted_out(server_id))
        everything = select_chat(messages, target_id, earlier)
        if everything is None:
            return NOTHING
        seen = {message.id for message in everything.messages}
        texts = [message.text for message in (*messages, *earlier) if message.id in seen]
        if any(map(is_clearly_serious, texts)):
            logger.info("Staying silent, because of a serious phrase: channel=%s", channel_id)
            await self._note_serious(server_id, channel_id)
            return NOTHING
        is_dark = any(map(mentions_self_harm, texts))
        if is_dark and cue is not Cue.PING:
            return NOTHING

        personality = await self._find_personality(server_id)
        changed_at = personality.changed_at if personality else None
        chat = select_chat(
            [
                message
                for message in hide_old_replies(messages, changed_at)
                if message.author_id not in hidden
            ],
            target_id,
            [message for message in earlier if message.author_id not in hidden],
        )
        if chat is None:
            return NOTHING
        call_id = await self._start_call(server_id, person_id, cue)
        if call_id is None:
            # Nothing judges this message, so a reaction could make light of something real.
            if is_dark or cue is not Cue.PING:
                return NOTHING
            return await self._say_out_of_replies(server_id, channel_id, person_id)
        worn_out = find_worn_out_words(messages)
        recall = await self._memory.recall(server_id, chat, hidden, worn_out, changed_at)
        text, moods = split_moods(_get_text(personality))
        mood = self._moods.pick(channel_id, moods)
        answer = await ask_without_repeating(
            self._ai,
            build_instructions(text, cue, mood),
            format_recall(recall) + format_chat(chat),
            worn_out,
        )
        async with self._sessions.begin() as session:
            if answer is None:
                await ChatRepo(session).delete_call(call_id)
            else:
                await ChatRepo(session).set_cost(call_id, answer.cost)
        if answer is None:
            return NOTHING
        if answer.is_real:
            logger.info("Staying silent, because it seems serious: channel=%s", channel_id)
            await self._note_serious(server_id, channel_id)
            return NOTHING
        if answer.remember:
            await self._memory.remember(server_id, person_id, answer.remember, chat)
        reply = self._check(answer)
        if reply != NOTHING and cue is Cue.PING and not is_dark:
            await self._end_serious_time(server_id, channel_id)
        return reply

    def _check(self, answer: Answer) -> Reply:
        text = " ".join(answer.text.split()).removeprefix("Gurt:").strip()
        if mentions_self_harm(text):
            logger.info("Dropped a reply that mentions self-harm")
            return NOTHING
        if len(text) > MAX_REPLY_LENGTH:
            text = f"{text[: MAX_REPLY_LENGTH - 1].rstrip()}…"
        keeps_emoji = not text or self._roll() < EMOJI_CHANCE
        return Reply(text, answer.emoji if keeps_emoji else "")

    async def _start_call(self, server_id: int, person_id: int, cue: Cue) -> int | None:
        """Count a call before it's made, or return None if a limit is reached."""
        now = self._now()
        # Someone who keeps talking to Gurt uses their own replies, with or without a ping.
        is_invited = cue is not Cue.NAME
        async with self._sessions.begin() as session:
            repo = ChatRepo(session)
            await repo.lock_server(server_id)
            await repo.delete_calls_before(now - MONTH)
            by_everyone = await repo.list_call_times(server_id, after=now - DAY)
            if not SERVER_PACE.allows(by_everyone, now):
                return None
            # Joining in uninvited doesn't use up anyone's own replies.
            alike = await repo.list_call_times(
                server_id,
                person_id if is_invited else None,
                after=now - DAY,
                is_invited=is_invited,
            )
            if is_invited and not PERSON_PACE.allows(alike, now):
                return None
            if not is_invited and count_today(alike, now) >= MAX_UNINVITED_PER_DAY:
                return None
            if await repo.sum_costs(after=now - MONTH) >= MONTHLY_BUDGET:
                logger.warning("The monthly chat budget is used up")
                return None
            return await repo.add_call(server_id, person_id, now, is_invited=is_invited)

    async def reset_usage(self, server_id: int, person_id: int | None = None) -> None:
        """Give one person, or everyone, all replies again. The budget isn't affected."""
        async with self._sessions.begin() as session:
            repo = ChatRepo(session)
            await repo.lock_server(server_id)
            await repo.stop_counting(server_id, person_id)
        for server, person in list(self._told_at):
            if server == server_id and person_id in (None, person):
                del self._told_at[server, person]

    async def _say_out_of_replies(self, server_id: int, channel_id: int, person_id: int) -> Reply:
        """React once, then stay silent until there could be a reply again."""
        now = self._now()
        told_at = self._told_at.get((server_id, person_id))
        if told_at and now - told_at < PERSON_PACE.refill:
            return NOTHING
        if (await self.get_channel_state(server_id, channel_id)).is_serious:
            return NOTHING
        self._told_at[server_id, person_id] = now
        return Reply(emoji=OUT_OF_REPLIES)

    async def _note_serious(self, server_id: int, channel_id: int) -> None:
        async with self._sessions.begin() as session:
            channel = await ChatRepo(session).lock_channel(server_id, channel_id)
            channel.serious_until = self._now() + SERIOUS_TIME
            # Nothing from such a conversation is remembered.
            await MemoryRepo(session).delete_visits_under(server_id, channel_id)

    async def _end_serious_time(self, server_id: int, channel_id: int) -> None:
        """Let Gurt join in again, because it was just pinged about something harmless."""
        now = self._now()
        async with self._sessions.begin() as session:
            channel = await ChatRepo(session).find_channel(server_id, channel_id)
            if channel and channel.serious_until and channel.serious_until > now:
                # Not emptied, so that no notes are written about what was said before this.
                channel.serious_until = now

    async def can_answer(
        self, server_id: int, channel_id: int, person_id: int, *, is_invited: bool = True
    ) -> bool:
        """Return whether someone may get an answer in a channel, apart from the limits."""
        async with self._sessions() as session:
            repo = ChatRepo(session)
            server = await repo.find_server(server_id)
            if server and not server.is_on:
                return False
            state = self._describe(await repo.find_channel(server_id, channel_id))
            if not (state.is_on and not state.is_quiet if is_invited else state.allows_uninvited):
                return False
            return person_id not in await repo.list_opted_out(server_id)

    async def is_on(self, server_id: int) -> bool:
        async with self._sessions() as session:
            server = await ChatRepo(session).find_server(server_id)
        return server is None or server.is_on

    async def turn(self, server_id: int, *, on: bool) -> None:
        async with self._sessions.begin() as session:
            (await ChatRepo(session).lock_server(server_id)).is_on = on

    async def get_channel_state(self, server_id: int, channel_id: int) -> ChannelState:
        async with self._sessions() as session:
            channel = await ChatRepo(session).find_channel(server_id, channel_id)
        return self._describe(channel)

    async def list_channel_states(self, server_id: int) -> dict[int, ChannelState]:
        """Return the state of every channel that was ever changed."""
        async with self._sessions() as session:
            channels = await ChatRepo(session).list_channels(server_id)
        return {channel.channel_id: self._describe(channel) for channel in channels}

    def _describe(self, channel: ChatChannel | None) -> ChannelState:
        if channel is None:
            return ChannelState()
        now = self._now()
        return ChannelState(
            is_on=channel.is_on,
            is_quiet=channel.quiet_until is not None and channel.quiet_until > now,
            is_serious=channel.serious_until is not None and channel.serious_until > now,
        )

    async def turn_channel(self, server_id: int, channel_id: int, *, on: bool) -> None:
        async with self._sessions.begin() as session:
            (await ChatRepo(session).lock_channel(server_id, channel_id)).is_on = on

    async def quiet(
        self, server_id: int, channel_id: int, person_id: int, hours: int | None = None
    ) -> datetime:
        """Return when the silence ends. Without hours, one that already started stays as it is."""
        async with self._sessions.begin() as session:
            channel = await ChatRepo(session).lock_channel(server_id, channel_id)
            now = self._now()
            if hours is None and channel.quiet_until and channel.quiet_until > now:
                return channel.quiet_until
            until = now + timedelta(hours=hours or DEFAULT_QUIET_HOURS)
            # Nobody can shorten someone else's silence by asking for another one.
            if channel.quiet_until is None or channel.quiet_until < until:
                channel.quiet_until = until
                channel.quieted_by = person_id
            return channel.quiet_until

    async def wake(
        self, server_id: int, channel_id: int, person_id: int, *, is_admin: bool
    ) -> None:
        async with self._sessions.begin() as session:
            channel = await ChatRepo(session).lock_channel(server_id, channel_id)
            if not self._describe(channel).is_quiet:
                raise UserError("Nobody asked me to be quiet here.")
            if channel.quieted_by != person_id and not is_admin:
                raise UserError("Only an admin or the person who asked for quiet can end it.")
            channel.quiet_until = None
            channel.quieted_by = None

    async def opt_out(self, server_id: int, person_id: int) -> None:
        async with self._sessions.begin() as session:
            await ChatRepo(session).add_opt_out(server_id, person_id)
        await self._memory.forget_all(server_id, person_id)

    async def is_opted_out(self, server_id: int, person_id: int) -> bool:
        async with self._sessions() as session:
            return person_id in await ChatRepo(session).list_opted_out(server_id)

    async def opt_in(self, server_id: int, person_id: int) -> None:
        async with self._sessions.begin() as session:
            await ChatRepo(session).delete_opt_out(server_id, person_id)

    async def get_status(self, server_id: int) -> Status:
        now = self._now()
        async with self._sessions() as session:
            repo = ChatRepo(session)
            server = await repo.find_server(server_id)
            replies = await repo.list_call_times(server_id, after=now - DAY)
            cost = await repo.sum_costs(server_id, after=now - MONTH)
        return Status(
            server is None or server.is_on, count_today(replies, now), cost / 1_000_000_000
        )

    async def get_usage(self, server_id: int, person_id: int) -> Usage:
        now = self._now()
        async with self._sessions() as session:
            repo = ChatRepo(session)
            server = await repo.find_server(server_id)
            if server and not server.is_on:
                raise UserError("Gurt's chatting is turned off on this server.")
            if person_id in await repo.list_opted_out(server_id):
                raise UserError(
                    "You opted out, so your messages aren't sent to the AI and I don't answer you."
                )
            by_everyone = await repo.list_call_times(server_id, after=now - DAY)
            own = await repo.list_call_times(server_id, person_id, after=now - DAY, is_invited=True)
            cost = await repo.sum_costs(after=now - MONTH)
        return Usage(
            used_today=count_today(own, now),
            ready=PERSON_PACE.count_ready(own, now),
            next_at=PERSON_PACE.get_next_time(own, now),
            resets_at=get_next_reset(now),
            server_next_at=None
            if SERVER_PACE.allows(by_everyone, now)
            else SERVER_PACE.get_next_time(by_everyone, now),
            is_budget_used_up=cost >= MONTHLY_BUDGET,
        )

    async def get_personality(self, server_id: int) -> str:
        return _get_text(await self._find_personality(server_id))

    async def _find_personality(self, server_id: int) -> ChatPersonality | None:
        """Return the latest version, or None if it was never changed."""
        async with self._sessions() as session:
            return await ChatRepo(session).find_personality(server_id)

    async def set_personality(self, server_id: int, person_id: int, text: str) -> None:
        text = text.strip()
        if not text:
            raise UserError(
                "The personality can't be empty. The reset button brings back the default."
            )
        await self._add_personality(
            server_id, person_id, None if text == DEFAULT_PERSONALITY else text
        )

    async def reset_personality(self, server_id: int, person_id: int) -> None:
        await self._add_personality(server_id, person_id, None)

    async def _add_personality(self, server_id: int, person_id: int, text: str | None) -> None:
        async with self._sessions.begin() as session:
            repo = ChatRepo(session)
            await repo.lock_server(server_id)
            versions = await repo.list_personalities(server_id)
            if text == (versions[0].text if versions else None):
                return
            await repo.delete_personalities([old.id for old in versions[MAX_UNDOS:]])
            repo.add_personality(
                ChatPersonality(
                    server_id=server_id, text=text, changed_by=person_id, changed_at=self._now()
                )
            )

    async def undo_personality(self, server_id: int) -> None:
        async with self._sessions.begin() as session:
            repo = ChatRepo(session)
            await repo.lock_server(server_id)
            versions = await repo.list_personalities(server_id)
            if not versions:
                raise UserError("There's no change to undo.")
            await repo.delete_personalities([versions[0].id])


def _get_text(personality: ChatPersonality | None) -> str:
    return (personality.text if personality else None) or DEFAULT_PERSONALITY
