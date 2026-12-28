from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from random import Random

# In Mountain Time. Between these, Gurt is never online.
CLOSES_AT = 3
OPENS_AT = 9
# Half of the hours in which Gurt can be online.
MINUTES_PER_DAY = 9 * 60
WINDOW_COUNTS = (6, 9)
WINDOW_MINUTES = (30, 120)
MIN_BREAK_MINUTES = 45


@dataclass(frozen=True)
class Window:
    starts_at: datetime
    ends_at: datetime


def get_day(now: datetime) -> Window:
    """Return the hours of the current day in which Gurt can be online.

    A day starts when the previous one closes, so at night this is the coming one.
    """
    day = (now - timedelta(hours=CLOSES_AT + 7)).date()
    if now >= _mountain_time(day + timedelta(days=1), CLOSES_AT):
        day += timedelta(days=1)
    return Window(_mountain_time(day, OPENS_AT), _mountain_time(day + timedelta(days=1), CLOSES_AT))


def draw_windows(day: Window, rng: Random) -> list[Window]:
    """Split a day's online time into random windows."""
    count = rng.randint(*WINDOW_COUNTS)
    lengths = _draw_lengths(count, rng)

    total = int((day.ends_at - day.starts_at).total_seconds() / 60)
    spare = total - MINUTES_PER_DAY - MIN_BREAK_MINUTES * (count - 1)
    # Each window is pushed back by a random part of the spare time.
    delays = sorted(rng.randint(0, spare) for _ in range(count))
    windows: list[Window] = []
    used = 0
    for length, delay in zip(lengths, delays, strict=True):
        starts_at = day.starts_at + timedelta(minutes=used + delay)
        windows.append(Window(starts_at, starts_at + timedelta(minutes=length)))
        used += length + MIN_BREAK_MINUTES
    return windows


def _draw_lengths(count: int, rng: Random) -> list[int]:
    shortest, longest = WINDOW_MINUTES
    while True:
        lengths = [rng.randint(shortest, longest) for _ in range(count - 1)]
        last = MINUTES_PER_DAY - sum(lengths)
        if shortest <= last <= longest:
            return [*lengths, last]


def _mountain_time(day: date, hour: int) -> datetime:
    # Windows has no time zone data for Python. The clocks change at 2, so this is exact from 3 on.
    march_sunday = _first_sunday(date(day.year, 3, 1)) + timedelta(days=7)
    november_sunday = _first_sunday(date(day.year, 11, 1))
    offset = 6 if march_sunday <= day < november_sunday else 7
    return datetime.combine(day, time(hour), UTC) + timedelta(hours=offset)


def _first_sunday(day: date) -> date:
    return day + timedelta(days=6 - day.weekday())
