import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol, cast

import anthropic
from anthropic.types import Message, OutputConfigParam

logger = logging.getLogger(__name__)

MODEL = "claude-haiku-5-5"
# In billionths of a dollar per token.
INPUT_PRICE = 100
OUTPUT_PRICE = 500
# Replies are a few words, but thinking counts towards this too.
MAX_TOKENS = 1024
TIMEOUT_SECONDS = 20
# How long to stop asking after a refusal that won't fix itself, such as having no credit left.
PAUSE_SECONDS = 10 * 60

EMOJI = ("💀", "😭", "🙄", "🤨", "😐", "🗿", "🤡", "🫡", "👀", "👍", "👎", "🔥", "🥱", "🤝")

NO_EMOJI = "none"

_OUTPUT: OutputConfigParam = {
    "effort": "low",
    "format": {
        "type": "json_schema",
        "schema": {
            "type": "object",
            "properties": {
                "mood": {"type": "string", "enum": ["bit", "real"]},
                "say": {"type": "string"},
                "react": {"type": "string", "enum": [NO_EMOJI, *EMOJI]},
            },
            "required": ["mood", "say", "react"],
            "additionalProperties": False,
        },
    },
}


@dataclass(frozen=True)
class Answer:
    # In billionths of a dollar.
    cost: int
    is_real: bool = False
    text: str = ""
    emoji: str = ""


class Ai(Protocol):
    async def ask(self, instructions: str, chat: str) -> Answer | None:
        """Return the answer, or None if there is none because of a problem."""
        ...


class Haiku:
    def __init__(
        self, client: anthropic.AsyncAnthropic, now: Callable[[], float] = time.monotonic
    ) -> None:
        self._client = client
        self._now = now
        self._paused_until = 0.0

    async def close(self) -> None:
        await self._client.close()

    async def ask(self, instructions: str, chat: str) -> Answer | None:
        if self._now() < self._paused_until:
            return None
        try:
            response = await self._client.messages.create(
                model=MODEL,
                max_tokens=MAX_TOKENS,
                system=instructions,
                messages=[{"role": "user", "content": chat}],
                output_config=_OUTPUT,
            )
        except anthropic.RateLimitError as error:
            logger.warning("Anthropic's rate limit was reached: %s", error.message)
        except anthropic.APIStatusError as error:
            if error.status_code >= 500:
                logger.warning("Anthropic has a problem (%s)", error.status_code)
            else:
                self._paused_until = self._now() + PAUSE_SECONDS
                logger.error(
                    "Anthropic refused the request (%s), so chat pauses for %s minutes. "
                    "Check the API key and the credit: %s",
                    error.status_code,
                    PAUSE_SECONDS // 60,
                    error.message,
                )
        except anthropic.APIConnectionError as error:
            logger.warning("Could not reach Anthropic: %r", error)
        else:
            return _read(response)
        return None


def create_haiku(api_key: str) -> Haiku:
    return Haiku(anthropic.AsyncAnthropic(api_key=api_key, timeout=TIMEOUT_SECONDS, max_retries=1))


def _read(response: Message) -> Answer:
    usage = response.usage
    cost = usage.input_tokens * INPUT_PRICE + usage.output_tokens * OUTPUT_PRICE
    if response.stop_reason != "end_turn":
        logger.info("Haiku gave no usable answer: %s", response.stop_reason)
        return Answer(cost)
    text = next((block.text for block in reversed(response.content) if block.type == "text"), "")
    try:
        answer = cast(dict[str, str], json.loads(text))
        emoji = answer["react"].replace(NO_EMOJI, "")
        return Answer(cost, answer["mood"] == "real", answer["say"], emoji)
    except (ValueError, KeyError, TypeError, AttributeError):
        logger.warning("Haiku's answer didn't have the expected format")
        return Answer(cost)
