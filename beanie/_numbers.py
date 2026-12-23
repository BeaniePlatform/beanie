"""Numbers of unknown kind (a value of a document, a claim of a token)."""

from __future__ import annotations

import math
from decimal import Decimal
from typing import Any

from bson import Decimal128


def number_of(value: Any) -> float | None:
    """The value as a float when it is a finite number: an int, a float, a
    `Decimal` or a `Decimal128`. A bool is not a number; NaN, an infinite
    value and a number too large for a float (a huge int, `Decimal('1e999')`)
    are not finite. Anything else gives `None`."""
    if isinstance(value, Decimal128):
        value = value.to_decimal()
    if isinstance(value, bool) or not isinstance(value, int | float | Decimal):
        return None
    try:
        found = float(value)
    except (OverflowError, ValueError):  # a huge int, a signalling NaN
        return None
    return found if math.isfinite(found) else None
