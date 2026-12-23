"""The companions of a document in ONE private object.

A document keeps three things next to its fields: the baseline (the snapshots
that the state compares with), the lifecycle marks and the
database it was loaded from or inserted into. They live in one `Companions`
object, the private attribute `_beanie`, with one rule:

- equality: two documents with the same data are equal, so the companions are
  always equal;
- copy: `Document.__copy__` (what `model_copy()` and `copy.copy` call) gives
  the copy its own object at once, with the same values (the baseline is copied
  with the snapshots of that moment); the check of the owner in
  `companions_of` stays for a copy that was made another way;
- deepcopy and pickle: rebuilt from the baseline, the marks and the database
  (a pickle has no database, as before).
"""

import weakref
from typing import TYPE_CHECKING, Any

from beanie._odm.lifecycle import NEW_BUILT, Marks

if TYPE_CHECKING:
    from beanie.documents import Document


class Companions:
    __slots__ = ("_ref", "baseline", "loaded_from", "marks", "state_ref")

    def __init__(self, document: "Document | None") -> None:
        self._ref: weakref.ref[Document] | None = (
            None if document is None else weakref.ref(document)
        )
        # a Baseline, made on the first use (a document that is read and
        # tracks no state never makes one)
        self.baseline: Any = None
        # a weak reference to the DocumentState that is out now, if any
        self.state_ref: Any = None
        self.marks: Marks = NEW_BUILT
        self.loaded_from: Any = None

    def owner(self) -> "Document | None":
        return None if self._ref is None else self._ref()

    def __eq__(self, other: object) -> bool:
        return other is None or isinstance(other, Companions)

    __hash__ = None  # type: ignore[assignment]

    def __reduce__(self) -> tuple[Any, ...]:
        return (_unbound, (self.baseline, self.marks))

    def __deepcopy__(self, memo: dict[int, Any]) -> "Companions":
        import copy

        found = Companions(None)
        # the copy gets its own Baseline now, as `made_for` does: a later
        # save of the source must not reach it (the snapshots are immutable)
        from beanie._odm.state import Baseline

        old = self.baseline
        found.baseline = (
            None if old is None else Baseline(old.saved, old.previous)
        )
        found.marks = self.marks
        found.loaded_from = copy.deepcopy(self.loaded_from, memo)
        return found

    def made_for(self, document: "Document") -> "Companions":
        """The companions of a copy: the same values, owned by `document`."""
        mine = Companions(document)
        old = self.baseline
        if old is not None:
            # the copy gets its own baseline now, with the snapshots of
            # today: a later change of the source must not reach the copy
            from beanie._odm.state import Baseline

            mine.baseline = Baseline(old.saved, old.previous)
        mine.marks = self.marks
        mine.loaded_from = self.loaded_from
        return mine


def _unbound(baseline: Any, marks: Marks) -> Companions:
    found = Companions(None)
    found.baseline = baseline
    found.marks = marks
    return found


def companions_of(document: "Document") -> Companions:
    """The companions of `document`, made on the first use and always owned
    by `document` (a copy, a deep copy or an unpickled document takes its own
    on the first use)."""
    found = document._beanie
    if found is None:
        found = document._beanie = Companions(document)
    elif found.owner() is not document:
        found = document._beanie = found.made_for(document)
    return found
