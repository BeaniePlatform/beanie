"""How a value is read as the `_id` of a class.

One codec holds the two readings that the package had in two places:

* `read`: a value as the id class, converting text where the class asks for it
  (the id of a reference or of a link key); `NOT_AN_ID` when it cannot be one;
* `read_text`: a key that may be the text of an ObjectId (a GraphQL key, a path
  parameter): a text becomes an ObjectId only when the id class is an ObjectId
  class and the text is one; any other key is returned as it is.

The two differ on purpose, as before: `read_text` never turns the text of an
int or of a UUID into one. The class of the id comes from the caller (from the
model); nothing here guesses it.
"""

import re
import uuid
from typing import Any

from bson import Binary, DBRef, ObjectId
from bson.binary import UUID_SUBTYPE
from pydantic import TypeAdapter, ValidationError
from pydantic.errors import PydanticSchemaGenerationError

from beanie._odm.utils.class_cache import ClassCache
from beanie.exceptions import InvalidIdError

NOT_AN_ID: Any = object()
_NEVER_AN_ID = (bool, list, tuple, set, dict, bytes, bytearray)
_INTEGER_TEXT = re.compile(r"-?[0-9]+", re.ASCII)
_OBJECT_ID_TEXT = re.compile(r"[0-9a-fA-F]{24}")
_UUID_TEXT = re.compile(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")


_ID_ADAPTERS: ClassCache[TypeAdapter[Any]] = ClassCache()


def id_adapter(model: type[Any]) -> TypeAdapter[Any]:
    """The pydantic adapter of the `id` field of a model, built from its
    declared annotation (with its constraints) once per class."""
    adapter = _ID_ADAPTERS.get(model)
    if adapter is None:
        adapter = TypeAdapter(model.model_fields["id"].rebuild_annotation())
        _ID_ADAPTERS.put(model, adapter)
    return adapter


def is_uuid_binary(value: Any) -> bool:
    """Whether a value is the binary a client without a `uuidRepresentation`
    gives for a UUID (subtype 4, 16 bytes)."""
    return (
        isinstance(value, Binary)
        and value.subtype == UUID_SUBTYPE
        and len(value) == 16
    )


def uuid_binary(text: str) -> Binary:
    """The binary of subtype 4 for the 36 character text of a UUID, which
    finds a UUID on every client (a native UUID is refused by a client
    without a UUID representation, and finds the same rows on one that has
    it). `InvalidIdError` for any other text."""
    return Binary.from_uuid(IdCodec(uuid.UUID).parse(text, strict=True))


def id_text(value: Any) -> str:
    """An id as the text of a link or a form: a UUID is its 36 character form,
    whether the client gave a `UUID` or the binary of one."""
    if is_uuid_binary(value):
        return str(value.as_uuid())
    return str(value)


def replace_dbref_id(ref: DBRef, ident: Any) -> DBRef:
    """A `DBRef` with the same collection, database and extra fields as `ref`,
    and `ident` as its id."""
    extra = {
        key: val
        for key, val in ref.as_doc().items()
        if key not in ("$ref", "$id", "$db")
    }
    return DBRef(ref.collection, ident, database=ref.database, **extra)


class IdCodec:
    """The reading of values as ids of one id class."""

    __slots__ = ("id_class",)

    def __init__(self, id_class: type[Any]) -> None:
        self.id_class = id_class

    def read(self, value: Any, *, strict: bool = False) -> Any:
        """`value` as an `id_class`, or `NOT_AN_ID`. `strict` is the rule of
        the data service and the panel: the text of a UUID is only the
        36 character form; without it a UUID is read as pydantic reads it
        (the reference of a link keeps that)."""
        id_class = self.id_class
        if isinstance(value, _NEVER_AN_ID):
            return NOT_AN_ID
        if issubclass(id_class, ObjectId):
            if isinstance(value, ObjectId) or (
                isinstance(value, str) and _OBJECT_ID_TEXT.fullmatch(value)
            ):
                return id_class(value)
            return NOT_AN_ID
        if issubclass(id_class, int):
            if isinstance(value, int):
                return value
            if isinstance(value, str) and _INTEGER_TEXT.fullmatch(value):
                return int(value)
            return NOT_AN_ID
        if strict and issubclass(id_class, uuid.UUID):
            if isinstance(value, str) and _UUID_TEXT.fullmatch(value):
                return id_class(value)
            return NOT_AN_ID
        if issubclass(id_class, str):
            return value if isinstance(value, str) else NOT_AN_ID
        try:
            return TypeAdapter(id_class).validate_python(value)
        except ValidationError:
            return NOT_AN_ID

    def parse(
        self, value: Any, *, strict: bool = False, owner: str | None = None
    ) -> Any:
        """`value` as an `id_class`, or `InvalidIdError`. The refusal never
        quotes the value (it may be a text a client typed, and a refusal
        reaches the audit and the logs). The check is
        `read`; pydantic is asked as well, so the error carries its
        `ValidationError` as the cause. Where Beanie's rule is stricter than
        pydantic, the check is Beanie's own and there is no cause."""
        found = self.read(value, strict=strict)
        if found is not NOT_AN_ID:
            return found
        id_class = self.id_class
        name, how = _describe(id_class)
        where = f" for {owner}" if owner else ""
        cause: ValidationError | None = None
        try:
            TypeAdapter(_pydantic_type(id_class)).validate_python(value)
        except ValidationError as error:
            cause = error
        except PydanticSchemaGenerationError:
            cause = None  # a class pydantic has no schema for
        raise InvalidIdError(
            f"the id is not a valid {name}{where}",
            hint=how,
        ) from cause

    def read_text(self, key: Any) -> Any:
        """`key` as the id: the text of an ObjectId becomes one when the id
        class is an ObjectId class; every other key stays as it is."""
        id_class = self.id_class
        if (
            isinstance(key, str)
            and issubclass(id_class, ObjectId)
            and ObjectId.is_valid(key)
        ):
            return id_class(key)
        return key


def _pydantic_type(id_class: type[Any]) -> Any:
    """The type that pydantic checks for an id class: a bare ObjectId has no
    pydantic schema, the id type of Beanie has."""
    if issubclass(id_class, ObjectId):
        from beanie._odm.fields.object_id import BeanieObjectId

        return BeanieObjectId
    return id_class


def _describe(id_class: type[Any]) -> tuple[str, str]:
    """The name of an id kind and the sentence that says how to write it."""
    if issubclass(id_class, ObjectId):
        return "ObjectId", "An ObjectId is 24 hexadecimal characters."
    if issubclass(id_class, int):
        return (
            "integer id",
            "An integer id is digits with an optional minus sign.",
        )
    if issubclass(id_class, uuid.UUID):
        return (
            "UUID",
            "A UUID id is the 36 character form with dashes.",
        )
    label = id_class.__name__
    return (
        label,
        f"Give an id of the type {label}, or a text it can be read from.",
    )
