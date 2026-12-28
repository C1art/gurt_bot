from datetime import UTC, datetime, timedelta

from gurtbot.features.chat.pacing import DAY, PERSON_PACE, SERVER_PACE, Pace

NOON = datetime(2026, 3, 12, 12, tzinfo=UTC)


def reply_when_possible(pace: Pace, *, hours: int) -> list[datetime]:
    """Ask every minute and return when there was a reply."""
    replies: list[datetime] = []
    for minute in range(hours * 60):
        now = NOON + timedelta(minutes=minute)
        if pace.allows([time for time in replies if time > now - DAY], now):
            replies.append(now)
    return replies


def test_burst_then_a_slow_refill() -> None:
    replies = reply_when_possible(PERSON_PACE, hours=6)

    assert replies[7] == NOON + timedelta(minutes=7)
    assert replies[8:11] == [NOON + timedelta(minutes=90 * n) for n in (1, 2, 3)]


def test_ready_replies_and_the_next_time_match_what_is_allowed() -> None:
    replies = reply_when_possible(PERSON_PACE, hours=30)

    for minute in range(0, 30 * 60, 7):
        now = NOON + timedelta(minutes=minute, seconds=30)
        known = [time for time in replies if now - DAY < time <= now]
        next_at = PERSON_PACE.get_next_time(known, now)
        # Everything that's ready can be used at once, and nothing more.
        ready = PERSON_PACE.count_ready(known, now)
        for _ in range(ready):
            assert PERSON_PACE.allows(known, now)
            known.append(now)
        assert not PERSON_PACE.allows(known, now)

        if ready:
            assert next_at == now
        else:
            assert next_at > now
            assert not PERSON_PACE.allows(known, next_at - timedelta(seconds=1))
            assert PERSON_PACE.allows(known, next_at)


def test_nonstop_use_lasts_most_of_the_day() -> None:
    by_person = reply_when_possible(PERSON_PACE, hours=22)
    by_server = reply_when_possible(SERVER_PACE, hours=22)

    assert len(by_person) == PERSON_PACE.daily
    assert len(by_server) == SERVER_PACE.daily
    assert min(by_person[-1], by_server[-1]) - NOON >= timedelta(hours=17)


def test_daily_number_starts_over_at_night() -> None:
    pace = Pace(burst=100, refill=timedelta(minutes=1), daily=2)
    replies = [NOON, NOON + timedelta(hours=1)]

    assert not pace.allows(replies, NOON + timedelta(hours=21, minutes=59))
    assert pace.allows(replies, NOON + timedelta(hours=22))
