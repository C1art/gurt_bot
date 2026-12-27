import random
import re
import time
from collections.abc import Callable
from dataclasses import dataclass

COOLDOWN_SECONDS = 10


@dataclass(frozen=True)
class Trigger:
    pattern: re.Pattern[str]
    make_reply: Callable[[], str]


def _yo() -> str:
    return "Y" + "o" * random.randint(3, 12)


TRIGGERS = (
    # "yo gurt" and "yogurt" anywhere, however they are stretched, spaced or punctuated.
    # It must start a word, so "mayo gurt" doesn't count.
    Trigger(re.compile(r"(?<![^\W_])y+o+[\W_]*gh?u+r+t", re.IGNORECASE), _yo),
)


class ReplyService:
    def __init__(self, now: Callable[[], float] = time.monotonic) -> None:
        self._now = now
        self._last_reply_at: dict[int, float] = {}

    def get_reply(self, channel_id: int, text: str) -> str | None:
        """Return the reply to a message, or None if it has none or the channel just got one."""
        trigger = next((trigger for trigger in TRIGGERS if trigger.pattern.search(text)), None)
        if trigger is None:
            return None

        now = self._now()
        last_reply_at = self._last_reply_at.get(channel_id)
        if last_reply_at is not None and now - last_reply_at < COOLDOWN_SECONDS:
            return None
        self._last_reply_at[channel_id] = now
        return trigger.make_reply()
