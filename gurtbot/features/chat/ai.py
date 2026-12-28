import json
import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, cast

import anthropic
from anthropic.types import Message, OutputConfigParam

logger = logging.getLogger(__name__)

MODEL = "claude-haiku-5-5"
# In billionths of a dollar per token.
INPUT_PRICE = 100
OUTPUT_PRICE = 500
# Replies are a few words, but thinking counts towards this too.
MAX_TOKENS = 1024
MAX_NOTES_TOKENS = 2048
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
                "remember": {"type": "string"},
            },
            "required": ["mood", "say", "react", "remember"],
            "additionalProperties": False,
        },
    },
}

_NOTES_OUTPUT: OutputConfigParam = {
    "effort": "low",
    "format": {
        "type": "json_schema",
        "schema": {
            "type": "object",
            "properties": {
                "serious": {"type": "boolean"},
                "notes": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "text": {"type": "string"},
                            "about": {"type": "array", "items": {"type": "string"}},
                            "replaces": {"type": "integer"},
                        },
                        "required": ["text", "about", "replaces"],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["serious", "notes"],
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
    # What someone asked Gurt to remember.
    remember: str = ""


@dataclass(frozen=True)
class Note:
    text: str
    about: Sequence[str] = ()
    # The number of the old note that this one takes the place of, or 0.
    replaces: int = 0


@dataclass(frozen=True)
class Notes:
    cost: int
    notes: Sequence[Note] = ()
    is_serious: bool = False


class NoteTaker(Protocol):
    async def take_notes(self, instructions: str, chat: str) -> Notes | None:
        """Return what's worth remembering, or None if there was a problem."""
        ...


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
        response = await self._request(instructions, chat, _OUTPUT, MAX_TOKENS)
        return _read(response) if response else None

    async def take_notes(self, instructions: str, chat: str) -> Notes | None:
        response = await self._request(instructions, chat, _NOTES_OUTPUT, MAX_NOTES_TOKENS)
        return _read_notes(response) if response else None

    async def _request(
        self, instructions: str, content: str, output: OutputConfigParam, max_tokens: int
    ) -> Message | None:
        if self._now() < self._paused_until:
            return None
        try:
            return await self._client.messages.create(
                model=MODEL,
                max_tokens=max_tokens,
                system=instructions,
                messages=[{"role": "user", "content": content}],
                output_config=output,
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
        return None


def create_haiku(api_key: str) -> Haiku:
    return Haiku(anthropic.AsyncAnthropic(api_key=api_key, timeout=TIMEOUT_SECONDS, max_retries=1))


def _read(response: Message) -> Answer:
    cost = _get_cost(response)
    answer = _read_json(response)
    try:
        emoji = answer["react"].replace(NO_EMOJI, "")
        return Answer(
            cost, answer["mood"] == "real", answer["say"], emoji, answer["remember"].strip()
        )
    except KeyError:
        return Answer(cost)


def _read_notes(response: Message) -> Notes:
    cost = _get_cost(response)
    answer = _read_json(response)
    try:
        notes = [Note(note["text"], note["about"], note["replaces"]) for note in answer["notes"]]
        return Notes(cost, notes, answer["serious"])
    except KeyError:
        return Notes(cost)


def _get_cost(response: Message) -> int:
    usage = response.usage
    return usage.input_tokens * INPUT_PRICE + usage.output_tokens * OUTPUT_PRICE


# Any: the API makes sure that the JSON has the requested format.
def _read_json(response: Message) -> dict[str, Any]:
    """Return the answer, or nothing if it's unusable."""
    if response.stop_reason != "end_turn":
        logger.info("Haiku gave no usable answer: %s", response.stop_reason)
        return {}
    text = next((block.text for block in reversed(response.content) if block.type == "text"), "")
    try:
        answer = json.loads(text)
    except ValueError:
        answer = None
    if not isinstance(answer, dict):
        logger.warning("Haiku's answer didn't have the expected format")
        return {}
    return cast(dict[str, Any], answer)
