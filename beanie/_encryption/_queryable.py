"""Queryable Encryption, explicit.

`Encrypted(MongoQueryable(...))` fields: what the field declares for the
server (`encryptedFields`), how a value and a query are sealed for it, and
what is checked about the model and the collection at init. The values and
payloads are made by libmongocrypt in `_driver`; the server needs the
collection made with `encryptedFields` before the first write, and a client
built with `auto_encryption_opts`, which the driver uses to read the
`encryptedFields` from the server and to decrypt what it reads.
"""

import secrets
from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any

import bson
from bson import Binary, Int64
from pymongo.errors import PyMongoError

from beanie._encryption._driver import (
    CONTENTION,
    DriverBackend,
)
from beanie._odm.fields.encrypted import MongoQueryable, QueryRange, Search
from beanie._odm.utils.typing import unwrap_optional
from beanie.exceptions import (
    InitError,
    ModelError,
    QueryError,
    StateError,
    UsageError,
)

_INT32 = 2**31


def bson_type_of(inner: Any, kind: Search | QueryRange) -> str | None:
    """The `bsonType` the server stores for a field of type `inner` that
    answers `kind`, or None when this kind cannot be used on that type."""
    inner = unwrap_optional(inner) or inner
    if isinstance(kind, QueryRange):
        if inner is int:
            low, high = kind.min, kind.max
            if (
                isinstance(low, int)
                and isinstance(high, int)
                and abs(low) < _INT32
                and abs(high) < _INT32
            ):
                return "int"
            return "long"
        if inner is datetime:
            return "date"
        return None
    if inner is str:
        return "string"
    if inner is int:
        return "long"
    if inner is datetime:
        return "date"
    return None


def typed(value: Any, bson_type: str) -> Any:
    """`value` as the BSON type the field is declared with (an int of a
    `long` field is an Int64: libmongocrypt compares the types)."""
    if (
        bson_type == "long"
        and isinstance(value, int)
        and not isinstance(value, bool)
    ):
        return Int64(value)
    return value


def range_options(kind: QueryRange, bson_type: str) -> bytes:
    """The options of a range payload (the bounds as the BSON type of the
    field, the sparsity as an Int64)."""
    return bson.encode(
        {
            "min": typed(kind.min, bson_type),
            "max": typed(kind.max, bson_type),
            "sparsity": Int64(1),
            "trimFactor": 1,
        }
    )


def _kind_of(place: Any) -> Search | QueryRange:
    algorithm = place.marker.algorithm
    if not isinstance(algorithm, MongoQueryable):
        raise StateError(
            f"{place.owner}.{place.field} is not a queryable field",
            hint="Only Encrypted(MongoQueryable(...)) fields are searched "
            "this way.",
        )
    return algorithm.kind


def _bson_type(place: Any) -> str:
    bson_type = bson_type_of(place.inner, _kind_of(place))
    if bson_type is None:
        raise ModelError(
            f"{place.owner}.{place.field}: {_describe(place)} cannot be "
            "used on this type",
            hint="A QueryRange field is an int or a datetime; an "
            "equality field is a str, an int or a datetime.",
        )
    return bson_type


def _describe(place: Any) -> str:
    kind = _kind_of(place)
    if isinstance(kind, QueryRange):
        return f"QueryRange({kind.min!r}, {kind.max!r})"
    return "Search.EQUALITY"


def probe_of(place: Any) -> Any:
    """A value of the field for the probe of init."""
    kind = _kind_of(place)
    if isinstance(kind, QueryRange):
        return kind.min
    inner = unwrap_optional(place.inner) or place.inner
    if inner is int:
        return 1
    if inner is datetime:
        return datetime(2000, 1, 1)
    return "beanie-probe-" + secrets.token_hex(4)


def check_place(place: Any) -> None:
    """The type of the field must suit the kind of search."""
    _bson_type(place)


def seal_queryable(driver: DriverBackend, place: Any, value: Any) -> Binary:
    """The payload stored for a value of a queryable field."""
    kind = _kind_of(place)
    bson_type = _bson_type(place)
    options: dict[str, Any] = {}
    algorithm = "Indexed"
    if isinstance(kind, QueryRange):
        algorithm = "Range"
        options["range_opts"] = range_options(kind, bson_type)
    try:
        payload = driver.queryable(
            place.key_name, {"v": typed(value, bson_type)}, algorithm, options
        )
    except StateError:
        raise UsageError(
            f"{place.owner}.{place.field}: the value cannot be stored: "
            f"it is outside {_describe(place)} or not of the type of the "
            "field",
            hint="Keep the value inside the bounds of the field. They are "
            "set when the collection is made and cannot change.",
        ) from None
    return Binary(bytes(payload), 6)


_OPERATORS = {"$gt": ">", "$gte": ">=", "$lt": "<", "$lte": "<="}


def _refuse(place: Any, operator: str) -> QueryError:
    kind = _kind_of(place)
    allowed = "==, <, <=, >, >=" if isinstance(kind, QueryRange) else "=="
    return QueryError(
        f"{place.owner}.{place.field} is encrypted for search "
        f"({_describe(place)}): the operator {operator} cannot be used on "
        f"it (allowed: {allowed})",
        hint=(
            "A queryable field answers equality and ranges."
            if isinstance(kind, QueryRange)
            else "A queryable field answers equality only; declare a QueryRange "
            "for ranges."
        ),
    )


def _suits(value: Any, bson_type: str) -> bool:
    if bson_type == "string":
        return isinstance(value, str)
    if bson_type == "date":
        return isinstance(value, datetime)
    return isinstance(value, int) and not isinstance(value, bool)


def _conditions(place: Any, value: Any) -> list[tuple[str, Any]]:
    """The (operator, operand) pairs of the condition on the field."""
    plain = not (
        isinstance(value, Mapping)
        and value
        and all(isinstance(k, str) and k.startswith("$") for k in value)
    )
    pairs = [("$eq", value)] if plain else list(value.items())
    kind = _kind_of(place)
    for operator, operand in pairs:
        ok = operator == "$eq" or (
            isinstance(kind, QueryRange) and operator in _OPERATORS
        )
        if not ok:
            raise _refuse(place, _OPERATORS.get(operator, operator))
        if operand is None:
            raise QueryError(
                f"{place.owner}.{place.field} cannot be compared with None",
                hint="A queryable field is searched with a value.",
            )
        if not _suits(operand, _bson_type(place)):
            raise QueryError(
                f"{place.owner}.{place.field} is searched with a value of "
                f"another type than the field ({type(operand).__name__})",
                hint="A query payload of the wrong type finds nothing and "
                "raises no error, so Beanie refuses it: search with a "
                "value of the type of the field.",
            )
    return pairs


def add_queryable(
    driver: DriverBackend, place: Any, value: Any, out: dict[str, Any]
) -> None:
    """Put the encrypted condition on a queryable field into the filter."""
    kind = _kind_of(place)
    bson_type = _bson_type(place)
    pairs = _conditions(place, value)
    try:
        if isinstance(kind, QueryRange):
            parts: list[dict[str, Any]] = []
            for operator, operand in pairs:
                if operator == "$eq":
                    parts.append({"$gte": typed(operand, bson_type)})
                    parts.append({"$lte": typed(operand, bson_type)})
                else:
                    parts.append({operator: typed(operand, bson_type)})
            expression = driver.queryable(
                place.key_name,
                {"v": {"$and": [{place.stored: part} for part in parts]}},
                "Range",
                {
                    "query_type": "range",
                    "range_opts": range_options(kind, bson_type),
                    "is_expression": True,
                },
            )
            out["$and"] = [*out.get("$and", []), expression]
            return
        out[place.stored] = driver.queryable(
            place.key_name,
            {"v": typed(pairs[0][1], bson_type)},
            "Indexed",
            {"query_type": "equality"},
        )
    except StateError:
        raise QueryError(
            f"{place.owner}.{place.field}: the value cannot be searched: "
            f"it is outside {_describe(place)} or not of the type of the "
            "field",
            hint="Search with a value of the type of the field, inside its "
            "bounds.",
        ) from None


def encrypted_fields(
    places: Iterable[Any], driver: DriverBackend
) -> dict[str, Any]:
    """The `encryptedFields` of a collection for the queryable fields of a
    model, with the ids of their data keys."""
    fields = []
    for place in places:
        kind = _kind_of(place)
        bson_type = _bson_type(place)
        queries: dict[str, Any] = {"contention": Int64(CONTENTION)}
        if isinstance(kind, QueryRange):
            queries.update(
                queryType="range",
                min=typed(kind.min, bson_type),
                max=typed(kind.max, bson_type),
                sparsity=Int64(1),
                trimFactor=1,
            )
        else:
            queries["queryType"] = "equality"
        fields.append(
            {
                "path": place.stored,
                "bsonType": bson_type,
                "keyId": driver.key_id(place.key_name),
                "queries": queries,
            }
        )
    return {"fields": fields}


def _differences(wanted: dict[str, Any], found: dict[str, Any]) -> list[str]:
    """The paths whose declaration in the collection is not the one of the
    model."""
    have = {f["path"]: f for f in found.get("fields", [])}
    out = []
    for field in wanted["fields"]:
        path = field["path"]
        other = have.pop(path, None)
        if other is None:
            out.append(path)
            continue
        same = (
            other.get("bsonType") == field["bsonType"]
            and other.get("keyId") == field["keyId"]
            and all(
                other.get("queries", {}).get(key) == value
                for key, value in field["queries"].items()
            )
        )
        if not same:
            out.append(path)
    return [*out, *have]


async def check_collection(
    model: Any, places: list[Any], driver: DriverBackend
) -> dict[str, Any] | None:
    """Check the collection of `model` before anything is made: the
    `encryptedFields` to make it with, or None when it exists and was made
    for these fields. A plain collection cannot become a queryable one: the
    data is copied to a new collection."""
    database = model.get_pymongo_database()
    name = model.get_pymongo_collection().name
    wanted = encrypted_fields(places, driver)
    listing = await database.command("listCollections", filter={"name": name})
    batch = listing["cursor"]["firstBatch"]
    where = f"{places[0].owner} ({database.name}.{name})"
    if not batch:
        return wanted
    found = batch[0].get("options", {}).get("encryptedFields")
    if found is None:
        raise InitError(
            f"{where} exists as a plain collection: a plain collection "
            "cannot become a queryable one",
            hint="Copy its documents into a new collection made by "
            "init_beanie (a new name in Settings) and drop the old one "
            "when the copy is checked.",
        )
    different = _differences(wanted, found)
    if different:
        raise InitError(
            f"{where} was made for other encrypted fields: "
            + ", ".join(different),
            hint="The fields, their kinds, bounds and keys of a queryable "
            "collection cannot change. Copy the documents into a new "
            "collection that is made for the model.",
        )
    return None


async def make_collection(model: Any, wanted: dict[str, Any]) -> None:
    """Make the collection of `model` with its `encryptedFields`."""
    database = model.get_pymongo_database()
    name = model.get_pymongo_collection().name
    try:
        await database.create_collection(name, encryptedFields=wanted)
    except PyMongoError as error:
        raise InitError(
            f"{database.name}.{name}: the collection with encrypted fields "
            f"could not be made ({type(error).__name__})",
            hint="Queryable Encryption needs a replica set or a sharded "
            "cluster (MongoDB 7.0 or later, 8.0 for ranges) and the right "
            "to create collections.",
        ) from error
