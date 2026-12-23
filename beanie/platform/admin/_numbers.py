"""
Numbers for people: never 1.4823e+06, and long ones grouped in threes.

`plain_number` writes a number in full digits, for text that is copied or
read aloud (labels, aria text, exports). `grouped_html` writes the same
digits with a thin gap between the groups of three. The gap is CSS margin on
separate spans, not a character, so selecting and copying gives the plain
digits.
"""

from __future__ import annotations

import math
import re
from decimal import Decimal

from markupsafe import Markup

FIGURES = re.compile(r"^(-?)(\d+)(\.\d+)?$")
_PLAIN_NUMBER = re.compile(r"-?[0-9]+(\.[0-9]+)?([eE][-+]?[0-9]+)?")


def is_plain_number(text: str) -> bool:
    """A number text in the plain form: ASCII digits with an optional minus
    sign, a fraction and an exponent (no space, plus sign or underscore, no
    `nan` or `inf`)."""
    return _PLAIN_NUMBER.fullmatch(text) is not None


def plain_number(value: float) -> str:
    """The number in full digits: 1482300, 0.25, 0.00001, never 1e+06. A float
    that is not a number is `NaN`, `Infinity` or `-Infinity`."""
    if not math.isfinite(value):
        if value != value:
            return "NaN"
        return "Infinity" if value > 0 else "-Infinity"
    if value == int(value) and abs(value) < 1e15:
        return str(int(value))
    text = format(Decimal(repr(float(value))), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def grouped_html(text: str) -> Markup:
    """Digits with thin gaps between the thousands; anything else as it is."""
    found = FIGURES.match(text.strip())
    if found is None or len(found.group(2)) < 5:
        return Markup.escape(text)
    sign, whole, fraction = (
        found.group(1),
        found.group(2),
        found.group(3) or "",
    )
    head = len(whole) % 3 or 3
    groups = [whole[:head]] + [
        whole[i : i + 3] for i in range(head, len(whole), 3)
    ]
    spans = "".join(f'<span class="dg">{g}</span>' for g in groups)
    return Markup(f"{sign}{spans}{fraction}")
