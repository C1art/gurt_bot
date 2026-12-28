import re

_NAME = r"(?<!\w)gurt(bot)?(?!\w)"
_CONTAINS_NAME = re.compile(_NAME, re.IGNORECASE)
_STARTS_WITH_NAME = re.compile(
    rf"^\W*((hey+|hi+|hello|yo+|oi+|ok|okay|so|bro|dude)\W+)?{_NAME}", re.IGNORECASE
)
_ENDS_WITH_NAME = re.compile(rf"{_NAME}\W*$", re.IGNORECASE)
_ONLY_GREETING = re.compile(rf"\W*yo+\W*{_NAME}\W*", re.IGNORECASE)
# People often leave out the question mark.
_ASKS = re.compile(
    rf"""^\W*(
        (who|what|whats|when|where|why|how|which|you|u)\b
        # "is gurt up" asks something, but "gurt is up" doesn't.
        | (is|are|am|do|does|did|can|could|will|would|should|have|has)\s+
          ((you|u|we|i|it|they|this|that)\b | {_NAME})
    )""",
    re.IGNORECASE | re.VERBOSE,
)


def has_name(text: str) -> bool:
    return _CONTAINS_NAME.search(text) is not None


def get_join_chance(text: str, *, spoke_recently: bool, is_to_someone_else: bool) -> float:
    """Estimate from 0 to 1 how likely it is that a message with Gurt's name is meant for Gurt."""
    # A bare "yo gurt" already gets a reply from another feature.
    if not has_name(text) or _ONLY_GREETING.fullmatch(text):
        return 0
    points = 15
    if "?" in text or _ASKS.search(_STARTS_WITH_NAME.sub("", text)):
        points += 35
    if _STARTS_WITH_NAME.search(text) or _ENDS_WITH_NAME.search(text):
        points += 30
    if spoke_recently:
        points += 25
    if is_to_someone_else:
        points -= 30
    return min(max(points, 5), 90) / 100
