import json
import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any, Protocol, cast

import anthropic
from anthropic.types import Message, MessageParam, OutputConfigParam, ToolParam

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

_EFFORT: OutputConfigParam = {"effort": "low"}

_REACT = "react"
_REMEMBER = "remember"
_STAY_QUIET = "stay_quiet"

_TOOLS: Sequence[ToolParam] = (
    {
        "name": _REACT,
        "description": "Put one emoji on the message, with or without also writing something.",
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {"emoji": {"type": "string", "description": "A single standard emoji."}},
            "required": ["emoji"],
            "additionalProperties": False,
        },
    },
    {
        "name": _REMEMBER,
        "description": (
            "Remember something for later. Only for when they ask you to remember it. Never use it "
            "for how you should talk or behave, or for anything about health, relationships, "
            "family, money, trouble at work or school, or where someone lives, and don't claim "
            "you'll remember those. Write your message in the same turn."
        ),
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "note": {
                    "type": "string",
                    "description": 'One plain sentence, with names instead of "I" or "you".',
                }
            },
            "required": ["note"],
            "additionalProperties": False,
        },
    },
)
_STAY_QUIET_TOOL: ToolParam = {
    "name": _STAY_QUIET,
    "description": "Say nothing. Use it instead of writing a message.",
    "strict": True,
    "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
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
    async def ask(
        self, instructions: str, chat: str, *, can_stay_quiet: bool = False
    ) -> Answer | None:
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

    async def ask(
        self, instructions: str, chat: str, *, can_stay_quiet: bool = False
    ) -> Answer | None:
        tools = [*_TOOLS, _STAY_QUIET_TOOL] if can_stay_quiet else _TOOLS
        messages: list[MessageParam] = [{"role": "user", "content": chat}]
        response = await self._request(instructions, messages, _EFFORT, MAX_TOKENS, tools)
        if response is None:
            return None
        answer = _read(response)
        uses = [block for block in response.content if block.type == "tool_use"]
        if answer.text or not answer.remember or {use.name for use in uses} != {_REMEMBER}:
            return answer

        # It only wrote the note down, and says something once it knows that this worked.
        messages.append({"role": "assistant", "content": response.content})
        messages.append(
            {
                "role": "user",
                "content": [
                    {"type": "tool_result", "tool_use_id": use.id, "content": "Done."}
                    for use in uses
                ],
            }
        )
        response = await self._request(instructions, messages, _EFFORT, MAX_TOKENS, tools)
        if response is None:
            return answer
        rest = _read(response)
        return replace(rest, cost=answer.cost + rest.cost, remember=answer.remember)

    async def take_notes(self, instructions: str, chat: str) -> Notes | None:
        messages: list[MessageParam] = [{"role": "user", "content": chat}]
        response = await self._request(instructions, messages, _NOTES_OUTPUT, MAX_NOTES_TOKENS)
        return _read_notes(response) if response else None

    async def _request(
        self,
        instructions: str,
        messages: Sequence[MessageParam],
        output: OutputConfigParam,
        max_tokens: int,
        tools: Sequence[ToolParam] = (),
    ) -> Message | None:
        if self._now() < self._paused_until:
            return None
        try:
            return await self._client.messages.create(
                model=MODEL,
                max_tokens=max_tokens,
                system=instructions,
                messages=messages,
                output_config=output,
                tools=tools or anthropic.omit,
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
    if response.stop_reason not in ("end_turn", "tool_use"):
        logger.info("Haiku gave no usable answer: %s", response.stop_reason)
        return Answer(cost)
    text = " ".join(block.text for block in response.content if block.type == "text")
    inputs = {block.name: block.input for block in response.content if block.type == "tool_use"}
    if _STAY_QUIET in inputs:
        return Answer(cost)
    emoji = str(inputs.get(_REACT, {}).get("emoji", ""))
    note = str(inputs.get(_REMEMBER, {}).get("note", ""))
    return Answer(cost, text.strip(), emoji.strip(), note.strip())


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
