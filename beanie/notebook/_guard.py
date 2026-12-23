"""
The guard of a notebook: what a role may read in a notebook.

The panel sends the container a `RightsProfile` (the rights the person holds
on each collection, and which collections hold sensitive data). A `Guard` built from it answers, for
a collection or a whole pipeline, whether the role may read it, and records
what was read. It is a fence for people who use the notebook as meant, not a
border: a cell can still make its own database client and read past it.
Untrusted people need a database login of their own.

This module does no I/O.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict, model_validator
from pydantic_core import PydanticCustomError

from beanie._pipeline import pipeline_sources
from beanie._rights import Right
from beanie.exceptions import NotebookError

MAX_ENTRIES = 10_000  # collections or rows in one profile, at the most
_SHOWN = 20  # names of allowed collections shown in a refusal


class RightsProfile(BaseModel):
    """
    The rights of a person, as the panel sends them to the notebook: for each
    collection that exists, the rights they hold on it (a collection that is
    not listed holds none).

    `sensitive` says for each collection whether it holds sensitive data; a
    collection that is not listed counts as sensitive (the safe answer, as in
    `SensitivityIndex`). With `only_without_sensitive` the notebook reads only
    collections that hold none.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    held: dict[str, frozenset[Right]]
    sensitive: dict[str, bool] = {}
    only_without_sensitive: bool = False

    @model_validator(mode="after")
    def _small(self) -> RightsProfile:
        if len(self.sensitive) > MAX_ENTRIES or len(self.held) > MAX_ENTRIES:
            raise PydanticCustomError(
                "profile_too_big",
                "a rights profile holds at most {limit} collections and rows",
                {"limit": MAX_ENTRIES},
            )
        return self


class Guard:
    """Checks the reads of a notebook against a `RightsProfile`."""

    def __init__(
        self, profile: RightsProfile, *, known: Iterable[str] = ()
    ) -> None:
        self._profile = profile
        # the collections the profile names are the ones the panel found; a
        # refusal lists the allowed ones among them from the first call on
        self._known = sorted({*known, *profile.sensitive})
        self._reads: list[str] = []
        self._cell: list[str] = []  # read since the last `take_reads`

    @property
    def reads(self) -> tuple[str, ...]:
        """The collections read so far, each once, in the order met."""
        return tuple(self._reads)

    def _sensitive(self, collection: str) -> bool:
        return self._profile.sensitive.get(collection, True)

    def _held(self, collection: str) -> frozenset[Right]:
        return self._profile.held.get(collection, frozenset())

    def _reason(self, collection: str) -> str | None:
        if Right.READ not in self._held(collection):
            return "the role holds no read right on it"
        if self._profile.only_without_sensitive and self._sensitive(
            collection
        ):
            return (
                "it holds sensitive data (or no model describes it) and "
                "this notebook reads only collections without sensitive data"
            )
        return None

    def allowed(self, names: Iterable[str]) -> list[str]:
        """The names the role may read, sorted."""
        return sorted(n for n in names if self._reason(n) is None)

    def check(self, collection: str) -> None:
        """Allow a read of `collection` and record it, or refuse in words."""
        reason = self._reason(collection)
        if reason is not None:
            raise self._refusal(collection, reason)
        self._record(collection)

    def _record(self, collection: str) -> None:
        if collection not in self._reads:
            self._reads.append(collection)
        if collection not in self._cell:
            self._cell.append(collection)

    def take_reads(self) -> tuple[str, ...]:
        """What was read since the last call (one cell), each once, in the
        order met. `reads` keeps the whole session."""
        taken, self._cell = tuple(self._cell), []
        return taken

    def check_pipeline(
        self, collection: str, pipeline: Sequence[Mapping[str, Any]]
    ) -> None:
        """
        Check the collection and every collection the pipeline joins. The
        collection needs the aggregate right (as in the access layer), a
        joined one needs the read right. Nothing is recorded when one is
        refused.
        """
        names = [collection, *pipeline_sources(pipeline)]
        for name in names:
            reason = self._reason(name)
            if reason is not None:
                raise self._refusal(name, reason)
        if Right.QUERY not in self._held(collection):
            raise self._refusal(
                collection, "the role holds no aggregate right on it"
            )
        for name in names:
            self._record(name)

    def touched_sensitive(self) -> bool:
        """Whether a collection read so far holds sensitive data or is
        unknown (its output must not be kept)."""
        return any(self._sensitive(name) for name in self._reads)

    def _refusal(self, collection: str, reason: str) -> NotebookError:
        names = self.allowed(self._known)
        shown = ", ".join(names[:_SHOWN]) if names else "none"
        if len(names) > _SHOWN:
            shown += f" and {len(names) - _SHOWN} more"
        return NotebookError(
            f"collection {collection} is not allowed for your role "
            f"({reason}); allowed: {shown}",
            "guard",
            hint="Read one of the allowed collections, or ask the person "
            "who runs the panel to change the rights of your role.",
        )
