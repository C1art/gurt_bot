"""Gives Gurt moods that change, because an AI left to itself always ends up in the same one."""

import random
import re
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta

# Long enough for one conversation to have one mood.
MOOD_TIME = timedelta(minutes=15)
# For personalities that don't list any. None of these should contradict one.
NEUTRAL_MOODS = ("cheerful", "excited", "curious", "sleepy", "dramatic", "confused")

_MOODS_LINE = re.compile(r"^[ \t]*moods?[ \t]*:(.*)$", re.IGNORECASE | re.MULTILINE)


def split_moods(personality: str) -> tuple[str, Sequence[str]]:
    """Return a personality without its line of moods, and the moods to choose from."""
    line = _MOODS_LINE.search(personality)
    if line is None:
        return personality, NEUTRAL_MOODS
    moods = [mood.strip(" \t\r.") for mood in line[1].split(",")]
    text = personality[: line.start()] + personality[line.end() :]
    return text.strip(), [mood for mood in moods if mood and mood.lower() != "none"]


class MoodPicker:
    def __init__(self, now: Callable[[], datetime], rng: random.Random | None = None) -> None:
        self._now = now
        self._rng = rng or random.Random()
        # By channel, the mood and since when. A restart at most changes it early.
        self._moods: dict[int, tuple[str, datetime]] = {}

    def pick(self, channel_id: int, moods: Sequence[str]) -> str | None:
        """Return the channel's mood, which is a different one after a while."""
        if not moods:
            return None
        now = self._now()
        last, since = self._moods.get(channel_id, (None, now))
        if last in moods and now - since < MOOD_TIME:
            return last
        mood = self._rng.choice([mood for mood in moods if mood != last] or moods)
        self._moods[channel_id] = mood, now
        return mood
