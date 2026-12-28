import logging
import random
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from gurtbot.core.database import Sessions
from gurtbot.features.chat.filters import mentions_self_harm
from gurtbot.features.chat.models import ChatOnlineTime
from gurtbot.features.chat.pacing import DAY, SERVER_PACE
from gurtbot.features.chat.repo import ChatRepo
from gurtbot.features.chat.schedule import Window, draw_windows, get_day
from gurtbot.features.chat.scoring import Cue, get_follow_up_chance, get_join_chance

logger = logging.getLogger(__name__)

RECENTLY = timedelta(minutes=2)
UNINVITED_BREAK = timedelta(minutes=10)
# How long Gurt stays in a chat after its last message there, once its online time is over.
STAY_TIME = timedelta(minutes=10)
# How long Gurt stays in a conversation that a ping started while it was offline.
MAX_OFFLINE_ANSWERS = 3
FORCED_TIME = timedelta(minutes=5)


@dataclass
class Talk:
    """What happened in a channel since Gurt last said something there."""

    spoke_at: datetime
    # Whom Gurt answered.
    person_id: int
    others_spoke: bool = False
    # How many answers in a row were to messages without a ping or the name.
    follow_ups: int = 0
    # How many answers there were since a ping, or None if the conversation didn't have one.
    since_ping: int | None = None


class JoinService:
    """Decides when Gurt joins a chat without being pinged."""

    def __init__(
        self,
        sessions: Sessions,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        rng: random.Random | None = None,
    ) -> None:
        self._sessions = sessions
        self._now = now
        self._rng = rng or random.Random()
        # All by channel. Losing these in a restart at most makes Gurt join once more or less.
        self._talks: dict[int, Talk] = {}
        self._joined_at: dict[int, datetime] = {}
        # When Gurt last said something while online.
        self._active_at: dict[int, datetime] = {}
        # By server, when an admin's test ends.
        self._forced_until: dict[int, datetime] = {}
        # By server, the latest day and its windows, which never change once they're drawn.
        self._windows: dict[int, tuple[Window, Sequence[Window]]] = {}

    def force_online(self, server_id: int) -> datetime:
        """Bring Gurt online for a short test and return when it ends."""
        self._forced_until[server_id] = self._now() + FORCED_TIME
        return self._forced_until[server_id]

    def _is_forced(self, server_id: int) -> bool:
        until = self._forced_until.get(server_id)
        return until is not None and self._now() < until

    def hear(self, channel_id: int, person_id: int) -> None:
        """Keep track of the chats that Gurt is part of."""
        talk = self._talks.get(channel_id)
        if talk and person_id != talk.person_id:
            talk.others_spoke = True

    def is_talking(self, channel_id: int) -> bool:
        """Return whether Gurt just said something in a channel."""
        talk = self._talks.get(channel_id)
        return talk is not None and self._now() - talk.spoke_at <= RECENTLY

    async def note_reply(self, server_id: int, channel_id: int, person_id: int, cue: Cue) -> None:
        now = self._now()
        last = self._talks.get(channel_id)
        talk = Talk(now, person_id)
        if cue is Cue.PING:
            talk.since_ping = 0
        elif last and (cue is Cue.FOLLOW_UP or self.is_talking(channel_id)):
            talk.follow_ups = last.follow_ups + 1 if cue is Cue.FOLLOW_UP else 0
            talk.since_ping = None if last.since_ping is None else last.since_ping + 1
        self._talks[channel_id] = talk
        if cue is not Cue.PING:
            self._joined_at[channel_id] = now
        if await self._is_scheduled(server_id, channel_id):
            self._active_at[channel_id] = now

    async def should_join(
        self,
        *,
        server_id: int,
        channel_id: int,
        person_id: int,
        text: str,
        is_to_someone_else: bool,
        cue: Cue,
    ) -> bool:
        now = self._now()
        is_talking = self.is_talking(channel_id)
        if cue is Cue.NAME:
            chance = get_join_chance(
                text, spoke_recently=is_talking, is_to_someone_else=is_to_someone_else
            )
        elif is_talking and not is_to_someone_else:
            talk = self._talks[channel_id]
            chance = get_follow_up_chance(
                text,
                is_same_person=person_id == talk.person_id,
                others_spoke=talk.others_spoke,
                follow_ups=talk.follow_ups,
            )
        else:
            return False
        if not chance or mentions_self_harm(text):
            return False
        joined_at = self._joined_at.get(channel_id, now - DAY)
        # The break is between conversations. During a test, it would allow only one try.
        has_break = not is_talking and not self._is_forced(server_id)
        if has_break and now - joined_at < UNINVITED_BREAK:
            reason = "joined recently"
        elif not (self._is_kept_by_ping(channel_id) or await self.is_online(server_id, channel_id)):
            reason = "offline"
        else:
            async with self._sessions() as session:
                replies = await ChatRepo(session).list_call_times(server_id, after=now - DAY)
            # Saves the last replies for people who ping Gurt.
            chance *= SERVER_PACE.get_fullness(replies, now)
            reason = "joining" if self._rng.random() < chance else "not this time"
        logger.info(
            "Seen a %s: server=%s channel=%s chance=%.0f%%: %s",
            cue.value,
            server_id,
            channel_id,
            chance * 100,
            reason,
        )
        return reason == "joining"

    def _is_kept_by_ping(self, channel_id: int) -> bool:
        talk = self._talks.get(channel_id)
        return (
            talk is not None
            and self.is_talking(channel_id)
            and talk.since_ping is not None
            and talk.since_ping < MAX_OFFLINE_ANSWERS
        )

    async def is_online(self, server_id: int, channel_id: int) -> bool:
        return self._is_forced(server_id) or await self._is_scheduled(server_id, channel_id)

    async def is_online_anywhere(self, server_ids: Sequence[int]) -> bool:
        """Return whether Gurt is online in any of the servers, or still in a chat."""
        for server_id in server_ids:
            if self._is_forced(server_id) or await self._is_in_window(server_id):
                return True
        return any(map(self._is_staying, self._active_at))

    async def _is_scheduled(self, server_id: int, channel_id: int) -> bool:
        return await self._is_in_window(server_id) or self._is_staying(channel_id)

    async def get_leave_time(self, server_id: int, channel_id: int) -> datetime | None:
        """Return when Gurt leaves a channel where only a chat keeps it online."""
        if (
            self._is_forced(server_id)
            or await self._is_in_window(server_id)
            or not self._is_staying(channel_id)
        ):
            return None
        return min(self._active_at[channel_id] + STAY_TIME, get_day(self._now()).ends_at)

    def _is_staying(self, channel_id: int) -> bool:
        """Return whether Gurt is in a chat that it wouldn't just vanish from."""
        now = self._now()
        last = self._active_at.get(channel_id)
        # It still goes to bed on time.
        day = get_day(now)
        return last is not None and now - last < STAY_TIME and day.starts_at <= now < day.ends_at

    async def _is_in_window(self, server_id: int) -> bool:
        now = self._now()
        windows = await self.get_windows(server_id)
        return any(window.starts_at <= now < window.ends_at for window in windows)

    async def get_windows(self, server_id: int) -> Sequence[Window]:
        """Return when Gurt is online today, which is drawn the first time it's needed."""
        day = get_day(self._now())
        known = self._windows.get(server_id)
        if known and known[0] == day:
            return known[1]
        async with self._sessions() as session:
            times = await ChatRepo(session).list_online_times(server_id, after=day.starts_at)
        if not times:
            times = await self._draw(server_id, day)
        windows = [Window(time.starts_at, time.ends_at) for time in times]
        self._windows[server_id] = day, windows
        return windows

    async def _draw(self, server_id: int, day: Window) -> Sequence[ChatOnlineTime]:
        async with self._sessions.begin() as session:
            repo = ChatRepo(session)
            await repo.lock_server(server_id)
            # Someone else may have drawn them just before the lock.
            if times := await repo.list_online_times(server_id, after=day.starts_at):
                return times
            await repo.delete_online_times(server_id)
            drawn = [
                ChatOnlineTime(
                    server_id=server_id, starts_at=window.starts_at, ends_at=window.ends_at
                )
                for window in draw_windows(day, self._rng)
            ]
            repo.add_online_times(drawn)
        return drawn
