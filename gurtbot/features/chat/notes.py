import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

from gurtbot.features.chat.filters import mentions_self_harm
from gurtbot.features.chat.prompt import ChatMessage, format_message, shorten
from gurtbot.features.chat.recall import Memory

# How long a chat must be quiet before notes are written about it.
QUIET_TIME = timedelta(minutes=10)
# How much of the chat before Gurt's first message is read as well.
LEAD_TIME = timedelta(minutes=5)
# When to stop waiting for a chat to go quiet. Longer ones wouldn't fit in a request.
MAX_VISIT_TIME = timedelta(minutes=45)

MAX_NOTES = 3
MAX_NOTE_LENGTH = 200
MAX_MESSAGE_LENGTH = 300
MAX_CHAT_LENGTH = 6000
# Shorter chats rarely have anything worth paying for.
MIN_MESSAGES = 4

NOTE_INSTRUCTIONS = (Path(__file__).parent / "notes.txt").read_text(encoding="utf-8").strip()

# The AI is told to leave these out. This catches what it lets through, at the cost of some
# harmless notes.
_PRIVATE = re.compile(
    r"""\b(
        sick | illness | disease | cancer | diabet\w* | asthma | surgery | hospital | doctor
        | injur\w* | pregnan\w* | diagnos\w* | medicat\w* | medicine | meds | pills
        | adhd | autis\w*
        | depress\w* | anxi\w* | therap\w* | mental\w* | lonely | trauma\w* | addict\w* | rehab
        | funeral | died | death
        | boyfriend | girlfriend | bf | gf | ex | dating | crush | break-?up | broke\ up | divorc\w*
        | married | husband | wife | fianc\w+
        | mom | mum | dad | mother | father | parents? | brother | sister | siblings?
        | son | daughter
        | grand(ma|pa|mother|father|parents?) | uncle | aunt | cousins?
        | salary | debts? | rent | loans? | mortgage | paycheck | wages? | money
        | jobs? | unemployed | fired | laid\ off | coworkers?
        | address | phone\ number | password
    )\b""",
    re.IGNORECASE | re.VERBOSE,
)


@dataclass(frozen=True)
class Transcript:
    text: str
    # The people in it by their names, which are unique here.
    people: dict[str, int]


def cut_visit(messages: Sequence[ChatMessage]) -> list[ChatMessage]:
    """Keep only the chat that Gurt visited, which is until it went quiet."""
    chat: list[ChatMessage] = []
    last = messages[0].sent_at if messages else None
    for message in messages:
        # Happens if the bot was off for a while.
        if last and message.sent_at - last > QUIET_TIME:
            break
        chat.append(message)
        last = message.sent_at
    return chat


def is_private(text: str) -> bool:
    return _PRIVATE.search(text) is not None or mentions_self_harm(text)


def build_transcript(messages: Sequence[ChatMessage], gurt_id: int) -> Transcript | None:
    """Return the end of a chat, oldest first, or None if there's too little to note."""
    names: dict[int, str] = {}
    lines: list[str] = []
    space = MAX_CHAT_LENGTH
    for message in reversed(messages):
        if message.author_id not in names:
            name, number = message.name, 1
            while name in names.values():
                number += 1
                name = f"{message.name} ({number})"
            names[message.author_id] = name
        line = format_message(shorten(message, MAX_MESSAGE_LENGTH), names[message.author_id])
        space -= len(line) + 1
        if space < 0:
            break
        lines.append(line)
    if len(lines) < MIN_MESSAGES:
        return None
    people = {name: person_id for person_id, name in names.items() if person_id != gurt_id}
    return Transcript("\n".join(lines[::-1]), people)


def format_note_request(transcript: Transcript, old: Sequence[Memory]) -> str:
    names = {person_id: name for name, person_id in transcript.people.items()}
    old_lines = [f"{memory.id}: {memory.describe(names)}" for memory in old] or ["none"]
    return "\n".join(["Old notes:", *old_lines, "", "The chat:", transcript.text])


def find_people(text: str, about: Sequence[str], people: dict[str, int]) -> dict[int, str]:
    """Return whom a note is about, including anyone it only names."""
    return {
        person_id: name
        for name, person_id in people.items()
        if name in about or _name_pattern(name).search(text)
    }


def link_names(text: str, people: dict[int, str]) -> str:
    """Replace names with mentions, so that a note survives people changing their names."""
    # Longest first, because one name can be part of another.
    for person_id, name in sorted(people.items(), key=lambda item: -len(item[1])):
        text = _name_pattern(name).sub(f"<@{person_id}>", text)
    return text


def _name_pattern(name: str) -> re.Pattern[str]:
    return re.compile(rf"(?<!\w){re.escape(name)}(?!\w)")
