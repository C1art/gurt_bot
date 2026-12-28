from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path

from gurtbot.features.chat.scoring import Cue

MAX_TARGET_LENGTH = 600
MAX_MESSAGE_LENGTH = 300
MAX_CHAT_LENGTH = 2500
# Whatever was said before a silence this long was probably another conversation.
SILENCE = timedelta(minutes=30)
NOTABLE_BREAK = timedelta(minutes=5)

_FOLDER = Path(__file__).parent
DEFAULT_PERSONALITY = (_FOLDER / "personality.txt").read_text(encoding="utf-8").strip()
_RULES = (_FOLDER / "rules.txt").read_text(encoding="utf-8").strip()

_HINTS = {
    Cue.PING: "",
    Cue.NAME: (
        "\n\nThis time nobody pinged you: the message only has your name in it. If they're talking "
        "to you, or it's a jab at you, answer as usual. If they only mention you in passing, say "
        "nothing."
    ),
    Cue.FOLLOW_UP: (
        "\n\nThis time nobody pinged you or said your name, but you were just part of this chat. "
        "If the message carries on with you, answer as usual. If it's meant for someone else, or "
        "there's nothing left to say, say nothing."
    ),
}


@dataclass(frozen=True)
class ChatMessage:
    id: int
    author_id: int
    name: str
    text: str
    sent_at: datetime
    reply_to: str | None = None
    is_gurt: bool = False


@dataclass(frozen=True)
class Chat:
    """The part of a conversation that the AI gets to see, oldest messages first."""

    target: ChatMessage
    recent: Sequence[ChatMessage]
    # What the target replies to, if that was too long ago to be in the recent messages.
    earlier: Sequence[ChatMessage] = ()

    @property
    def messages(self) -> Sequence[ChatMessage]:
        return [*self.earlier, *self.recent]


def build_instructions(personality: str, cue: Cue = Cue.PING, mood: str | None = None) -> str:
    instructions = _RULES.replace("{personality}", personality)
    if mood:
        instructions += (
            f"\n\nYour mood right now: {mood}. Let it show in how you react, in the way that "
            "someone with this personality would."
        )
    return instructions + _HINTS[cue]


def select_chat(
    messages: Sequence[ChatMessage], target_id: int, earlier: Sequence[ChatMessage] = ()
) -> Chat | None:
    """Pick what fits around the message to answer, or return None if that message is missing."""
    target = next((message for message in messages if message.id == target_id), None)
    if target is None:
        return None
    target = shorten(target, MAX_TARGET_LENGTH)
    space = MAX_CHAT_LENGTH - _length(target)

    kept_earlier: list[ChatMessage] = []
    for message in earlier:
        short = shorten(message, MAX_MESSAGE_LENGTH)
        if _length(short) <= space:
            space -= _length(short)
            kept_earlier.append(short)

    recent: list[ChatMessage] = []
    next_sent_at = messages[-1].sent_at
    for message in reversed(messages):
        if message.id == target_id:
            recent.append(target)
        elif next_sent_at - message.sent_at > SILENCE:
            break
        else:
            short = shorten(message, MAX_MESSAGE_LENGTH)
            # Once one doesn't fit, only the target is still added, so that there are no gaps.
            space = space - _length(short) if _length(short) <= space else 0
            if space:
                recent.append(short)
        next_sent_at = message.sent_at
    recent_ids = {message.id for message in recent}
    kept_earlier = [message for message in kept_earlier if message.id not in recent_ids]
    return Chat(target, recent[::-1], kept_earlier)


def format_chat(chat: Chat) -> str:
    parts: list[str] = []
    if chat.earlier:
        parts += ["Earlier:", *map(format_message, chat.earlier), "", "Now:"]
    previous: datetime | None = None
    for message in chat.recent:
        if previous and message.sent_at - previous >= NOTABLE_BREAK:
            minutes = round((message.sent_at - previous).total_seconds() / 60)
            parts.append(f"({minutes} minutes later)")
        parts.append(format_message(message))
        previous = message.sent_at
    parts += ["", f"Answer this message: {format_message(chat.target)}"]
    return "\n".join(parts)


def format_message(message: ChatMessage, name: str | None = None) -> str:
    name = _one_line(name or message.name)
    if message.reply_to:
        name += f" (to {_one_line(message.reply_to)})"
    return f"{name}: {message.text}"


def _length(message: ChatMessage) -> int:
    return len(format_message(message)) + 1


def shorten(message: ChatMessage, length: int) -> ChatMessage:
    # On one line, so nobody can fake messages from other people.
    text = _one_line(message.text)
    if len(text) > length:
        text = f"{text[: length - 1].rstrip()}…"
    return replace(message, text=text)


def _one_line(text: str) -> str:
    return " ".join(text.split())
