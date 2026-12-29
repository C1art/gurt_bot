"""Spots what Gurt keeps saying, because an AI likes to copy its own messages."""

import re
from collections.abc import Sequence

# How many earlier messages may have a word before it counts as repeated.
MAX_USES = 1
# Longer runs of words count as repeated right away, even if each word is common.
PHRASE_LENGTH = 3

# Without apostrophes. Nobody notices when these are repeated.
_COMMON_WORDS = frozenset(
    """
    a about after again all also always am an and any anyone anything are arent around as at back
    be because been before being but by can cant come could couldnt did didnt do does doesnt doing
    done dont down even ever every everyone everything for from get gets getting go goes going gone
    gonna good got gotta had has hasnt have havent he her here hers him his how i id if ill im in
    into is isnt it its ive just keep know knew last less let lets like look make made many maybe
    me mean might mine more most much my need never new next no not nothing now of off oh ok okay
    on once one only or other our out over people put really right said same say saying says see
    seen she should shouldnt since so some someone something still sure take tell than that thats
    the their them then there theres these they theyre thing things think this those though time to
    too two up us use very wait want wants was wasnt way we well went were werent what whatever
    whats when where which while who whos why will with without wont would wouldnt yet you youd
    youll your youre yours youve
    """.split()
)


def find_repeats(reply: str, own: Sequence[str], others: Sequence[str]) -> list[str]:
    """Return the words and phrases that Gurt said before and uses again in a reply.

    Leaves out what other people say just as much, because that's the topic.
    """
    words = _split(reply)
    own_words, other_words = [_split(text) for text in own], [_split(text) for text in others]

    def is_repeated(run: list[str], max_uses: int) -> bool:
        uses = sum(_contains(said, run) for said in own_words)
        return uses > max_uses and uses > sum(_contains(said, run) for said in other_words)

    runs = [words[start : start + PHRASE_LENGTH] for start in range(len(words) - PHRASE_LENGTH + 1)]
    repeats = [" ".join(run) for run in runs if is_repeated(run, 0)]
    repeats += [
        word
        for word in words
        if word not in _COMMON_WORDS and not word.isdigit() and is_repeated([word], MAX_USES)
    ]
    return list(dict.fromkeys(repeats))


def _split(text: str) -> list[str]:
    return re.findall(r"\w+", re.sub(r"['’]", "", text.lower()))


def _contains(words: list[str], run: list[str]) -> bool:
    return any(words[start : start + len(run)] == run for start in range(len(words)))
