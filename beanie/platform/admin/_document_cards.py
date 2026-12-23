"""
The side of the page of one document: the document a reference points at,
and the collections that point back at this document (board 2).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection, Mapping
from typing import Any
from urllib.parse import quote

from bson.dbref import DBRef
from pymongo.errors import PyMongoError

from beanie._codec.ids import id_text
from beanie.exceptions import AccessError
from beanie.platform.access._service import DataService
from beanie.platform.admin._browse import label_of, reference_target

MAX_OWNERS = 3
MAX_COLLECTIONS = 20

SchemaRoot = Callable[[DataService, str], Awaitable[Any]]


def plural(count: int, noun: str) -> str:
    """`1 order`, `3 orders`: the noun as the name of a collection is."""
    if count == 1 and noun.endswith("s"):
        return f"1 {noun[:-1]}"
    return f"{count} {noun}"


async def label_for(
    service: DataService,
    collection: str,
    doc_id: str,
    field: str | None = None,
) -> str | None:
    """The name of the document a reference points at, if it has one."""
    try:
        found = await service.find(collection, {"_id": doc_id}, limit=1)
    except (AccessError, PyMongoError):
        return None
    for document in found.documents:
        return label_of(document, field)
    return None


def filter_url(here: str, field: str, doc_id: str) -> str:
    """The address of the collection page filtered by one field."""
    return f"{here}?f={quote(f'{field}|is|{doc_id}', safe='')}"


def reference_id(value: Any) -> Any:
    """The id a reference holds: the `_id` of a link, or the value itself."""
    return value.id if isinstance(value, DBRef) else value


async def count_of(
    service: DataService, collection: str, field: str, doc_id: Any
) -> int:
    try:
        return await service.count(
            collection, {"$or": [{field: doc_id}, {f"{field}.$id": doc_id}]}
        )
    except (AccessError, PyMongoError):
        return 0


async def side_cards(
    service: DataService,
    schema_root: SchemaRoot,
    collection: str,
    document: Mapping[str, Any],
    rows: list[dict[str, Any]],
    known: Collection[str],
    here: str,
) -> dict[str, list[dict[str, Any]]]:
    """The cards beside the fields: owners (who it belongs to) and referrers."""
    owners: list[dict[str, Any]] = []
    for row in rows:
        if row["depth"] != 0 or not row["target"] or not row["name"]:
            continue
        if len(owners) >= MAX_OWNERS:
            break
        count = await count_of(
            service, collection, row["key"], reference_id(document[row["key"]])
        )
        owners.append(
            {
                "title": row["key"].replace("_", " ").capitalize(),
                "field": row["key"],
                "name": row["name"],
                "initial": row["name"][:1].upper(),
                "href": row["href"],
                "target": row["target"],
                "more": plural(count, collection),
                "all": filter_url(here, row["key"], row["cell"].full),
                "count": count,
                "noun": row["key"].replace("_", " "),
            }
        )
    referrers: list[dict[str, Any]] = []
    doc_id = document.get("_id")
    if doc_id is not None:
        for other in sorted(known):
            if other == collection or len(referrers) >= MAX_COLLECTIONS:
                continue
            root = await schema_root(service, other)
            if root is None:
                continue
            for item in root.fields:
                if reference_target(root, item.name, known) != collection:
                    continue
                count = await count_of(service, other, item.name, doc_id)
                if count:
                    referrers.append(
                        {
                            "name": other,
                            "text": "1 document"
                            if count == 1
                            else f"{count} documents",
                            "href": filter_url(
                                here.rsplit("/", 1)[0]
                                + "/"
                                + quote(other, safe=""),
                                item.name,
                                id_text(doc_id),
                            ),
                        }
                    )
                    break
    return {"owners": owners, "referrers": referrers}
