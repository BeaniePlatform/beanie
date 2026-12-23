"""
The time rules of Beanie in one place.

`utcnow()` is "now" as an aware UTC moment. `as_utc(moment)` reads a stored
moment: MongoDB gives back naive datetimes (in UTC) unless the client is told
otherwise, so a naive moment is taken as UTC and an aware one is left alone.
A class that lets a test replace the clock keeps its own `_now` and calls
`utcnow` there.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import overload


def utcnow() -> datetime:
    """Now, as an aware UTC moment."""
    return datetime.now(UTC)


@overload
def as_utc(moment: datetime) -> datetime: ...
@overload
def as_utc(moment: None) -> None: ...
@overload
def as_utc(moment: datetime | None) -> datetime | None: ...
def as_utc(moment: datetime | None) -> datetime | None:
    """A stored moment as an aware one: a naive moment is UTC."""
    if moment is not None and moment.tzinfo is None:
        return moment.replace(tzinfo=UTC)
    return moment
