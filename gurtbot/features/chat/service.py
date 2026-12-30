import logging
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from gurtbot.features.chat.ai import Ai
from gurtbot.features.chat.repetition import find_repeats

logger = logging.getLogger(__name__)

# How much the chat shows of a message that someone replied to.
MAX_QUOTE_LENGTH = 100


@dataclass(frozen=True)
class ChatMessage:
    name: str
    text: str
    is_gurt: bool = False
    replied_to: "ChatMessage | None" = None


class ChatService:
    def __init__(
        self,
        ai: Ai,
        # In the time zone of the computer that the bot runs on.
        now: Callable[[], datetime] = lambda: datetime.now(UTC).astimezone(),
    ) -> None:
        self._ai = ai
        self._now = now

    async def respond(self, history: Sequence[ChatMessage], message: ChatMessage) -> str | None:
        """Return the reply to a message, given the chat before it, oldest first."""
        prompt = build_prompt(history, message, self._now())
        reply = await self._ai.ask(prompt)
        if reply is None:
            return None
        reply = _leave_out_name(reply)
        repeats = find_repeats(
            reply,
            own=[said.text for said in history if said.is_gurt],
            others=[said.text for said in (*history, message) if not said.is_gurt],
        )
        if not repeats:
            return reply
        logger.info("Asking again, because the reply repeats: %s", ", ".join(repeats))
        rewrite = await self._ai.ask(f"{prompt}\n\n{_describe_repeats(reply, repeats)}")
        return _find_message(rewrite or "") or reply


def build_prompt(history: Sequence[ChatMessage], message: ChatMessage, now: datetime) -> str:
    # Without the time, because the AI brought it up in most replies.
    parts = [f"Today is {now:%A, %B %d, %Y}, in case it comes up.", ""]
    if history:
        lines = [
            _format(said, before, MAX_QUOTE_LENGTH)
            for before, said in zip([None, *history], history, strict=False)
        ]
        parts += ["The chat so far:", *lines, ""]
    # The whole quote, because it may be too old to be in the chat.
    last = _format(message, history[-1] if history else None)
    return "\n".join([*parts, "Reply to this message:", last])


def _format(message: ChatMessage, before: ChatMessage | None, max_quote: int | None = None) -> str:
    quoted = message.replied_to
    # A reply to the message right above it is clear without a quote.
    if quoted is None or (before and (quoted.name, quoted.text) == (before.name, before.text)):
        return f"{message.name}: {message.text}"
    text = quoted.text
    if max_quote is not None and len(text) > max_quote:
        text = f"{text[:max_quote]}..."
    # Without text, it was only an image, for example.
    quote = f'{quoted.name}: "{text}"' if text else quoted.name
    return f"{message.name} (replying to {quote}): {message.text}"


def _describe_repeats(reply: str, repeats: Sequence[str]) -> str:
    # Code can't tell a habit from what the chat is about, but the AI can.
    listed = ", ".join(f'"{repeat}"' for repeat in repeats)
    return (
        f"You were about to write: {reply}\n"
        f"You already used this in earlier messages: {listed}. Whatever is just a habit of yours, "
        "such as a filler word or a stock phrase, leave out or say differently. Whatever is needed "
        "to talk about the topic can stay. Write the new message as <message>...</message>."
    )


def _find_message(rewrite: str) -> str:
    """Return only the message, because the AI sometimes writes its thoughts around it."""
    found: list[str] = re.findall(r"<message>((?:(?!<message>).)*)</message>", rewrite, re.DOTALL)
    return _leave_out_name(found[-1]) if found else ""


def _leave_out_name(reply: str) -> str:
    # Sometimes the AI copies how the chat shows who said what.
    return re.sub(r"^Gurt(?: \(replying to .*?\))?:", "", reply.strip()).strip()
