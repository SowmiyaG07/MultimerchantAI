"""
Read a percentage filter ("20% off", "at least 30%") from the user's
message. Used only when the Supervisor LLM selected the offer agent
but did not fill min_percent / max_percent itself.

Returns (min_percent, max_percent); either can be None.
"""
import re

# "20%", "20 %", "20 percent", "20pct"; not part of a longer number.
_PERCENT = r"(?<![\d.])(\d{1,3}(?:\.\d+)?)\s*(?:%|percent\b|pct\b)"

_AT_LEAST = r"(?:at\s+least|over|more\s+than|above|minimum(?:\s+of)?|min|\d*\s*or\s+more)"
_AT_MOST = r"(?:up\s+to|under|less\s+than|below|at\s+most|maximum(?:\s+of)?|max)"


def _value(text: str) -> float | None:
    number = float(text)
    if 0 < number <= 100:
        return int(number) if number.is_integer() else number
    return None


def percent_bounds_from_message(message: str | None) -> tuple[float | None, float | None]:
    if not message:
        return None, None
    text = message.lower()

    # "between 10 and 20%" / "10-20%" / "10 to 20 percent"
    match = re.search(
        r"(\d{1,3})\s*%?\s*(?:-|to|and)\s*" + _PERCENT, text
    )
    if match:
        low, high = _value(match.group(1)), _value(match.group(2))
        if low is not None and high is not None:
            return min(low, high), max(low, high)

    match = re.search(_PERCENT, text)
    if not match:
        return None, None
    value = _value(match.group(1))
    if value is None:
        return None, None

    before = text[: match.start()]
    after = text[match.end(): match.end() + 12]

    if re.search(_AT_LEAST + r"\s*$", before) or re.match(r"\s*(?:or\s+more|\+|plus)", after):
        return value, None
    if re.search(_AT_MOST + r"\s*$", before) or re.match(r"\s*or\s+less", after):
        return None, value
    return value, value
