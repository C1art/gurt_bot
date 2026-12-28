from datetime import UTC, datetime, timedelta
from itertools import pairwise
from random import Random

import pytest

from gurtbot.features.chat.schedule import Window, draw_windows, get_day


def utc(month: int, day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, month, day, hour, minute, tzinfo=UTC)


@pytest.mark.parametrize(
    ("now", "opens", "closes"),
    [
        # Winter: 9:00 is 16:00 UTC and 3:00 is 10:00 UTC.
        (utc(1, 10, 9, 59), utc(1, 9, 16), utc(1, 10, 10)),
        (utc(1, 10, 10), utc(1, 10, 16), utc(1, 11, 10)),
        (utc(1, 10, 23), utc(1, 10, 16), utc(1, 11, 10)),
        # Summer: both are an hour earlier in UTC.
        (utc(7, 10, 8, 59), utc(7, 9, 15), utc(7, 10, 9)),
        (utc(7, 10, 9), utc(7, 10, 15), utc(7, 11, 9)),
        # The clocks change on March 8 and November 1.
        (utc(3, 8, 8), utc(3, 7, 16), utc(3, 8, 9)),
        (utc(3, 8, 9), utc(3, 8, 15), utc(3, 9, 9)),
        (utc(11, 1, 9, 30), utc(10, 31, 15), utc(11, 1, 10)),
        (utc(11, 1, 10), utc(11, 1, 16), utc(11, 2, 10)),
    ],
)
def test_day_runs_from_9_to_3_in_mountain_time(
    now: datetime, opens: datetime, closes: datetime
) -> None:
    assert get_day(now) == Window(opens, closes)


@pytest.mark.parametrize("now", [utc(1, 10, 20), utc(3, 7, 20), utc(10, 31, 20)])
def test_windows_add_up_to_nine_hours_with_breaks_between(now: datetime) -> None:
    day = get_day(now)
    counts: set[int] = set()
    for seed in range(300):
        windows = draw_windows(day, Random(seed))
        lengths = [window.ends_at - window.starts_at for window in windows]
        counts.add(len(windows))

        assert sum(lengths, timedelta()) == timedelta(hours=9)
        assert min(lengths) >= timedelta(minutes=30)
        assert max(lengths) <= timedelta(minutes=120)
        assert windows[0].starts_at >= day.starts_at
        assert windows[-1].ends_at <= day.ends_at
        for earlier, later in pairwise(windows):
            assert later.starts_at - earlier.ends_at >= timedelta(minutes=45)
    assert counts == {6, 7, 8, 9}
