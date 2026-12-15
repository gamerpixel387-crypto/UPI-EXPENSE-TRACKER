"""Number grounding: every figure the assistant says must come from a tool.

The system prompt forbids arithmetic, but prompts are not guarantees. This
module checks the final reply: each number in it must match a number in the
tool results or in the user's own question (allowing for the rounding a person
would do when speaking, e.g. 130,523 -> "1.31 lakh"). If any number is not
grounded, the assistant is asked to rewrite, and failing that, a template
answer built purely from the tool results is returned instead.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable

_DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
_TAMIL_DIGITS = str.maketrans("௦௧௨௩௪௫௬௭௮௯", "0123456789")

_SCALES = {
    "lakh": 100_000, "lakhs": 100_000, "lac": 100_000, "lacs": 100_000, "l": 100_000,
    "लाख": 100_000, "லட்சம்": 100_000,
    "crore": 10_000_000, "crores": 10_000_000, "cr": 10_000_000,
    "करोड़": 10_000_000, "करोड": 10_000_000, "கோடி": 10_000_000,
    "k": 1_000, "thousand": 1_000, "हज़ार": 1_000, "हजार": 1_000, "ஆயிரம்": 1_000,
}

_NUMBER = re.compile(
    r"(?<![\d.])(\d{1,3}(?:,\d{2,3})+(?!\d)|\d+)(\.\d+)?(?!\d)(?:\s*(%|"
    + "|".join(sorted(map(re.escape, _SCALES), key=len, reverse=True))
    + r")(?!\w))?",
    re.IGNORECASE,
)

# Small counts ("3 orders", "2 loans", "12 months") are part of ordinary speech.
_FREE_INTEGERS = set(range(0, 13))

REL_TOLERANCE = Decimal("0.01")  # spoken rounding up to 1%


def _normalise(text: str) -> str:
    return text.translate(_DEVANAGARI_DIGITS).translate(_TAMIL_DIGITS)


def extract_numbers(text: str) -> list[Decimal]:
    out = []
    for whole, frac, suffix in _NUMBER.findall(_normalise(text)):
        try:
            value = Decimal(whole.replace(",", "") + (frac or ""))
        except InvalidOperation:  # pragma: no cover - regex only yields digits
            continue
        if suffix and suffix != "%":
            value *= _SCALES.get(suffix.lower(), _SCALES.get(suffix, 1))
        out.append(value)
    return out


def collect_allowed(values: Iterable[Any]) -> set[Decimal]:
    """Every number found anywhere inside tool results (including inside strings)."""
    allowed: set[Decimal] = set()

    def walk(v: Any) -> None:
        if isinstance(v, bool) or v is None:
            return
        if isinstance(v, (int, float, Decimal)):
            allowed.add(Decimal(str(v)))
        elif isinstance(v, str):
            allowed.update(extract_numbers(v))
        elif isinstance(v, dict):
            for item in v.values():
                walk(item)
        elif isinstance(v, (list, tuple)):
            for item in v:
                walk(item)

    for value in values:
        walk(value)
    return allowed


def _close(spoken: Decimal, source: Decimal) -> bool:
    if spoken == source:
        return True
    if source == 0:
        return False
    return abs(spoken - source) / abs(source) <= REL_TOLERANCE


def ungrounded_numbers(reply: str, tool_results: list[Any], user_text: str) -> list[Decimal]:
    allowed = collect_allowed(tool_results) | set(extract_numbers(user_text))
    bad = []
    for n in extract_numbers(reply):
        if n == n.to_integral_value() and int(n) in _FREE_INTEGERS:
            continue
        if not any(_close(n, a) for a in allowed):
            bad.append(n)
    return bad
