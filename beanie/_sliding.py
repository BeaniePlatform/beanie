"""How many times something happened in the last few seconds."""

from __future__ import annotations

import time
from collections import deque


class SlidingCount:
    """The events of the last `window` seconds. `add()` notes one now,
    `count()` says how many are not older than the window, and `oldest()`
    returns the earliest one still inside it. `newest` keeps at most that
    many events, so a flood cannot make the memory grow."""

    def __init__(
        self,
        window: float,
        *,
        newest: int | None = None,
    ) -> None:
        self._window = window
        self._events: deque[float] = deque(maxlen=newest)

    def add(self, now: float | None = None) -> None:
        self._events.append(time.monotonic() if now is None else now)

    def _prune(self, now: float | None) -> None:
        current = time.monotonic() if now is None else now
        oldest = current - self._window
        while self._events and self._events[0] < oldest:
            self._events.popleft()

    def count(self, now: float | None = None) -> int:
        self._prune(now)
        return len(self._events)

    def oldest(self, now: float | None = None) -> float | None:
        self._prune(now)
        return self._events[0] if self._events else None
