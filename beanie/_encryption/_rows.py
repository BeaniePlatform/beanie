"""Encrypted fields in the rows of a Document.

The write path calls `encrypt_row` on the dict that goes to the database, the
read path calls `decrypt_row` on the dict that comes from it, and a filter
goes through `encrypt_filter`. In the model the value of such a field is a
`Sensitive`; in the row it is a `Binary` envelope (see `_backend`) of the
BSON of the value, so the type of the value is kept.

Only a field directly in the Document is covered in this version: `init`
refuses an encrypted field below it. The context of the authentication is
"Model.field", with the model of the top of the family, so a class and its
children read each other's rows.
"""

import dataclasses
import threading
import weakref
from collections.abc import Iterable, Mapping
from typing import Any, NoReturn

import bson
from bson import Binary
from pydantic import BaseModel

from beanie._encryption._backend import Algorithm, header_of, seal, unseal
from beanie._encryption._driver import DriverBackend, unwrap_context
from beanie._encryption._keys import derive
from beanie._encryption._queryable import add_queryable, seal_queryable
from beanie._odm import binding, process_state
from beanie._odm.fields.encrypted import (
    Encrypted,
    Keys,
    MongoAutomatic,
    MongoExplicit,
    MongoQueryable,
)
from beanie._odm.fields.sensitive import _stored_path, sensitive_fields
from beanie.exceptions import (
    ModelError,
    QueryError,
    StateError,
    StoredDataError,
    UpdateError,
    UsageError,
)

EQUALITY_OPERATORS = {"$eq": "==", "$ne": "!=", "$in": "in", "$nin": "not in"}
_LOGIC = ("$and", "$or", "$nor")


@dataclasses.dataclass(frozen=True)
class Place:
    """One encrypted field of a model."""

    field: str
    stored: str
    marker: Encrypted
    key_name: str
    context: str
    owner: str
    inner: Any = None


@dataclasses.dataclass(frozen=True)
class Plan:
    """The encrypted fields of a model: the places at the top level and the
    paths below it (refused at init)."""

    places: tuple[Place, ...]
    nested: tuple[str, ...]
    by_stored: Mapping[str, Place]
    sealed: tuple[Place, ...] = ()
    opened: tuple[Place, ...] = ()


_NONE = Plan((), (), {})
_plans: "weakref.WeakKeyDictionary[type, Plan]" = weakref.WeakKeyDictionary()
_keys: "weakref.WeakKeyDictionary[type, _Registered]" = (
    weakref.WeakKeyDictionary()
)
_lock = threading.Lock()


class _Registered:
    """The keys given to `init_beanie` for a model, with the keys derived
    from them (a derivation is made once for one algorithm, name and
    version)."""

    __slots__ = ("auto_decrypt", "cache", "driver", "keys")

    def __init__(
        self,
        keys: Keys,
        driver: DriverBackend | None,
        *,
        auto_decrypt: bool = False,
    ) -> None:
        self.keys = keys
        self.driver = driver
        self.auto_decrypt = auto_decrypt
        self.cache: dict[tuple[str, str, int], bytes] = {}

    def key(self, algorithm: Algorithm, name: str, version: int) -> bytes:
        token = (type(algorithm).__name__, name, version)
        found = self.cache.get(token)
        if found is None:
            found = self.cache[token] = derive(
                self.keys, algorithm, name, version
            )
        return found


def registered_keys(model: type) -> Keys | None:
    """The `Keys` registered for `model` by `init_beanie`, or None."""
    with _lock:
        found = _keys.get(model)
    return found.keys if found is not None else None


def _owner_of(model: type) -> str:
    root = model
    while (parent := binding.family_of(root).parent) is not None:
        root = parent
    return root.__name__


def plan_of(model: type[BaseModel]) -> Plan:
    """What `model` has encrypted. The answer is kept once the model is
    ready."""
    cached = _plans.get(model)
    if cached is not None:
        return cached
    try:
        marks = sensitive_fields(model)
    except ModelError as error:
        raise ModelError(
            f"{model.__name__}: {error.message}", hint=error.beanie_hint
        ) from None
    encrypted = {
        path: (marker, mark)
        for path, mark in marks.items()
        if (marker := mark.marker) is not None
    }
    if not encrypted:
        _plans[model] = _NONE
        return _NONE
    owner = _owner_of(model)
    places = []
    nested = []
    for path, (marker, mark) in encrypted.items():
        if "." in path:
            nested.append(path)
            continue
        stored = _stored_path(model, [path]) or path
        places.append(
            Place(
                field=path,
                stored=stored,
                marker=marker,
                key_name=marker.key or f"{owner}.{path}",
                context=f"{owner}.{path}",
                owner=owner,
                inner=mark.inner,
            )
        )
    sealed = tuple(
        place
        for place in places
        if not isinstance(place.marker.algorithm, MongoAutomatic)
    )
    opened = tuple(
        place
        for place in sealed
        if not isinstance(place.marker.algorithm, MongoQueryable)
    )
    plan = Plan(
        tuple(places),
        tuple(nested),
        {place.stored: place for place in sealed},
        sealed,
        opened,
    )
    _plans[model] = plan
    return plan


def forget(model: type) -> None:
    """Forget the plan and the keys of a model (its settings changed or a
    failed init puts it back)."""
    with _lock:
        _plans.pop(model, None)
        _keys.pop(model, None)


def register(
    model: type,
    keys: Keys,
    driver: DriverBackend | None = None,
    *,
    auto_decrypt: bool = False,
) -> None:
    """Remember the keys `init_beanie` was given for `model`, and the
    backend of its `MongoExplicit` fields when it has some."""
    with _lock:
        _keys[model] = _Registered(keys, driver, auto_decrypt=auto_decrypt)


def _forget_classes(classes: set[type]) -> None:
    for model in classes:
        forget(model)


process_state.register(
    "beanie/_encryption/_rows.py:_keys", _keys.clear, _forget_classes
)
process_state.register(
    "beanie/_encryption/_rows.py:_plans", _plans.clear, _forget_classes
)


def _registered(model: type) -> _Registered:
    registered = _keys.get(model)
    if registered is None:
        raise StateError(
            f"{model.__name__} has encrypted fields, but init_beanie was "
            "not given keys for it",
            hint="Call init_beanie(..., keys=Keys(root=...)).",
        )
    return registered


def _driver_of(registered: _Registered, place: Place) -> DriverBackend:
    if registered.driver is None:
        kind = type(place.marker.algorithm).__name__
        raise StateError(
            f"{place.owner}.{place.field} is a {kind} field, but its "
            "key vault was not loaded",
            hint="Call init_beanie(..., keys=Keys(root=...)) with the model.",
        )
    return registered.driver


def _plain_of(value: Any) -> bytes:
    return bson.encode({"v": value})


def has_queryable(model: type[BaseModel]) -> bool:
    """True when `model` has a queryable field. A model that cannot be read
    here says no: init refuses it with its own error a moment later."""
    try:
        places = plan_of(model).places
    except ModelError:
        return False
    return any(isinstance(p.marker.algorithm, MongoQueryable) for p in places)


def seal_value(model: type, place: Place, value: Any) -> Binary:
    """The envelope of one value of one field."""
    registered = _registered(model)
    algorithm = place.marker.algorithm
    if isinstance(algorithm, MongoQueryable):
        return seal_queryable(_driver_of(registered, place), place, value)
    if isinstance(algorithm, MongoExplicit):
        return _driver_of(registered, place).seal(
            place.key_name, place.context, value
        )
    if isinstance(algorithm, MongoAutomatic):
        raise StateError(
            f"{place.owner}.{place.field} is a MongoAutomatic field: the "
            "driver encrypts it, Beanie does not",
            hint="Write the plain value through a client built with "
            "auto_encryption_opts.",
        )
    key = registered.key(algorithm, place.key_name, 0)
    return Binary(
        seal(
            algorithm,
            key,
            place.key_name,
            place.context,
            _plain_of(value),
        )
    )


def open_value(model: type, place: Place, stored: Any) -> Any:
    """The value inside the envelope of one field. A value that is not an
    envelope, another algorithm than the field declares, or a wrong key or
    field is a StoredDataError without the value."""
    where = f"{place.owner}.{place.field}"
    if isinstance(place.marker.algorithm, MongoExplicit):
        registered = _registered(model)
        if (
            registered.auto_decrypt
            and isinstance(stored, dict)
            and set(stored) == {"c", "v"}
        ):
            return unwrap_context(where, place.field, place.context, stored)
        if not isinstance(stored, bytes | Binary):
            raise StoredDataError(
                f"{where} is stored without encryption",
                hint="The value was written outside Beanie or before the field "
                "was encrypted: encrypt it by writing the document again.",
                field=place.field,
            )
        return _driver_of(registered, place).unseal(
            where, place.field, place.context, stored
        )
    if not isinstance(stored, bytes | Binary):
        raise StoredDataError(
            f"{where} is stored without encryption",
            hint="The value was written outside Beanie or before the field "
            "was encrypted: encrypt it by writing the document again.",
            field=place.field,
        )
    registered = _registered(model)
    if isinstance(stored, Binary) and stored.subtype == 6:
        raise StoredDataError(
            f"{where} is stored with the driver encryption, but the field "
            f"says {place.marker.algorithm.name}",
            hint="Change the algorithm back, or migrate the stored values.",
            field=place.field,
        )
    envelope = bytes(stored)
    header = header_of(envelope)
    if header.algorithm != place.marker.algorithm:
        raise StoredDataError(
            f"{where} is stored with {header.algorithm.name}, but the "
            f"field says {place.marker.algorithm.name}",
            hint="Change the algorithm back, or migrate the stored values.",
            field=place.field,
        )
    plain = unseal(
        envelope,
        lambda name, version: registered.key(header.algorithm, name, version),
        place.context,
    )
    return bson.decode(plain)["v"]


def encrypt_row(model: type, row: dict[str, Any]) -> dict[str, Any]:
    """`row` with every encrypted field of `model` sealed (the same dict)."""
    plan = plan_of(model)
    for place in plan.sealed:
        value = row.get(place.stored)
        if value is not None:
            row[place.stored] = seal_value(model, place, value)
        elif isinstance(place.marker.algorithm, MongoQueryable):
            # the server takes an encrypted value or none: a null is refused
            row.pop(place.stored, None)
    return row


def decrypt_row(model: type, data: Any) -> Any:
    """`data` with every encrypted field of `model` opened (a copy when
    something changed)."""
    plan = plan_of(model)
    if not plan.opened or not isinstance(data, dict):
        return data
    opened = data
    for place in plan.opened:
        value = data.get(place.stored)
        if value is None:
            continue
        if opened is data:
            opened = dict(data)
        opened[place.stored] = open_value(model, place, value)
    return opened


def _sealed_filter_value(model: type, place: Place, value: Any) -> Any:
    return value if value is None else seal_value(model, place, value)


def _condition(model: type, place: Place, value: Any) -> Any:
    where = f"{place.owner}.{place.field}"
    if place.marker.algorithm.name != "AesSiv":
        raise QueryError(
            f"{where} is encrypted with {place.marker.algorithm.name}, "
            "which cannot be searched",
            hint="Search needs a field encrypted with AesSiv (equality): "
            "Encrypted(AesSiv()).",
        )
    if not (isinstance(value, Mapping) and value):
        return _sealed_filter_value(model, place, value)
    if not all(isinstance(key, str) and key.startswith("$") for key in value):
        return _sealed_filter_value(model, place, value)
    allowed = ", ".join(EQUALITY_OPERATORS.values())
    out: dict[str, Any] = {}
    for operator, operand in value.items():
        if operator not in EQUALITY_OPERATORS:
            raise QueryError(
                f"{where} is encrypted: the operator {operator} cannot be "
                f"used on it (allowed: {allowed})",
                hint="Search an encrypted field by equality: ==, !=, "
                "In(...) or NotIn(...).",
            )
        if operator in ("$in", "$nin"):
            out[operator] = [
                _sealed_filter_value(model, place, item) for item in operand
            ]
        else:
            out[operator] = _sealed_filter_value(model, place, operand)
    return out


def encrypt_filter(model: type, query: Any) -> Any:
    """The filter with the values compared to an encrypted field sealed, or
    a QueryError for what cannot be compared."""
    plan = plan_of(model)
    if not plan.sealed or not isinstance(query, dict):
        return query
    if _has_expr(query) and _queryable_owner(model) is not None:
        _refuse_expr(model)
    out: dict[str, Any] = {}
    for key, value in query.items():
        if key in _LOGIC and isinstance(value, list):
            parts = [encrypt_filter(model, part) for part in value]
            # the conditions of a queryable range field are already in $and
            out[key] = [*out.get(key, []), *parts] if key == "$and" else parts
            continue
        place = plan.by_stored.get(key)
        if place is None:
            out[key] = value
        elif isinstance(place.marker.algorithm, MongoQueryable):
            add_queryable(
                _driver_of(_registered(model), place), place, value, out
            )
        else:
            out[key] = _condition(model, place, value)
    return out


def _is_envelope(value: Any) -> bool:
    """Whether `value` is the sealed form of a field (the row of `save()`
    carries these): bytes that start like an envelope of this backend."""
    if not isinstance(value, bytes | Binary):
        return False
    if isinstance(value, Binary) and value.subtype == 6:
        return True  # the ciphertext of the driver
    try:
        header_of(bytes(value))
    except StoredDataError:
        return False
    return True


def _plain_paths(body: Mapping[Any, Any]) -> list[str]:
    """The paths of an operator that are given a value that is not a sealed
    envelope or a null."""
    return [
        str(path)
        for path, value in body.items()
        if value is not None and not _is_envelope(value)
    ]


# the stages of an update pipeline that can write a field without naming it
_WRITING_STAGES = ("$replaceWith", "$replaceRoot", "$project")


def _refuse_path(plan: Plan, path: str) -> None:
    place = plan.by_stored.get(path.split(".")[0])
    if place is not None:
        raise UpdateError(
            f"{place.owner}.{place.field} is encrypted: an update operator "
            "would write the plain value",
            hint="Assign the value to the field and call save() (or "
            "replace()): those encrypt it.",
        )


def refuse_encrypted_update(model: type, query: Any) -> None:
    """An update that could write the plain value of an encrypted field is
    refused: an operator on its path, `$rename` from or to it, and the
    pipeline stages that rebuild the document."""
    plan = plan_of(model)
    if not plan.sealed:
        return
    if isinstance(query, dict):
        for operator, body in query.items():
            if not isinstance(body, Mapping) or operator == "$unset":
                continue
            paths = _plain_paths(body)
            if operator == "$rename":
                paths = [*map(str, body), *map(str, body.values())]
            for path in paths:
                _refuse_path(plan, path)
    elif isinstance(query, list):
        for stage in query:
            if not isinstance(stage, Mapping):
                continue
            for operator, body in stage.items():
                if operator in _WRITING_STAGES:
                    raise UpdateError(
                        f"{operator} in an update of "
                        f"{plan.sealed[0].owner} can write an encrypted "
                        "field with a plain value",
                        hint="Use $set for the other fields, or assign the "
                        "values and call save(): the encrypted fields are "
                        "sealed there.",
                    )
                if operator in ("$set", "$addFields") and isinstance(
                    body, Mapping
                ):
                    for path in _plain_paths(body):
                        _refuse_path(plan, path)


def refuse_returned_update(model: type, after: bool) -> None:
    """An update that gives back the new document (`update()` with the
    default response) is a findAndModify with `new: true`, which the server
    refuses on a collection with Queryable Encryption."""
    if not after:
        return
    for place in plan_of(model).sealed:
        if isinstance(place.marker.algorithm, MongoQueryable):
            raise UpdateError(
                f"{place.owner} has Queryable Encryption fields: the "
                "server refuses an update that returns the new document",
                hint="Write a new document with insert(), change one that "
                "exists with replace() (it sends the whole document), or "
                "call update() with response_type="
                "UpdateResponse.OLD_DOCUMENT or UPDATE_RESULT.",
            )


def _queryable_owner(model: type) -> str | None:
    for place in plan_of(model).sealed:
        if isinstance(place.marker.algorithm, MongoQueryable):
            return place.owner
    return None


def has_queryable_fields(model: type) -> bool:
    """Whether the collection of the model has Queryable Encryption fields."""
    return _queryable_owner(model) is not None


def _queryable_paths(model: type) -> dict[str, Place]:
    return {
        place.stored: place
        for place in plan_of(model).sealed
        if isinstance(place.marker.algorithm, MongoQueryable)
    }


def refuse_queryable_sort(
    model: type, keys: Iterable[tuple[str, Any]]
) -> None:
    """A sort on a queryable field would order the ciphertext, and so give a
    wrong order without a word."""
    paths = _queryable_paths(model)
    for name, _ in keys:
        place = paths.get(name)
        if place is not None:
            raise QueryError(
                f"{place.owner}.{place.field} is a Queryable Encryption "
                "field: a sort on it would order the ciphertext",
                hint="Search the field with find(...) and sort the result in "
                "your code, or sort on a field that is not encrypted.",
            )


def _mentions(
    value: Any, paths: Mapping[str, Place], keys: bool = True
) -> Place | None:
    """The first queryable field that a stage names: as a key where a key is
    a field (the top of the stage, and inside an operator such as `$and`),
    or as a '$field' text at any depth. A key of a nested value is a key of
    a value (a dict field with the same name), not a field."""
    if isinstance(value, Mapping):
        for key, inner in value.items():
            name = str(key)
            if keys and name.split(".")[0] in paths:
                return paths[name.split(".")[0]]
            found = _mentions(inner, paths, keys and name.startswith("$"))
            if found is not None:
                return found
    elif isinstance(value, list | tuple):
        for inner in value:
            found = _mentions(inner, paths, keys)
            if found is not None:
                return found
    elif isinstance(value, str) and value.startswith("$"):
        return paths.get(value[1:].split(".")[0])
    return None


def _has_expr(value: Any) -> bool:
    if isinstance(value, Mapping):
        return any(
            key == "$expr" or _has_expr(inner) for key, inner in value.items()
        )
    if isinstance(value, list | tuple):
        return any(_has_expr(inner) for inner in value)
    return False


def _refuse_expr(model: type) -> NoReturn:
    raise QueryError(
        f"{_queryable_owner(model)} has Queryable Encryption fields: a "
        "$expr cannot compare them",
        hint="Search a queryable field with find(Model.field == value) and "
        "leave $expr for fields that are not encrypted.",
    )


_COMPARING_STAGES = (
    "$match",
    "$sort",
    "$group",
    "$bucket",
    "$bucketAuto",
    "$setWindowFields",
)


def refuse_queryable_pipeline(model: type, stages: Iterable[Any]) -> None:
    """A raw stage that compares, sorts or groups on a queryable field would
    work on the ciphertext and answer wrong without a word, and a `$expr`
    cannot see inside it. The stages after a `$project` that drops the field
    are not looked at: the check is the one of the model that is read."""
    paths = _queryable_paths(model)
    if not paths:
        return
    for stage in stages:
        if not isinstance(stage, Mapping):
            continue
        if _has_expr(stage):
            _refuse_expr(model)
        for operator, body in stage.items():
            place = (
                _mentions(body, paths)
                if operator in _COMPARING_STAGES
                else None
            )
            if place is not None:
                raise QueryError(
                    f"{place.owner}.{place.field} is a Queryable Encryption "
                    f"field: a {operator} stage on it works on the "
                    "ciphertext",
                    hint="Search the field with find(Model.field == value) "
                    "and leave the stages for fields that are not "
                    "encrypted.",
                )


def refuse_queryable_many(model: type) -> None:
    """An update of many documents is refused by the server on a collection
    with Queryable Encryption (code 6371503)."""
    owner = _queryable_owner(model)
    if owner is not None:
        raise UpdateError(
            f"{owner} has Queryable Encryption fields: the server refuses "
            "an update of many documents",
            hint="Update the documents one at a time: find_one(...) and "
            "update(...), or replace() of each document.",
        )


def refuse_queryable_bulk(model: type) -> None:
    """A BulkWriter is refused by the server on a collection with Queryable
    Encryption (bulkWrite does not run with encryption)."""
    owner = _queryable_owner(model)
    if owner is not None:
        raise UsageError(
            f"{owner} has Queryable Encryption fields: the server refuses "
            "bulk writes on its collection",
            hint="Write the documents one at a time (insert(), replace()), "
            "or with insert_many(), outside a BulkWriter.",
        )


def check_driver_key(model: type, place: Place) -> None:
    """Open the data key of a driver field with the keys of `init_beanie`."""
    _driver_of(_registered(model), place).check_key(place.key_name)
