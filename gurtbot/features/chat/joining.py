import logging
import random
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta

from gurtbot.core.database import Sessions
from gurtbot.features.chat.filters import mentions_self_harm
from gurtbot.features.chat.models import ChatOnlineTime
from gurtbot.features.chat.pacing import DAY, SERVER_PACE
from gurtbot.features.chat.repo import ChatRepo
from gurtbot.features.chat.schedule import Window, draw_windows, get_day
from gurtbot.features.chat.scoring import get_join_chance

logger = logging.getLogger(__name__)

RECENTLY = timedelta(minutes=2)
UNINVITED_BREAK = timedelta(minutes=10)
# A chat without messages for this long is over.
QUIET_TIME = timedelta(minutes=10)
FORCED_TIME = timedelta(minutes=5)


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
        self._spoke_at: dict[int, datetime] = {}
        self._joined_at: dict[int, datetime] = {}
        # The latest message of each chat that Gurt took part in while online.
        self._active_at: dict[int, datetime] = {}
        # By server, when an admin's test ends.
        self._forced_until: dict[int, datetime] = {}

    def force_online(self, server_id: int) -> datetime:
        """Bring Gurt online for a short test and return when it ends."""
        self._forced_until[server_id] = self._now() + FORCED_TIME
        return self._forced_until[server_id]

    def _is_forced(self, server_id: int) -> bool:
        until = self._forced_until.get(server_id)
        return until is not None and self._now() < until

    def hear(self, channel_id: int) -> None:
        """Keep track of whether a chat that Gurt is part of is still going."""
        last = self._active_at.get(channel_id)
        if last is None:
            return
        if self._now() - last > QUIET_TIME:
            del self._active_at[channel_id]
        else:
            self._active_at[channel_id] = self._now()

    async def note_reply(self, server_id: int, channel_id: int, *, invited: bool) -> None:
        now = self._now()
        self._spoke_at[channel_id] = now
        if not invited:
            self._joined_at[channel_id] = now
        if await self._is_scheduled(server_id, channel_id):
            self._active_at[channel_id] = now

    async def should_join(
        self, *, server_id: int, channel_id: int, text: str, is_to_someone_else: bool
    ) -> bool:
        now = self._now()
        chance = get_join_chance(
            text,
            spoke_recently=now - self._spoke_at.get(channel_id, now - DAY) <= RECENTLY,
            is_to_someone_else=is_to_someone_else,
        )
        if not chance or mentions_self_harm(text):
            return False
        joined_at = self._joined_at.get(channel_id, now - DAY)
        # During a test, the break would allow only one try per channel.
        if now - joined_at < UNINVITED_BREAK and not self._is_forced(server_id):
            reason = "joined recently"
        elif not await self.is_online(server_id, channel_id):
            reason = "offline"
        else:
            async with self._sessions() as session:
                replies = await ChatRepo(session).list_call_times(server_id, after=now - DAY)
            # Saves the last replies for people who ping Gurt.
            chance *= SERVER_PACE.get_fullness(replies, now)
            reason = "joining" if self._rng.random() < chance else "not this time"
        logger.info(
            "Name seen: server=%s channel=%s chance=%.0f%%: %s",
            server_id,
            channel_id,
            chance * 100,
            reason,
        )
        return reason == "joining"

    async def is_online(self, server_id: int, channel_id: int) -> bool:
        return self._is_forced(server_id) or await self._is_scheduled(server_id, channel_id)

    async def _is_scheduled(self, server_id: int, channel_id: int) -> bool:
        now = self._now()
        if any(
            window.starts_at <= now < window.ends_at for window in await self.get_windows(server_id)
        ):
            return True
        # Gurt doesn't vanish in the middle of a chat, but still goes to bed on time.
        day = get_day(now)
        return channel_id in self._active_at and day.starts_at <= now < day.ends_at

    async def get_windows(self, server_id: int) -> Sequence[Window]:
        """Return when Gurt is online today, which is drawn the first time it's needed."""
        day = get_day(self._now())
        async with self._sessions() as session:
            times = await ChatRepo(session).list_online_times(server_id, after=day.starts_at)
        if not times:
            times = await self._draw(server_id, day)
        return [Window(time.starts_at, time.ends_at) for time in times]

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
