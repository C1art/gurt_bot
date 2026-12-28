import re

# Only phrases that are rarely part of a joke: messages with them are never sent to the AI.
# Anything less clear, such as "kms", is left to its judgment.
_SERIOUS = re.compile(
    r"""\b(
        passed\ away | hospice | chemo(therapy)? | miscarriage | stillborn
        | (to|at|for|after)\ (the|a|his|her|their)\ funeral
        | in\ the\ (hospital|icu)
        | (has|have|got|diagnosed\ with)\ cancer
        | (mom|mum|dad|mother|father|brother|sister|son|daughter|wife|husband|cousin|aunt|uncle
          |gran|grandma|grandpa|grandmother|grandfather|nana|dog|cat)\ (just\ |has\ )?died
        | put\ (him|her|them|(my|our|the)\ (dog|cat|pet))\ (down|to\ sleep)
    )\b""",
    re.IGNORECASE | re.VERBOSE,
)

_SELF_HARM = re.compile(
    r"""\b(
        k+m+s+ | k+y+s+ | suicid\w* | self[\s-]?harm\w* | unaliv\w*
        | (kill|hang|shoot|off|neck|cut|hurt|harm|drown|end)\w*\s+\w*sel(f|ves)
        | end(ing)?\s+it\s+all | ending\s+it | end(ing)?\s+(your|my|their)(\s+own)?\s+life
        | jump(ing)?\s+(off|in\s+front\s+of) | slit\w*\s+(your|my|their)
    )\b""",
    re.IGNORECASE | re.VERBOSE,
)


def is_clearly_serious(text: str) -> bool:
    return _SERIOUS.search(" ".join(text.split())) is not None


def mentions_self_harm(text: str) -> bool:
    return _SELF_HARM.search(text) is not None
