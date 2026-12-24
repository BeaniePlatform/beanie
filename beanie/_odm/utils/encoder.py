"""The Python side of the encoder.

The walk over a value is written in Rust (`beanie_core`). This module owns
what only Beanie knows and gives it to the module once: the table of scalar
types and what each becomes, the classes the module has to recognise, the
description of a Document class and the two error classes.
"""

import collections.abc
import dataclasses as dc
import datetime
import decimal
import enum
import ipaddress
import pathlib
import re
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping
from typing import TYPE_CHECKING, Any, get_args

import bson
import pydantic
import pydantic_core
from pydantic import BaseModel, RootModel

from beanie._codec.ids import replace_dbref_id
from beanie._odm import binding
from beanie._odm.fields.sensitive_value import Sensitive
from beanie._odm.stored_keys import DELETED_FIELD, StoredKey
from beanie._odm.utils.core_loader import load_core
from beanie._odm.utils.error_context import with_place
from beanie._odm.utils.stored_walk import check_written_row
from beanie._structure import (
    holds_fields,
    pydantic_fields,
    structure_fields,
    written_fields,
)
from beanie.exceptions import (
    DocumentNotSavedError,
    ModelError,
    NestingTooDeepError,
)

if TYPE_CHECKING:
    import beanie

Converter = Callable[[Any], Any]

# beanie-core is required: load_core() raises ImportError with the install
# command when it is missing or of the wrong version
beanie_core: Any = load_core()
# a snapshot made without an encoder (`Snapshot.from_dict`) raises Beanie errors
beanie_core.set_snapshot_errors(ModelError, NestingTooDeepError)

_NATIVE: Any = None
_SNAPSHOT: Any = None


def _regex_of(pattern: "re.Pattern[Any]") -> bson.Regex:
    """The stored regex of a compiled pattern. A stored regex has no ASCII
    flag, so a pattern with `re.ASCII` (a text pattern would read back as a
    Unicode pattern, a bytes pattern without the flag) is refused, wherever
    the pattern stands (a document, an update value, a query)."""
    if pattern.flags & re.ASCII:
        raise ModelError(
            "Cannot write a pattern with re.ASCII: a stored regex has no "
            "ASCII flag, so the flag would be lost and the pattern would "
            "read back unequal (a text pattern with UNICODE, where `\\w` "
            "matches more letters).",
            hint="Pass a pattern without re.ASCII and write the class you "
            "mean, for example `[a-zA-Z0-9_]` instead of `\\w`.",
        )
    return bson.Regex.from_native(pattern)


def _encode_dbref(ref: bson.DBRef) -> bson.DBRef:
    """Encode a `DBRef`'s `$id` through the native encoder so non-native BSON
    types such as `UUID` and `Decimal` become BSON-serializable values."""
    encoded_id = native_encoder().encode(ref.id)
    if encoded_id is ref.id:
        return ref
    return replace_dbref_id(ref, encoded_id)


def _scalar_table() -> list[tuple[type, str, Any]]:
    """The scalar types and what each becomes, in a fixed order:
    the first row that a type fits decides. An action is "keep",
    "text" (`str(value)`), "attr" (an attribute), "method" (a call without
    arguments), "call" (a Python callable), "decimal", "date", "enum" or "unwrap"
    (the value of a wrapper such as `Sensitive`)."""
    from beanie._odm.fields import FieldRef, Link

    binary = bson.Binary

    def secret_bytes(value: pydantic.SecretBytes) -> bson.Binary:
        return binary(value.get_secret_value())

    keep: list[type] = [
        type(None),
        str,
        int,
        float,
        datetime.datetime,
        bson.Binary,
        bson.Decimal128,
        bson.MaxKey,
        bson.MinKey,
        bson.ObjectId,
        bson.Regex,
        bson.Timestamp,
        bson.DatetimeMS,
    ]
    text: list[type] = [
        ipaddress.IPv4Address,
        ipaddress.IPv4Interface,
        ipaddress.IPv4Network,
        ipaddress.IPv6Address,
        ipaddress.IPv6Interface,
        ipaddress.IPv6Network,
        pathlib.PurePath,
        pydantic_core.Url,
        pydantic.AnyUrl,
        FieldRef,
    ]
    # An Enum member is its value, also when the class is a str or an int
    # as well (StrEnum, IntEnum): so this row comes before every other.
    rows: list[tuple[type, str, Any]] = [(enum.Enum, "enum", None)]
    rows += [(ty, "keep", None) for ty in keep]
    rows += [(ty, "text", None) for ty in text]
    rows += [
        (pydantic.SecretBytes, "call", secret_bytes),
        (pydantic.SecretStr, "method", "get_secret_value"),
        (bytes, "call", binary),
        (bytearray, "call", binary),
        (memoryview, "call", binary),
        (decimal.Decimal, "decimal", None),
        (uuid.UUID, "call", binary.from_uuid),
        (re.Pattern, "call", _regex_of),
        (datetime.date, "date", None),
        (datetime.time, "method", "isoformat"),
        (datetime.timedelta, "method", "total_seconds"),
        (bson.DBRef, "call", _encode_dbref),
        (Link, "unwrap", "to_ref"),
        (Sensitive, "unwrap", "reveal"),
    ]
    return rows


def _describe(
    cls: Any,
) -> tuple[str, str | None, dict[str, str], Any, bool, str]:
    """Describe a Document class for the encoder: how its class id is written
    (the key and the value, if any), which fields are links and of what kind,
    the custom encoders in its settings, whether it keeps revisions and the key
    the revision is stored under."""
    from beanie._odm.fields.link import require_collection

    settings = cls.beanie_model.settings
    value = binding.family_of(cls).class_id
    kinds: dict[str, str] = {}
    for name, info in (binding.link_fields_of(cls) or {}).items():
        if info.link_type.is_back:
            # a back link is never stored, but its target class must be ready
            # when the document is written, the same as for a `Link`;
            # this raises while it is not
            require_collection(info.document_class)
            kinds[name] = "back"
        elif info.link_type.is_list:
            kinds[name] = "list"
        else:
            kinds[name] = "direct"
    return (
        settings.class_key,
        value,
        kinds,
        settings.bson_encoders or {},
        bool(settings.use_revision),
        binding.key_of(cls, StoredKey.REVISION),
    )


def build_native_encoder() -> Any:
    """A native encoder with the table, the classes and the description of
    Beanie. It raises `ModelError` and `NestingTooDeepError`."""
    from beanie._odm.fields import Link
    from beanie.documents import Document

    classes = {
        "document": Document,
        "model": BaseModel,
        "root_model": RootModel,
        "mapping": collections.abc.Mapping,
        "iterable": collections.abc.Iterable,
        "enum": enum.Enum,
        "link": Link,
        "datetime": datetime.datetime,
        "is_dataclass": dc.is_dataclass,
        "fields": written_fields,
    }
    return beanie_core.Encoder(
        _scalar_table(),
        classes,
        _describe,
        ModelError,
        NestingTooDeepError,
    )


def native_encoder() -> Any:
    """The one shared native encoder, made on first use."""
    global _NATIVE, _SNAPSHOT
    if _NATIVE is None:
        _NATIVE = build_native_encoder()
        _SNAPSHOT = _NATIVE.snapshot
    return _NATIVE


def take_snapshot(document: Any, keep_nulls: bool) -> Any:
    """The snapshot of a document, made by the shared native encoder."""
    try:
        if _SNAPSHOT is None:
            return native_encoder().snapshot(document, keep_nulls)
        return _SNAPSHOT(document, keep_nulls)
    except ModelError as error:
        _in_document(error, document, exclude=None, keep_nulls=keep_nulls)
        raise


def forget_native_plans(cls: Any) -> None:
    """Forget what the module learned about one class."""
    if _NATIVE is not None:
        _NATIVE.forget(cls)


def _models_below(annotation: Any, seen: set[Any]) -> Iterable[Any]:
    """The pydantic models and dataclasses that an annotation names, also
    inside lists, dicts, unions and other generics."""
    if holds_fields(annotation):
        if annotation not in seen:
            seen.add(annotation)
            yield annotation
        return
    for argument in get_args(annotation):
        yield from _models_below(argument, seen)


def _held_models(cls: Any) -> Iterator[tuple[Any, str]]:
    """The class and every model it holds, each with the words that say where
    it is: `Order` or `Order holds Address`."""
    seen: set[Any] = {cls}
    pending: list[Any] = [cls]
    while pending:
        model = pending.pop()
        yield (
            model,
            cls.__name__
            if model is cls
            else f"{cls.__name__} holds {model.__name__}",
        )
        for annotation in structure_fields(model)[0].values():
            pending.extend(_models_below(annotation, seen))


def check_no_exclude_if(cls: Any) -> None:
    """A class that has a `Field(exclude_if=...)`, itself or in a model it
    holds, is refused: the encoder neither runs nor honors it."""
    for model, where in _held_models(cls):
        for name, info in pydantic_fields(model).items():
            if getattr(info, "exclude_if", None) is not None:
                raise ModelError(
                    f"{where}: the field '{name}' has exclude_if, which "
                    "Beanie does not run or honor. Remove it, or leave the "
                    "field out of the model with exclude=True.",
                    hint="Remove exclude_if, or use Field(exclude=True).",
                )


def check_no_alias_clash(cls: Any) -> None:
    """A class that stores two fields under one name, itself or in a model it
    holds, is refused when it is set up and not at the first write. The text
    names the fields, never the stored name. A field with `exclude=True`
    counts like any other."""
    for model, where in _held_models(cls):
        owners: dict[str, str] = {}
        for name, alias, _excluded in written_fields(model):
            stored = alias or name
            if stored in owners:
                raise ModelError(
                    f"{where}: the fields '{owners[stored]}' and '{name}' "
                    "are stored under the same name",
                    hint="Give each field its own alias, or remove the "
                    "alias of one.",
                )
            owners[stored] = name


def check_bson_encoders(cls: Any, encoders: Any) -> None:
    """The `bson_encoders` of a class: a class for each key, a callable for
    each value. Anything but a mapping is left to pydantic."""
    if not isinstance(encoders, Mapping):
        return
    hint = (
        "Use the class as the key and a function as the value, for example "
        "bson_encoders = {datetime: str}."
    )
    for key, value in encoders.items():
        if not isinstance(key, type):
            raise ModelError(
                f"{cls.__name__}: the bson_encoders key {key!r} is not a class",
                hint=hint,
            )
        if not callable(value):
            raise ModelError(
                f"{cls.__name__}: the bson_encoders value for {key.__name__} "
                f"is not callable (it is a {type(value).__name__})",
                hint=hint,
            )


def _failing_field(
    document: Any,
    *,
    exclude: Any,
    keep_nulls: bool,
) -> str | None:
    """The first written field whose value the encoder refuses, found by
    encoding the written fields one by one (a field with `exclude=True` or
    named in `exclude` is not written and is skipped). Only for the text of
    an error."""
    custom = document.beanie_model.settings.bson_encoders or {}
    left_out = set(exclude or ())
    for name, info in type(document).model_fields.items():
        if info.exclude is True or name in left_out:
            continue
        try:
            native_encoder().encode(
                getattr(document, name, None), custom, True, keep_nulls
            )
        except ModelError:
            return name
    return None


def _in_document(
    error: ModelError,
    document: Any,
    *,
    exclude: Any,
    keep_nulls: bool,
) -> ModelError:
    """The error of the encoder with the model and the field in its text."""
    field = _failing_field(document, exclude=exclude, keep_nulls=keep_nulls)
    return _placed(error, type(document), field)


def _placed(error: ModelError, model: Any, field: str | None) -> ModelError:
    """Put the model (and the field, when known) in front of the text of an
    error that the encoder raised."""
    place = model.__name__ if field is None else f"{model.__name__}.{field}"
    with_place(error, model=model, field=field)
    error.args = (f"{place}: {error.message}", *error.args[1:])
    return error


def _unsaved_in_value(value: Any, path: str) -> tuple[str, Any] | None:
    """The first unsaved Document reachable inside `value` (directly or
    through embedded models, dataclasses, lists, tuples or mappings)."""
    if hasattr(value, "beanie_links"):
        return (path, value) if value.id is None else None
    if holds_fields(type(value)):
        for name, _alias, excluded in written_fields(type(value)):
            found = (
                None
                if excluded
                else _unsaved_in_value(
                    getattr(value, name, None), f"{path}.{name}"
                )
            )
            if found is not None:
                return found
        return None
    items = (
        value.values()
        if isinstance(value, Mapping)
        else value
        if isinstance(value, (list, tuple))
        else ()
    )
    for item in items:
        found = _unsaved_in_value(item, path)
        if found is not None:
            return found
    return None


def _find_unsaved_link(
    document: Any, exclude: Any = None
) -> tuple[str, Any] | None:
    """The first written field path and unsaved target document found in
    `document` (top-level or embedded), or None."""
    back_links = {
        name
        for name, info in (
            binding.link_fields_of(type(document)) or {}
        ).items()
        if info.link_type.is_back
    }
    left_out = set(exclude or ())
    for name, _alias, excluded in written_fields(type(document)):
        if excluded or name in left_out or name in back_links:
            continue
        found = _unsaved_in_value(getattr(document, name, None), name)
        if found is not None:
            return found
    return None


def _in_unsaved_link(
    error: DocumentNotSavedError,
    document: Any,
    path: str,
    target: Any,
) -> DocumentNotSavedError:
    """Name the owner, the field path and the class of the target in the error
    of a link to a document that has no id yet."""
    owner = type(document).__name__
    target_name = type(target).__name__
    error.args = (
        f"{owner}.{path} points to a {target_name} without id: it is "
        "not saved yet.",
        *error.args[1:],
    )
    return error


def _check_unsaved_links(
    document: Any,
    exclude: Any,
    error: DocumentNotSavedError | None = None,
) -> None:
    """Refuse any unsaved target Document in `document` (top-level or
    embedded). When `error` is given (raised by the native encoder), its
    message is updated in place."""
    found = _find_unsaved_link(document, exclude)
    if found is None:
        return
    path, target = found
    if error is not None:
        _in_unsaved_link(error, document, path, target)
        return
    try:
        target.to_ref()
    except DocumentNotSavedError as raised:
        raise _in_unsaved_link(raised, document, path, target) from None


@dc.dataclass
class Encoder:
    """Turns a value into a form that pymongo writes as BSON: `encode` for
    any value (a query, an update), `dump` for a whole document. With no
    arguments no custom encoders apply and None fields are kept."""

    custom_encoders: Mapping[type, Converter] = dc.field(default_factory=dict)
    # the Document class a query or an update is written for: it is named in
    # the text of an error
    model: Any = None

    @classmethod
    def dump(
        cls,
        document: "beanie.Document",
        exclude: set[str]
        | frozenset[str]
        | list[str]
        | tuple[str, ...]
        | dict[str, Any]
        | None = None,
        keep_nulls: bool = True,
    ) -> dict[str, Any]:
        """A whole document as a dict for the database."""
        try:
            result: dict[str, Any] = native_encoder().dump(
                document, exclude, keep_nulls
            )
        except ModelError as error:
            _in_document(
                error, document, exclude=exclude, keep_nulls=keep_nulls
            )
            raise
        except DocumentNotSavedError as error:
            _check_unsaved_links(document, exclude, error)
            raise
        _check_unsaved_links(document, exclude)
        _add_deleted_mark(document, result, exclude, keep_nulls)
        check_written_row(type(document), result)
        from beanie._encryption._rows import encrypt_row

        encrypt_row(type(document), result)
        return result

    def encode(self, raw_value: Any) -> Any:
        """Encode any value."""
        try:
            return native_encoder().encode(
                raw_value, self.custom_encoders, False, True
            )
        except ModelError as error:
            if self.model is not None:
                _placed(error, self.model, None)
            raise


def _add_deleted_mark(
    document: Any,
    result: dict[str, Any],
    exclude: Any,
    keep_nulls: bool,
) -> None:
    """The field that holds the deleted mark is `exclude=True` (a plain dump
    of the model never shows it), and the native encoder honours that: the
    row of a soft delete class gets its mark here."""
    cls = type(document)
    if not binding.has_soft_delete(cls):
        return
    key = binding.key_of(cls, StoredKey.DELETED)
    if exclude is not None and key in exclude:
        return
    value = getattr(document, DELETED_FIELD, None)
    if value is not None or keep_nulls:
        result[key] = value
