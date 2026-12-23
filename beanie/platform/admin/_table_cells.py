"""
The cells of the Table view: how each value looks, and the names of the
documents that the id columns point to.

A cell is a small dict that the template draws: its look (`id`, `person`,
`pill`, `text`, `plain`), the text, and where a click goes.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from bson import ObjectId, encode
from bson.dbref import DBRef
from fastapi import Request
from pymongo.errors import PyMongoError

from beanie._cells import describe
from beanie._codec.ids import id_text
from beanie.exceptions import AccessError, PathError
from beanie.platform.access._service import DataService
from beanie.platform.admin._browse import (
    dig,
    encode_path_segment,
    get_path,
    grouped,
    label_of,
    pill_tone,
)
from beanie.platform.admin._common import (
    capped,
    doc_path,
    encode_doc_id,
    link,
)

MAX_LABELS = 100


def _short_id(text: str) -> str:
    """Short distinguishable label for an id: trailing suffix when longer than 10 chars."""
    if len(text) > 10:
        return f"\u2026{text[-9:]}"
    return text


class TableCells:
    """Draws the cells of one table, for the columns it was made for."""

    def __init__(
        self,
        request: Request,
        path: str,
        targets: Mapping[str, str | None],
        enums: set[str],
        class_key: str | None,
    ) -> None:
        self.request = request
        self.path = path
        self.targets = targets
        self.enums = enums
        self.class_key = class_key
        self.labels: dict[tuple[str, Any], str] = {}

    @staticmethod
    def key(value: Any) -> Any:
        """A value as the key of a dict or a set. An id may be a document
        (valid BSON), which is not hashable: it is keyed by its BSON bytes,
        equal documents (same keys, same order) giving equal keys."""
        try:
            hash(value)
        except TypeError:
            return encode({"v": value})
        return value

    def cell(
        self,
        document: Mapping[str, Any],
        column: str,
        doc_id: Any,
        *,
        reachable: bool = True,
    ) -> dict[str, Any]:
        """A cell: its look, and for a value with more inside a way in."""
        value = get_path(document, column)
        if isinstance(value, ObjectId | DBRef):
            return self._pointer(value, column, reachable=reachable)
        if column in self.enums and isinstance(value, str):
            return {
                "cell": describe(value, table=True),
                "look": "pill",
                "tone": "info"
                if column == self.class_key
                else pill_tone(value),
            }
        money = grouped(value)
        if money is not None:
            return {
                "cell": describe(value, table=True),
                "look": "text",
                "text": money,
            }
        return {
            "cell": describe(value, table=True),
            "look": "plain",
            "drill": self._drill(document, column, doc_id, value)
            if reachable
            else None,
        }

    def _drill(
        self, document: Mapping[str, Any], column: str, doc_id: Any, value: Any
    ) -> str | None:
        """The way into a value with more inside, if it is one place."""
        if not (isinstance(value, Mapping | list | tuple) and value):
            return None
        target_path = (
            encode_path_segment(column) if column in document else column
        )
        try:
            dig(document, target_path)
        except PathError:
            return None  # a path through an array is a list, not one place
        return link(
            self.request,
            f"{self.path}/d/{encode_doc_id(doc_id)}/in",
            [("path", target_path)],
        )

    def _pointer(
        self, value: Any, column: str, *, reachable: bool = True
    ) -> dict[str, Any]:
        """An id, or a reference to another document."""
        pointer = value.id if isinstance(value, DBRef) else value
        pointer_text = id_text(pointer)
        target = (
            value.collection
            if isinstance(value, DBRef)
            else self.targets.get(column)
        )
        if column == "_id":
            return {
                "cell": describe(pointer, table=True),
                "look": "id",
                "short": _short_id(pointer_text),
                "href": link(
                    self.request,
                    f"{self.path}/d/{encode_doc_id(pointer)}",
                )
                if reachable
                else None,
                "full": pointer_text,
            }
        name = self.labels.get((target or "", self.key(pointer)))
        peek = where = None
        if target:
            at = doc_path(target, pointer)
            where = link(self.request, at)
            peek = link(self.request, at + "/peek")
        if name is not None:
            return {
                "cell": describe(pointer, table=True),
                "look": "person",
                "name": name,
                "initial": name[:1].upper(),
                "href": where,
                "peek": peek,
            }
        return {
            "cell": describe(pointer, table=True),
            "look": "id",
            "short": _short_id(pointer_text),
            "href": where,
            "peek": peek,
            "full": pointer_text,
        }

    def wanted(self, documents: list[Any]) -> dict[str, dict[Any, Any]]:
        """The ids that the id columns of these documents point to, by
        collection: each id once, under its key."""
        wanted: dict[str, dict[Any, Any]] = {}
        for column, target in self.targets.items():
            for document in documents:
                value = get_path(document, column)
                if isinstance(value, ObjectId) and target is not None:
                    wanted.setdefault(target, {})[self.key(value)] = value
                elif isinstance(value, DBRef):
                    wanted.setdefault(value.collection, {})[
                        self.key(value.id)
                    ] = value.id
        return wanted

    async def load_labels(
        self,
        service: DataService,
        documents: list[Any],
        named_by: Callable[[str], str | None],
    ) -> None:
        """The names of the documents that the id columns point to."""
        self.labels.update(
            await load_reference_labels(
                service, self.wanted(documents), named_by
            )
        )


async def load_reference_labels(
    service: DataService,
    wanted: Mapping[str, Mapping[Any, Any]],
    named_by: Callable[[str], str | None],
) -> dict[tuple[str, Any], str]:
    """Batch-load display labels for referenced documents (`$in` per target)."""
    labels: dict[tuple[str, Any], str] = {}
    for target, ids in wanted.items():
        try:
            found = await service.find(
                target,
                {"_id": {"$in": list(ids.values())[:MAX_LABELS]}},
                limit=capped(service, MAX_LABELS),
            )
        except (AccessError, PyMongoError):
            continue
        for document in found.documents:
            name = label_of(document, named_by(target))
            if name is not None:
                labels[target, TableCells.key(document.get("_id"))] = name
    return labels
