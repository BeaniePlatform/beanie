"""The shape of what the service says and writes.

The pure functions that make the answer and the journal detail: the id type
of a text `_id`, the sort pairs, the details of a read and of a write, the
field paths of an update, and the value-free and bounded form of a detail for the
journal. They hold no state and no database; `DataService` (in `_service`)
stays the one door and calls them.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from beanie.exceptions import PolicyError
from beanie.platform.access._ejson import GUESS
from beanie.platform.introspection._ir import (
    AnyType,
    CollectionSchema,
    Scalar,
)


def _id_kind(schema: CollectionSchema | None) -> str:
    """
    The id type a text `_id` is turned into: the one id type the schema names
    (integer ids of any width, `int` and `long` together, are `int`; a binary
    of subtype 4 is a `uuid`), and when there is none (a model that names no
    type (`Any`), a mix of types) the documented guess: a text of 24 hex
    digits is an ObjectId.
    """
    if schema is None:
        return GUESS
    kinds = schema.id_type
    scalars = [kind for kind in kinds if isinstance(kind, Scalar)]
    if len(scalars) == len(kinds) and kinds:
        names = {kind.bson_type for kind in scalars}
        if names <= {"int", "long"}:
            # the width of an integer is the database's, not the person's
            return "int"
        if len(kinds) == 1:
            only = scalars[0]
            if only.bson_type == "binData" and only.subtype == 4:
                return "uuid"
            return only.bson_type
    elif len(kinds) == 1 and not isinstance(kinds[0], AnyType):
        return "string"
    return GUESS


def _sort_spec(sort: Mapping[str, int] | Sequence[Any] | None) -> list[Any]:
    """The sort as (field, 1 or -1) pairs; anything else is a refusal with a
    hint, not an internal error."""
    if not sort:
        return []
    if isinstance(sort, Mapping):
        pairs: list[Any] = list(sort.items())
    elif isinstance(sort, Sequence) and not isinstance(sort, str | bytes):
        pairs = list(sort)
    else:
        raise PolicyError(
            f"a sort must be an object or a list of pairs, got "
            f"{type(sort).__name__}",
            hint='For example {"price": -1}.',
        )
    result: list[Any] = []
    for item in pairs:
        try:
            key, direction = item
        except (TypeError, ValueError):
            raise PolicyError(
                "each part of a sort must be a pair of a field and a "
                "direction",
                hint='For example ["price", -1].',
            ) from None
        if not isinstance(key, str) or isinstance(direction, bool):
            raise PolicyError(
                f"the sort part {key!r}: {direction!r} is not a field name "
                "with a direction",
                hint="The direction is 1 (up) or -1 (down).",
            )
        if not isinstance(direction, int | float) or direction not in (1, -1):
            raise PolicyError(
                f"the sort direction for '{key}' must be 1 or -1, got "
                f"{direction!r}",
                hint="Use 1 for up and -1 for down.",
            )
        result.append((key, int(direction)))
    return result


def _sort_names(sort: Any) -> list[str]:
    """The fields a sort names: a field name is a name, never a value."""
    if isinstance(sort, Mapping):
        return [str(key)[:_MAX_TEXT] for key in list(sort)[:_MAX_ITEMS]]
    if isinstance(sort, list | tuple):
        return [
            str(item[0] if isinstance(item, list | tuple) and item else item)[
                :_MAX_TEXT
            ]
            for item in sort[:_MAX_ITEMS]
        ]
    return []


def _read_detail(
    *,
    filter: Any = None,
    projection: Mapping[str, Any] | None = None,
    sort: Any = None,
    limit: int | None = None,
    skip: int | None = None,
    with_deleted: bool = False,
) -> dict[str, Any]:
    """The audit detail of a read: one set of keys for every read, with the
    names of the projected fields (never values)."""
    detail: dict[str, Any] = {"filter": filter, "with_deleted": with_deleted}
    if projection is not None:
        detail["projection"] = sorted(str(key) for key in projection)
    if sort:
        detail["sort"] = _sort_names(sort)
    if limit is not None:
        detail["limit"] = limit
    if skip is not None:
        detail["skip"] = skip
    return detail


def _cut_list(
    items: list[Any], limit: int, *, total: int | None = None
) -> list[Any]:
    """`items` cut to `limit` entries; a longer list ends with an entry that
    says how many were left out (`total` is the length of the whole list when
    `items` is already cut)."""
    whole = len(items) if total is None else total
    cut = items[:limit]
    if whole > limit:
        cut.append(f"... {whole - limit} more items")
    return cut


def _field_names(documents: Any) -> list[str]:
    """The top-level field names of documents to insert, for the audit:
    names only, never values."""
    names: set[str] = set()
    if isinstance(documents, Sequence):
        for item in documents:
            if isinstance(item, Mapping):
                names.update(str(key)[:_MAX_TEXT] for key in item)
    # like every other list of a request: the most names it keeps, and a
    # last entry that says how many it left out
    return _cut_list(sorted(names), _MAX_KEYS)


AUDIT_IDS = 50


def _ids_detail(ids: Sequence[Any]) -> dict[str, Any]:
    """Which documents a write touched, capped so events stay small."""
    return {"ids": list(ids[:AUDIT_IDS]), "ids_total": len(ids)}


def _path_segments(path: str) -> list[str]:
    """A field path without the positional markers of an update."""
    return [
        part
        for part in str(path).split(".")
        if part != "$" and not part.startswith("$[")
    ]


def _overlap(first: str, second: str) -> bool:
    """Whether two field paths are the same, or one holds the other."""
    a, b = _path_segments(first), _path_segments(second)
    size = min(len(a), len(b))
    return a[:size] == b[:size]


def _updated_paths(changes: Mapping[str, Any]) -> list[str]:
    """The field paths an update with operators writes to."""
    paths: list[str] = []
    for operator, body in changes.items():
        if not isinstance(body, Mapping):
            continue
        for key, value in body.items():
            paths.append(str(key))
            if (
                operator == "$rename"
                and isinstance(value, str)
                and str(key) != value
            ):
                paths.append(value)  # $rename: the new name is written too
    return paths


def _change_detail(changes: Mapping[str, Any]) -> dict[str, Any]:
    """What an update says in the journal about the fields: the names of the
    fields it writes (`changes`) and of those it removes (`removed`), never a
    value. The one place that says it, so the history of a document lists the
    same fields whichever door the write came through."""
    names: list[str] = []
    for operator, body in changes.items():  # every body is an object
        for key, value in body.items():
            names.append(str(key))
            if operator == "$rename":
                names.append(str(value))  # the new name is written too
    removed = list(changes.get("$unset", {}))
    # the entry stays small: the longest name and the most names it keeps
    return {
        "changes": {
            name[:_MAX_TEXT]: {"changed": True} for name in names[:_MAX_KEYS]
        },
        "removed": [str(name)[:_MAX_TEXT] for name in removed[:_MAX_KEYS]],
    }


_MAX_TEXT = 1_000  # a longer text in a journal entry is cut
_MAX_ITEMS = 50  # a longer list is cut
_MAX_KEYS = 100  # an object with more keys is cut
_MAX_DEPTH = 12


# Detail keys that are already made of names and counts (which fields changed
# or were removed, how many documents, the flags of the call): kept as they
# are. Every other key of a detail holds a filter, an update or a pipeline,
# and only the shape of it is kept.
_VALUE_FREE_DETAIL = frozenset(
    {
        "changes",
        "removed",
        "fields",
        "documents",
        "many",
        "hard",
        "way",
        "with_deleted",
        "source",
        "key",
        "projection",
        "sort",
        "limit",
        "skip",
        "expected_count",
        "ids",
        "ids_total",
        "dry_run",
        "reads",
        "writes",
    }
)
_NO_VALUE = "..."


# stages, operators and keys whose `$text` is a value, never a field path:
# the stages that take a filter or documents, and the filters inside a stage
# that is not one of them (`$graphLookup.restrictSearchWithMatch`,
# `$vectorSearch.filter`)
_VALUE_KEYS = frozenset(
    {
        "$match",
        "$literal",
        "$const",
        "$documents",
        "$geoNear",
        "$search",
        "$searchMeta",
        "restrictSearchWithMatch",
        "filter",
    }
)


# operands of a stage that hold a literal the user wrote (the boundaries and
# the default bucket of `$bucket`, the bounds of `$densify`), not a field path
# or an expression. `True` marks the operand, a mapping goes one level deeper.
# Stage and operand names only: no value set of the server.
_VALUE_OPERANDS: dict[str, Any] = {
    "$bucket": {"boundaries": True, "default": True},
    "$densify": {"range": {"bounds": True}},
}


def _value_free(
    value: Any,
    depth: int = 0,
    names: bool = False,
    operands: Mapping[str, Any] = _VALUE_OPERANDS,
) -> Any:
    """
    A copy of a filter, an update or a pipeline for the journal and the audit
    that keeps its names and operators and no value: every key stays (cut at
    1000 characters), every value of a field is `...`, `null` stays `null`.
    Nothing hides a field any more, so a value of any field could be a secret
    and none is written. A text that starts with `$` is a name only where
    `names` is set, which is a pipeline: there it is a field path or an
    operator; in a filter or an update it is a value
    (`{"$set": {"hash": "$2b$12$..."}}`), and so it is inside `$match` and
    `$literal` and its alias `$const`, `$documents`, `$geoNear`, `$search` of a
    pipeline, in the filters of `$graphLookup` and `$vectorSearch`, and in the literal operands
    of `$bucket` (`boundaries`, `default`) and `$densify` (`range.bounds`).
    The copy is bounded.
    """
    if depth > _MAX_DEPTH:
        return "[too deep]"
    if isinstance(value, Mapping):
        found: dict[str, Any] = {}
        for count, (key, inner) in enumerate(value.items()):
            if count >= _MAX_KEYS:
                found["_more"] = f"{len(value) - _MAX_KEYS} more keys"
                break
            marked = operands.get(key)
            found[str(key)[:_MAX_TEXT]] = _value_free(
                inner,
                depth + 1,
                names and key not in _VALUE_KEYS and marked is not True,
                marked if isinstance(marked, Mapping) else _VALUE_OPERANDS,
            )
        return found
    if isinstance(value, list | tuple):
        return _cut_list(
            [
                _value_free(item, depth + 1, names, operands)
                for item in value[:_MAX_ITEMS]
            ],
            _MAX_ITEMS,
            total=len(value),
        )
    if value is None:
        return None
    if names and isinstance(value, str) and value.startswith("$"):
        return value[:_MAX_TEXT]
    return _NO_VALUE
