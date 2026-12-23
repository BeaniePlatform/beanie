"""A table of what Beanie works out about a class, kept beside the class and
not as a private attribute written on it.

The entry belongs to the exact class: a subclass does not read what was kept
for its parent (the old way, the class's own `__dict__`, behaved the same).
The table holds the class weakly, so a class that is dropped (a model made
inside a test or a notebook cell) takes its entry with it.
"""

import threading
import weakref
from typing import Generic, TypeVar

T = TypeVar("T")


class ClassCache(Generic[T]):
    """What was kept for each class: `get`, `put`, `forget`, `clear`, `len`."""

    def __init__(self) -> None:
        self._entries: weakref.WeakKeyDictionary[type, T] = (
            weakref.WeakKeyDictionary()
        )
        self._lock = threading.Lock()

    def get(self, cls: type) -> T | None:
        try:
            return self._entries.get(cls)
        except TypeError:  # not something a table can hold a reference to
            return None

    def put(self, cls: type, value: T) -> None:
        """Keep `value` for `cls`; a class that cannot be referenced weakly
        is left alone (nothing is kept, the work is done again)."""
        try:
            with self._lock:
                self._entries[cls] = value
        except TypeError:
            return

    def forget(self, cls: type) -> None:
        try:
            with self._lock:
                self._entries.pop(cls, None)
        except TypeError:
            return

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def __len__(self) -> int:
        return len(self._entries)
