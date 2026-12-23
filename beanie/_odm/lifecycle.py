"""Where a document is in its life and where it came from.

The lifecycle changes only after the database has answered a write (or, for a
write queued on a writer, when the writer has applied it), and when a row is
read. A write that fails changes nothing: a new object stays NEW, also when
Beanie gave it an id before the write.

The marks of a document are one of a few shared, immutable `Marks` objects: a
document that is read costs no allocation, and a copy, a deep copy or a pickle
of it carries them."""

from enum import StrEnum
from typing import Any

from beanie._odm.stored_keys import DELETED_FIELD


class Lifecycle(StrEnum):
    NEW = "NEW"  # not in the database (as far as Beanie knows)
    QUEUED = "QUEUED"  # handed to a bulk writer, not applied yet
    STORED = "STORED"  # its row is in the database
    MARKED = "MARKED"  # its row is in the database, marked as deleted
    REMOVED = "REMOVED"  # its row was removed by this object


class Origin(StrEnum):
    BUILT = "BUILT"  # made by the caller
    LOADED = "LOADED"  # parsed from a row of the database


class Marks:
    """The lifecycle, the origin and whether Beanie gave the id, of one
    document. Equal to every other `Marks` (and to None): two documents with
    the same data are equal whether or not one of them was written."""

    __slots__ = ("client_id", "lifecycle", "origin")

    def __init__(
        self, lifecycle: Lifecycle, origin: Origin, client_id: bool
    ) -> None:
        self.lifecycle = lifecycle
        self.origin = origin
        self.client_id = client_id

    def __eq__(self, other: object) -> bool:
        return other is None or isinstance(other, Marks)

    __hash__ = None  # type: ignore[assignment]

    def __reduce__(self) -> tuple[Any, ...]:
        return (marks, (self.lifecycle, self.origin, self.client_id))

    def __copy__(self) -> "Marks":
        return self

    def __deepcopy__(self, memo: Any) -> "Marks":
        return self


_SHARED: dict[tuple[Lifecycle, Origin, bool], Marks] = {}


def marks(lifecycle: Lifecycle, origin: Origin, client_id: bool) -> Marks:
    """The shared `Marks` for these values."""
    key = (lifecycle, origin, client_id)
    found = _SHARED.get(key)
    if found is None:
        found = _SHARED[key] = Marks(lifecycle, origin, client_id)
    return found


NEW_BUILT = marks(Lifecycle.NEW, Origin.BUILT, False)


def marks_of(document: Any) -> Marks:
    """The marks of `document` (a new built object when none were set)."""
    from beanie.documents import Document

    found = document._beanie if isinstance(document, Document) else None
    return NEW_BUILT if found is None else found.marks


def _with(document: Any, **change: Any) -> None:
    from beanie._odm.companions import companions_of
    from beanie.documents import Document

    if not isinstance(document, Document):
        # not a Document (the tests of the write steps use stand-ins)
        return

    mine = companions_of(document)
    now = mine.marks
    mine.marks = marks(
        change.get("lifecycle", now.lifecycle),
        change.get("origin", now.origin),
        change.get("client_id", now.client_id),
    )


def settle(document: Any, removes_row: bool = False) -> None:
    """The database has answered a write of `document` (or the writer applied
    it): REMOVED when the write removed the row, MARKED when the row carries
    the deletion mark, STORED otherwise."""
    if removes_row:
        _with(document, lifecycle=Lifecycle.REMOVED)
    elif getattr(document, DELETED_FIELD, None) is not None:
        _with(document, lifecycle=Lifecycle.MARKED)
    else:
        _with(document, lifecycle=Lifecycle.STORED)


def mark_queued(document: Any) -> None:
    """The write of `document` is handed to a writer and not applied yet."""
    _with(document, lifecycle=Lifecycle.QUEUED)


def restore_lifecycle(document: Any, lifecycle: Lifecycle) -> None:
    """Restore a document's prior lifecycle when a queued write is discarded."""
    _with(document, lifecycle=lifecycle)


def mark_loaded(document: Any) -> None:
    """`document` was parsed from a row of the database."""
    _with(document, origin=Origin.LOADED)
    settle(document)


def mark_client_id(document: Any) -> None:
    """Beanie gave the id of `document` before its write."""
    _with(document, client_id=True)
