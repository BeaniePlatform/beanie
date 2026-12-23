"""What `DataService` answers.

The result types of a read, a write, an explain and the list of collections.
Moved from `_service` as they were, so the collaborators of the service can
build them without importing the service. `_service` imports them back.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from beanie._codec.ejson import to_ejson
from beanie._modes import Way
from beanie._rights import Right
from beanie.platform.explore._cost import Cost


@dataclass(frozen=True, slots=True)
class Page:
    """Documents (or values) returned by a read, and how they were limited."""

    documents: list[Any]
    limit: int
    truncated: bool = False
    notes: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "documents": to_ejson(self.documents),
            "count": len(self.documents),
            "limit": self.limit,
            "truncated": self.truncated,
            "notes": list(self.notes),
            "warnings": list(self.warnings),
        }


@dataclass(frozen=True, slots=True)
class WriteResult:
    operation: str
    matched: int
    affected: int
    dry_run: bool = False
    ids: list[Any] = field(default_factory=list)
    notes: tuple[str, ...] = ()
    # How the server finds the documents of an update or a delete.
    cost: Cost | None = None
    warnings: tuple[str, ...] = ()
    way: Way = Way.QUERY


@dataclass(frozen=True, slots=True)
class Explained:
    """The server's plan for a pipeline, and what it runs against."""

    plan: dict[str, Any]
    documents: int
    indexes: tuple[str, ...]
    collection_documents: Mapping[str, int] = field(default_factory=dict)
    collection_indexes: Mapping[str, tuple[str, ...]] = field(
        default_factory=dict
    )
    extra_plans: tuple[tuple[str, dict[str, Any]], ...] = ()


@dataclass(frozen=True, slots=True)
class CollectionInfo:
    name: str
    rights: frozenset[Right]
