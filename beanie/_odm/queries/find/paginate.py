"""
`query.paginate(...)`: one page of a find query, three ways.

- `skip=`: the classic offset, for numbered pages. MongoDB reads and drops
  every skipped document, so it gets slower the deeper the page is.
- `cursor=`: the string `Page.next` of the previous page. It keeps the sort
  values of the last document, so the next page is a range query on the sort
  index, as fast on page 1000 as on page 1. It needs a sort field that holds
  one value in a document: a list field, or a path through a list of
  models, is refused (use `skip=` for such a sort).
- `after=`: the id of the last document you saw. The sort values are read
  from that document, which costs one more query.

The id is added as the last sort key, so the order is always the same.

The window of the page replaces the skip and the limit that the query had
(the last call wins, as in `find().skip(3).limit(5).skip(1)`), in every mode,
and `total` counts every row the query matches.
"""

from __future__ import annotations

import collections.abc
import types
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import (
    TYPE_CHECKING,
    Annotated,
    Any,
    Generic,
    NoReturn,
    TypeVar,
    Union,
    get_args,
    get_origin,
)
from uuid import UUID

from bson import Binary, Decimal128, Int64, ObjectId, json_util
from bson.errors import BSONError
from pydantic import BaseModel, TypeAdapter

from beanie._b64 import b64url_decode, b64url_encode
from beanie._odm.enums import SortDirection
from beanie._odm.queries.cut import Cut
from beanie._odm.queries.find.plan import read_stored
from beanie._odm.utils.encoder import Encoder
from beanie._odm.utils.typing import get_path
from beanie.exceptions import (
    AnchorNotFoundError,
    CursorError,
    QueryError,
)

if TYPE_CHECKING:
    from beanie._odm.queries.find.many import FindMany

T = TypeVar("T")

_JSON = json_util.CANONICAL_JSON_OPTIONS


class Page(BaseModel, Generic[T]):
    """
    One page of a query.

    `total` is the number of documents of the whole query, or None when it
    was not counted. `skip` is set for the offset mode only. `next` is the
    cursor for the next page, None on the last one.
    """

    items: list[T]
    total: int | None = None
    limit: int
    skip: int | None = None
    next: str | None = None
    has_more: bool = False


# Set public module eagerly so `Page[T]` return annotations evaluated at import
# time on Python <3.14 match PEP 649 lazy evaluation on Python 3.14+.
Page.__module__ = "beanie.queries"


Keys = list[tuple[str, SortDirection]]


def _sort_keys(query: FindMany[Any]) -> Keys:
    keys = list(query.spec.cut.sort)
    if not any(name == "_id" for name, _ in keys):
        keys.append(("_id", SortDirection.ASCENDING))
    return keys


def _field_name(model: type[BaseModel], first: str) -> str | None:
    """The name of the field of `model` that is stored under `first` (the
    first part of a sort path), or None when the model has none. The id is the
    field with the alias `_id`."""
    for name, field in model.model_fields.items():
        if first in (name, field.alias):
            return name
    return None


def _refuse_missing_field(path: str, model: type[BaseModel]) -> NoReturn:
    raise QueryError(
        f"paginate needs the field {path!r} in every result, but the "
        f"result type {model.__name__} does not have it",
        hint="Do not project the field away: keep the sort field in the result type or the projection model.",
    )


def _attribute(item: Any, path: str) -> Any:
    """The value at a Mongo field path of a document or a projection."""
    first, *rest = path.split(".")
    name = _field_name(type(item), first)
    if name is None:
        _refuse_missing_field(path, type(item))
    value: Any = getattr(item, name)
    for part in rest:
        if value is None:
            break
        if isinstance(value, Mapping):
            value = value.get(part)
        elif isinstance(value, BaseModel):
            nested_name = _field_name(type(value), part)
            if nested_name is None:
                _refuse_missing_field(path, type(value))
            value = getattr(value, nested_name)
        else:
            value = getattr(value, part, None)
    return value


def make_cursor(item: Any, keys: Keys, query: FindMany[Any]) -> str:
    encoder = Encoder(custom_encoders=query.encoders)
    values = [encoder.encode(_attribute(item, name)) for name, _ in keys]
    text = json_util.dumps(
        {"sort": [[name, int(way)] for name, way in keys], "values": values},
        json_options=_JSON,
    )
    return b64url_encode(text.encode())


_LISTS = (
    list,
    set,
    frozenset,
    tuple,
    collections.abc.Sequence,
    collections.abc.Set,
)


def _holds_a_list(annotation: Any, parts: list[str]) -> bool:
    """Whether the value at `parts` below a field of this type can be a list:
    the field is a list itself, or the path goes through a list of models."""
    origin = get_origin(annotation)
    if origin is Annotated:
        return _holds_a_list(get_args(annotation)[0], parts)
    if origin in (Union, types.UnionType):
        return any(_holds_a_list(arg, parts) for arg in get_args(annotation))
    if origin in _LISTS or annotation in _LISTS:
        return True
    if not parts:
        return False
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        info = annotation.model_fields.get(parts[0])
        if info is None:
            for field in annotation.model_fields.values():
                if field.alias == parts[0]:
                    info = field
        if info is not None:
            return _holds_a_list(info.annotation, parts[1:])
    return False


def _check_result_has(query: FindMany[Any], keys: Keys) -> None:
    """Every sort key is in the result type: checked before the query runs,
    also for an empty collection and for a page that is the last."""
    model = query.projection_model or query.document_model
    projection = model is not query.document_model
    # without a projection the rows may be child classes, which have more
    # fields than the class the query was made on
    models = [model] if projection else _with_children(model)
    for name, _ in keys:
        first = name.split(".")[0]
        if any(_field_name(each, first) is not None for each in models):
            continue
        _refuse_missing_field(name, model)


def _with_children(model: type) -> list[Any]:
    found = [model]
    children: list[type] = model.__subclasses__()
    for child in children:
        found.extend(_with_children(child))
    return found


def _check_keyset_sort(query: FindMany[Any], keys: Keys) -> None:
    """A cursor or an anchor needs one value per document and sort key."""
    for name, _ in keys:
        first, *rest = name.split(".")
        info = query.document_model.model_fields.get(first)
        if info is None:
            for field in query.document_model.model_fields.values():
                if field.alias == first:
                    info = field
        if info is not None and _holds_a_list(info.annotation, rest):
            _refuse_list(name)


def _refuse_list(name: str) -> NoReturn:
    raise QueryError(
        f"paginate with cursor= or after= cannot follow the sort field "
        f"{name!r}: it holds a list, so a document has several values for "
        "it and the next page would lose or repeat rows",
        hint="Page this sort with skip= instead, or sort by a field that holds one value.",
    )


_CURSOR_SCALARS = (
    str,
    int,
    float,
    bool,
    type(None),
    datetime,
    ObjectId,
    Decimal128,
    Binary,
    bytes,
    UUID,
    Int64,
)


def _is_cursor_value(value: Any) -> bool:
    """
    A sort value as `make_cursor` writes it: a scalar, or a list of them. The
    exact type counts: `bson.Code` is a `str` and is not a sort value.
    """
    if isinstance(value, list):
        return all(type(item) in _CURSOR_SCALARS for item in value)
    return type(value) in _CURSOR_SCALARS


def read_cursor(cursor: str, keys: Keys) -> list[Any]:
    """The sort values in a cursor. A cursor is held by a client and can hold
    anything, so nothing that goes wrong while it is read is allowed out as
    anything but a `CursorError`."""
    not_a_cursor = CursorError(
        "this is not a cursor of paginate()",
        hint="Pass the cursor that the previous page gave, unchanged.",
    )
    text = b64url_decode(cursor, lambda _message: not_a_cursor)
    try:
        data = json_util.loads(text.decode(), json_options=_JSON)
        sort, values = data["sort"], data["values"]
        if not isinstance(values, list):
            raise not_a_cursor
        expected = [[name, int(way)] for name, way in keys]
        wrong_order = sort != expected or len(values) != len(keys)
        if not wrong_order and not all(map(_is_cursor_value, values)):
            # a client can change the cursor: only what make_cursor writes
            # is a value (no dict, regular expression or code)
            raise not_a_cursor
    except CursorError:
        raise
    except (
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        ArithmeticError,
        RecursionError,
        BSONError,
    ) as error:
        raise not_a_cursor from error
    if wrong_order:
        raise CursorError(
            "this cursor was made for another sort order, ask for the "
            "first page again",
            hint="Ask for the first page again without cursor=, or keep the same sort() for every page.",
        )
    return list(values)


async def values_after(
    query: FindMany[Any], keys: Keys, anchor: Any
) -> list[Any]:
    """The sort values of the document `anchor`, read from the database."""
    id_field = query.document_model.model_fields["id"]
    try:
        key = TypeAdapter(id_field.annotation).validate_python(anchor)
    except ValueError as error:
        raise QueryError(
            f"{anchor!r} is not a valid id",
            hint="Pass the id of a document, of the type the id field declares.",
        ) from error
    # the anchor must be a row of the query (its filter, its scope, its
    # links): a row outside it answers like a missing one, so the answer does
    # not tell that the row exists
    inside = await query._with_spec(
        query.spec.with_filter([{"_id": key}]).replace(
            cut=query.spec.cut.unordered()
        )
    ).count()
    raw = None
    if inside:
        # the database of the query, not the default one of the model
        raw = await read_stored(query, key, [name for name, _ in keys])
    if raw is None:
        raise AnchorNotFoundError(
            f"no document with id {anchor!r}: it may have been deleted",
            hint="Ask for the first page again without after=, or pass the id of a document that still exists.",
        )
    return [get_path(raw, name) for name, _ in keys]


def condition(keys: Keys, values: Sequence[Any]) -> dict[str, Any]:
    """
    Documents that come after `values` in the order of `keys`:
    (a > x) or (a = x and b > y) or ...
    A missing value sorts first, so after it come all the present values
    (ascending), and after a present value come the smaller ones and the
    missing ones (descending).
    """
    branches: list[dict[str, Any]] = []
    for index, (name, way) in enumerate(keys):
        value = values[index]
        if way == SortDirection.ASCENDING:
            step: dict[str, Any] = (
                {name: {"$ne": None}}
                if value is None
                else {name: {"$gt": value}}
            )
        elif value is None:
            continue
        else:
            step = {"$or": [{name: {"$lt": value}}, {name: None}]}
        # a sort value that is a document is compared as a document: with a
        # `$` key in its data it would run as an operator in a bare equality
        equal = [
            {keys[i][0]: {"$eq": values[i]}}
            if isinstance(values[i], Mapping)
            else {keys[i][0]: values[i]}
            for i in range(index)
        ]
        branches.append({"$and": [*equal, step]} if equal else step)
    return {"$or": branches} if branches else {"_id": {"$exists": False}}


# the largest limit: int64 is the largest number the database takes, and the
# page reads one row more than `limit` to know whether a next page exists
MAX_LIMIT = 2**63 - 2


def _is_int(value: Any) -> bool:
    """A whole number: a `bool` is not one here."""
    return isinstance(value, int) and not isinstance(value, bool)


def _single_values(keys: Keys, values: list[Any]) -> list[Any]:
    for (name, _), value in zip(keys, values, strict=True):
        if isinstance(value, list):
            _refuse_list(name)
    return values


async def paginate(
    query: FindMany[Any],
    *,
    limit: int,
    skip: int | None = None,
    cursor: str | None = None,
    after: Any = None,
    count: bool | None = None,
) -> Page[Any]:
    if not _is_int(limit) or not 1 <= limit <= MAX_LIMIT:
        raise QueryError(
            f"paginate: limit must be 1 or more, a whole number up to "
            f"{MAX_LIMIT}, got {limit!r}",
            hint=f"Pass limit=1 or more, at most {MAX_LIMIT} (the largest "
            "number the database takes, less the row that tells whether "
            "there is a next page).",
        )
    if skip is not None and (not _is_int(skip) or not 0 <= skip <= MAX_LIMIT):
        raise QueryError(
            f"paginate: skip must be 0 or more, a whole number up to "
            f"{MAX_LIMIT}, got {skip!r}",
            hint="Pass skip=0 or more, or leave skip out.",
        )
    chosen = [mode for mode in (skip, cursor, after) if mode is not None]
    if len(chosen) > 1:
        raise QueryError(
            "paginate: use one of skip=, cursor= and after=, not several",
            hint="Pass only one of skip=, cursor= and after=.",
        )
    offset = cursor is None and after is None
    keys = _sort_keys(query)
    _check_result_has(query, keys)
    if not offset:
        _check_keyset_sort(query, keys)
    total = None
    if count is True or (count is None and offset):
        # the window of the page replaces the skip and the limit of the query
        # (the last call wins), so the total counts every matching row
        total = await query._with_spec(
            query.spec.replace(cut=query.spec.cut.unordered())
        ).count()

    extra: dict[str, Any] | None = None
    if cursor is not None:
        extra = condition(
            keys, _single_values(keys, read_cursor(cursor, keys))
        )
    elif after is not None:
        extra = condition(
            keys,
            _single_values(keys, await values_after(query, keys, after)),
        )

    # skip and limit come from the checks of paginate above, not from skip()/limit()
    window = query._with_spec(
        query.spec.with_filter([extra] if extra else []).replace(
            cut=Cut(sort=tuple(keys), skip=skip or 0, limit=limit + 1)
        )
    )
    rows = await window.to_list()
    more = len(rows) > limit
    items = rows[:limit]
    return Page(
        items=items,
        total=total,
        limit=limit,
        skip=(skip or 0) if offset else None,
        next=make_cursor(items[-1], keys, query) if more else None,
        has_more=more,
    )
