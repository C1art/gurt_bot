from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, time, timedelta

DAY = timedelta(days=1)
MONTH = timedelta(days=30)
# For all servers together, in billionths of a dollar.
MONTHLY_BUDGET = 2_000_000_000
# When the daily numbers start over. It's the middle of the night all over North America.
RESET_TIME = time(10)


@dataclass(frozen=True)
class Pace:
    """An allowance that is used up by a burst of replies and then refills slowly."""

    burst: int
    refill: timedelta
    daily: int

    def allows(self, replies: Sequence[datetime], now: datetime) -> bool:
        """Return whether there can be another reply, given those since a day ago, oldest first."""
        return self.count_ready(replies, now) > 0

    def count_ready(self, replies: Sequence[datetime], now: datetime) -> int:
        """Return how many replies there can be right away."""
        in_burst = (self.refill * self.burst - self._get_recovery(replies, now)) // self.refill
        return max(min(in_burst, self.daily - count_today(replies, now)), 0)

    def get_next_time(self, replies: Sequence[datetime], now: datetime) -> datetime:
        """Return when there can be another reply, which is now if there's one ready."""
        wait = self._get_recovery(replies, now) - self.refill * (self.burst - 1)
        refilled_at = now + max(wait, timedelta())
        if count_today(replies, now) < self.daily:
            return refilled_at
        return max(refilled_at, get_next_reset(now))

    def get_fullness(self, replies: Sequence[datetime], now: datetime) -> float:
        """Return how much of the burst is left, from 0 to 1."""
        return 1 - self._get_recovery(replies, now) / (self.refill * self.burst)

    def _get_recovery(self, replies: Sequence[datetime], now: datetime) -> timedelta:
        """Return how long it takes until the whole burst is available again."""
        recovery = timedelta()
        last = replies[0] if replies else now
        for replied_at in replies:
            recovery = max(recovery - (replied_at - last), timedelta()) + self.refill
            last = replied_at
        return max(recovery - (now - last), timedelta())


def count_today(replies: Sequence[datetime], now: datetime) -> int:
    reset_at = get_next_reset(now) - DAY
    return sum(replied_at >= reset_at for replied_at in replies)


def get_next_reset(now: datetime) -> datetime:
    """Return when the daily numbers start over."""
    reset_at = datetime.combine(now.date(), RESET_TIME, now.tzinfo)
    return reset_at if reset_at > now else reset_at + DAY


# Someone who never stops can keep going for 18 hours before reaching the daily number.
PERSON_PACE = Pace(burst=8, refill=timedelta(minutes=90), daily=20)
SERVER_PACE = Pace(burst=25, refill=timedelta(minutes=15), daily=100)
