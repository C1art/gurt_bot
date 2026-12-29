"""Keeps Gurt from getting stuck on a topic, because an AI likes to copy its own messages."""

import logging
from collections import Counter
from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime

from gurtbot.features.chat.ai import Ai, Answer
from gurtbot.features.chat.prompt import ChatMessage
from gurtbot.features.chat.recall import get_words

logger = logging.getLogger(__name__)

CHECKED_REPLIES = 10
MAX_USES = 2


def hide_old_replies(
    messages: Sequence[ChatMessage], since: datetime | None = None
) -> list[ChatMessage]:
    """Leave out Gurt's messages except for the latest, and that one too if it's before since."""
    latest = next((message for message in reversed(messages) if message.is_gurt), None)
    if latest and since and latest.sent_at < since:
        latest = None
    return [message for message in messages if not message.is_gurt or message is latest]


def find_worn_out_words(messages: Sequence[ChatMessage]) -> set[str]:
    """Return the words that Gurt used in several of its latest messages."""
    replies = [message.text for message in messages if message.is_gurt][-CHECKED_REPLIES:]
    counts = Counter(word for reply in replies for word in get_words(reply))
    names = {word for message in messages for word in get_words(message.name)}
    return {word for word, uses in counts.items() if uses >= MAX_USES} - names


async def ask_without_repeating(
    ai: Ai, instructions: str, chat: str, worn_out: set[str], *, can_stay_quiet: bool = False
) -> Answer | None:
    """Ask for an answer, and once more if it uses a word that's worn out."""
    answer = await ai.ask(instructions, chat, can_stay_quiet=can_stay_quiet)
    repeated = worn_out & get_words(answer.text) if answer else set[str]()
    if answer is None or not repeated:
        return answer
    words = ", ".join(sorted(repeated))
    logger.info("Asking again, because the reply repeats: %s", words)
    second = await ai.ask(
        instructions,
        f"{chat}\n\nYou've already said this too often: {words}. Leave it and anything like it "
        "out, and don't mention that you do.",
        can_stay_quiet=can_stay_quiet,
    )
    if second is None:
        return answer
    return replace(
        second, cost=answer.cost + second.cost, remember=second.remember or answer.remember
    )
