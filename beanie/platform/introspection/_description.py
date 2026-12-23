"""
The description of the models of an application, as data.

`describe_models` turns the registered models into a small document that says
how they are READ from the database: collections, class names, fields, the
types of the fields as a tree, aliases, links, `Sensitive` marks, soft delete
and the settings that change reading. It holds no code: not a method, a hook,
a validator, a property, a docstring, a default, an index or a cache option.

The fingerprint of the models uses it: it says whether the models of an own
image are the models of the admin service. A type that is not on the list is
recorded by its qualified name, and listed in `custom`.

The canonical form is stable: sorted keys, no spaces, ASCII, no floats, no
addresses, and the format version and the major.minor of Beanie first.
"""

from __future__ import annotations

import datetime
import enum
import functools
import hashlib
import inspect
import json
import re
import types
import uuid
from collections.abc import Iterable, Mapping, Sequence, Set
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path, PurePath
from typing import (
    Annotated,
    Any,
    ForwardRef,
    Literal,
    NamedTuple,
    Union,
    get_args,
    get_origin,
)

from bson import Decimal128, ObjectId
from bson.dbref import DBRef
from bson.int64 import Int64
from pydantic import BaseModel, Discriminator
from pydantic.fields import FieldInfo
from pydantic.functional_serializers import PlainSerializer, WrapSerializer
from pydantic.functional_validators import (
    AfterValidator,
    BeforeValidator,
    PlainValidator,
    WrapValidator,
)

from beanie._odm.fields import BackLink, Link
from beanie._odm.fields.sensitive import sensitive_fields
from beanie._odm.fields.sensitive_value import inner_type, is_sensitive
from beanie._odm.stored_keys import HIDDEN_FIELDS
from beanie._sensitive import _collection_of
from beanie.documents import Document, View
from beanie.exceptions import ModelDescriptionError
from beanie.fields import PydanticObjectId
from beanie.platform.introspection._spec import model_spec


class TypeNodeKind(enum.StrEnum):
    """Structural node kinds used in `k` entries of a model description tree."""

    ANY = "any"
    NONE = "none"
    UNION = "union"
    LITERAL = "literal"
    LINK = "link"
    BACKLINK = "backlink"
    DICT = "dict"
    SET = "set"
    VARTUPLE = "vartuple"
    TUPLE = "tuple"
    LIST = "list"
    MODEL = "model"
    ENUM = "enum"
    CUSTOM = "custom"


FORMAT = 2  # the version of the description; a different one is refused

_SKIPPED = frozenset({"id", *HIDDEN_FIELDS})


def _is_custom_id(name: str, info: Any) -> bool:
    """A Document that declares its own `id` (a UUID, a string): the type is
    part of the description. The default id of every Document is not."""
    return (
        name == "id"
        and info.annotation != Document.model_fields["id"].annotation
    )


def _instance_attributes(*classes: type) -> frozenset[str]:
    """The methods and properties a document or a model has on each instance.
    A field of the same name would hide them there. A class method is left
    out (`count`, `find`, `max` are common names of fields, and a field does
    not hide a class method)."""
    found: set[str] = set()
    for cls in classes:
        for name in dir(cls):
            attribute = inspect.getattr_static(cls, name, None)
            if isinstance(attribute, classmethod | staticmethod):
                continue
            if inspect.isfunction(attribute) or isinstance(
                attribute, property | functools.cached_property
            ):
                found.add(name)
    return frozenset(found)


# Names a field must not take: the fields of every document, the settings
# class and every method or property of a document or a model on its
# instances (a field of the same name would hide it on the class).
#
# A class method that Beanie calls from inside (a field of the same name breaks
# those calls once the class is set up) is reserved too. The common names
# `count`, `find`, `get`, `max`, `min`, `sum` and `all` are NOT reserved: a field
# of that name hides the method on the class, as it does on a class of your own.
_CALLED_BY_BEANIE = frozenset(
    {
        "find_all",
        "find_many",
        "find_one",
        "aggregate",
        "distinct",
        "get_pymongo_collection",
        "get_motor_collection",
        "get_settings",
        "get_collection_name",
        "get_model_type",
        "get_link_fields",
        "get_bson_encoders",
        "inspect_collection",
        "insert_one",
        "insert_many",
        "delete_all",
        "update_all",
        "replace_many",
        "bulk_writer",
        "link_from_id",
        "find_similar",
        "vector_search",
        "use_state_management",
    }
)
RESERVED_FIELDS = (
    frozenset({"id", *HIDDEN_FIELDS, "Settings"})
    | _instance_attributes(Document, BaseModel)
    | (_CALLED_BY_BEANIE & frozenset(dir(Document)))
    # the name groups of a document: the prefix is Beanie's
    | frozenset(name for name in dir(Document) if name.startswith("beanie_"))
)

_NONE = type(None)
# The names a cell has ready: a class of the same name would take their place.
NAMESPACE_NAMES = frozenset({"client", "db", "chart", "agg"})
_PLAIN_CONTAINERS = (list, dict, set, tuple, frozenset)
_CODE_MARKS = (
    BeforeValidator,
    AfterValidator,
    WrapValidator,
    PlainValidator,
    PlainSerializer,
    WrapSerializer,
)

# the types the description knows completely, most specific first. The names
# stay here and not in beanie/_codec: they are the names of a fingerprint,
# they split kinds that the BSON table joins (date, time; Int64, int), and
# one row names a class of beanie.fields. A bson Binary is a bytes, so it has
# the name `bytes` (a row for it after bytes could never be reached).
_SCALARS: tuple[tuple[type, str], ...] = (
    (bool, "bool"),
    (Int64, "int64"),
    (int, "int"),
    (float, "float"),
    (str, "str"),
    (bytes, "bytes"),
    (bytearray, "bytes"),
    (datetime.datetime, "datetime"),
    (datetime.date, "date"),
    (datetime.time, "time"),
    (datetime.timedelta, "timedelta"),
    (Decimal128, "decimal128"),
    (Decimal, "decimal"),
    (uuid.UUID, "uuid"),
    (Path, "path"),
    (PurePath, "purepath"),
    (PydanticObjectId, "pydanticobjectid"),
    (ObjectId, "objectid"),
    (DBRef, "dbref"),
    (re.Pattern, "regex"),
)
_NAMED = {
    "HttpUrl": "httpurl",
    "AnyUrl": "anyurl",
    "AnyHttpUrl": "anyhttpurl",
    "EmailStr": "emailstr",
    "SecretStr": "secretstr",
    "IPv4Address": "ipv4address",
    "IPv6Address": "ipv6address",
}


class CustomField(NamedTuple):
    """A field (or class) that holds code the container does not have."""

    where: str  # `Model.field`
    why: str


@dataclass(frozen=True)
class ModelDescription:
    data: dict[str, Any]
    json: str  # the canonical text
    fingerprint: str  # sha256 of `json`, hex
    classes: dict[str, str]  # sha256 of each class, by class name
    custom: tuple[CustomField, ...] = field(default=())


def describe_models(models: Iterable[type]) -> ModelDescription:
    """Describe the models (Beanie documents). What it cannot carry is
    recorded by its qualified name and listed in `custom`."""
    return _Describer().run(list(models))


class _CodeFinder:
    """Finds user code attached to a model or field that a plain description
    cannot carry."""

    def __init__(self, problems: list[CustomField]) -> None:
        self._problems = problems

    def problem(self, where: str, why: str) -> None:
        self._problems.append(CustomField(where, why))

    def check_namespace_name(self, name: str, where: str) -> None:
        if name in NAMESPACE_NAMES:
            self.problem(
                where,
                f"the class name {name} is the name of a variable of the cell "
                "(the class would take its place)",
            )

    def check_class(self, cls: type[BaseModel]) -> None:
        decorators = cls.__pydantic_decorators__  # a pydantic model has it
        for label, items in (
            ("field_validator", decorators.field_validators),
            ("model_validator", decorators.model_validators),
            ("computed_field", decorators.computed_fields),
            ("field_serializer", decorators.field_serializers),
            ("model_serializer", decorators.model_serializers),
            ("validator", decorators.validators),
            ("root_validator", decorators.root_validators),
        ):
            for key, item in items.items():
                if not _ours(item):
                    self.problem(
                        f"{cls.__name__}.{key}",
                        f"a {label} runs on every read"
                        if "validator" in label
                        else f"a {label} runs code on every read",
                    )
        for klass in cls.__mro__:
            if not (inspect.isclass(klass) and issubclass(klass, BaseModel)):
                continue
            for hook in ("model_post_init", "__init__"):
                found = vars(klass).get(hook)
                module = getattr(found, "__module__", "") or ""
                if found is not None and not module.startswith(
                    ("pydantic", "beanie", "builtins")
                ):
                    self.problem(
                        f"{cls.__name__}.{hook}",
                        f"{hook} runs code when an object is made "
                        "(on every read)",
                    )
        config = getattr(cls, "model_config", {})
        if config.get("json_encoders"):
            self.problem(
                f"{cls.__name__}",
                "model_config has json_encoders (code on every read)",
            )

    def check_field(self, name: str, info: FieldInfo, where: str) -> None:
        if name in RESERVED_FIELDS - _SKIPPED or name.startswith(
            ("model_", "beanie_")
        ):
            self.problem(
                where,
                "the field name is the name of an attribute of a document "
                "(a field of that name would hide it)",
            )
        for mark in info.metadata:
            self.check_metadata(mark, where)
        if info.discriminator is not None and not isinstance(
            info.discriminator, str
        ):
            self.problem(
                where,
                "a discriminator with a function runs code on every read",
            )
        factory = info.default_factory
        if factory is not None and factory not in _PLAIN_CONTAINERS:
            self.problem(
                where,
                "default_factory runs code when the field is missing "
                "(only list, dict, set, tuple and frozenset are plain)",
            )

    def check_metadata(self, mark: Any, where: str) -> None:
        if isinstance(mark, _CODE_MARKS):
            self.problem(
                where,
                f"{type(mark).__name__} runs code on every read or write",
            )
        elif isinstance(mark, Discriminator):
            if callable(mark.discriminator):
                self.problem(
                    where,
                    "a discriminator with a function runs code on every read",
                )
        elif _has_schema_code(mark if inspect.isclass(mark) else type(mark)):
            self.problem(
                where, "a marker with its own schema runs code on every read"
            )


class _TypeTree:
    """Turns a Python type annotation into its canonical description tree."""

    def __init__(
        self,
        *,
        registered: set[str],
        queue: list[type],
        code_finder: _CodeFinder,
    ) -> None:
        self._registered = registered
        self._queue = queue
        self._code_finder = code_finder

    def build(self, annotation: Any, where: str) -> dict[str, Any]:
        origin = get_origin(annotation)
        if is_sensitive(annotation):
            # the type says the field is hidden; its tree is the inside one
            return self.build(inner_type(annotation), where)
        if origin is Annotated:
            args = get_args(annotation)
            for mark in args[1:]:
                self._code_finder.check_metadata(mark, where)
            return self.build(args[0], where)
        if annotation is Any or annotation is object:
            return {"k": TypeNodeKind.ANY}
        if annotation is None or annotation is _NONE:
            return {"k": TypeNodeKind.NONE}
        if origin is Union or origin is types.UnionType:
            return {
                "k": TypeNodeKind.UNION,
                "of": [self.build(a, where) for a in get_args(annotation)],
            }
        if origin is Literal:
            return self._literal(get_args(annotation), where)
        if origin is Link:
            return self._link(TypeNodeKind.LINK, get_args(annotation), where)
        if origin is BackLink:
            return self._link(
                TypeNodeKind.BACKLINK, get_args(annotation), where
            )
        if origin is not None and inspect.isclass(origin):
            return self._generic(origin, get_args(annotation), where)
        if inspect.isclass(annotation):
            return self._class(annotation, where)
        return self._unknown(annotation, where)

    def _literal(self, values: Sequence[Any], where: str) -> dict[str, Any]:
        plain = []
        for value in values:
            if value is None or isinstance(value, bool | int | str):
                plain.append(value)
            else:
                self._code_finder.problem(
                    where, f"Literal holds {type(value).__name__}"
                )
        return {"k": TypeNodeKind.LITERAL, "of": sorted(plain, key=_order)}

    def _link(
        self, kind: TypeNodeKind, args: tuple[Any, ...], where: str
    ) -> dict[str, Any]:
        target = args[0] if args else None
        if isinstance(target, ForwardRef):
            target = target.__forward_arg__
        # Beanie refuses any other target when the class is made
        name = (
            target.strip("'\"")
            if isinstance(target, str)
            else _cell_name(target)
        )
        if inspect.isclass(target) and name not in self._registered:
            self._code_finder.problem(
                where,
                f"links to {name}, which is not one of the registered models",
            )
        return {"k": kind, "to": name}

    def _generic(
        self, origin: type, args: tuple[Any, ...], where: str
    ) -> dict[str, Any]:
        if issubclass(origin, Mapping):
            key = (
                self.build(args[0], where)
                if len(args) == 2
                else {"k": TypeNodeKind.ANY}
            )
            value = (
                self.build(args[1], where)
                if len(args) == 2
                else {"k": TypeNodeKind.ANY}
            )
            return {"k": TypeNodeKind.DICT, "key": key, "of": value}
        if issubclass(origin, str | bytes):
            return self._class(origin, where)
        if issubclass(origin, Set):
            kind = TypeNodeKind.SET
        elif issubclass(origin, tuple):
            if len(args) == 2 and args[1] is Ellipsis:
                return {
                    "k": TypeNodeKind.VARTUPLE,
                    "of": self.build(args[0], where),
                }
            return {
                "k": TypeNodeKind.TUPLE,
                "of": [self.build(a, where) for a in args],
            }
        elif issubclass(origin, Sequence):
            kind = TypeNodeKind.LIST
        else:
            return self._unknown(origin, where)
        item = self.build(args[0], where) if args else {"k": TypeNodeKind.ANY}
        return {"k": kind, "of": item}

    def _class(self, cls: type, where: str) -> dict[str, Any]:
        if issubclass(cls, enum.Enum):
            return self._enum(cls, where)
        if issubclass(cls, BaseModel):
            if _has_schema_code(cls):
                self._code_finder.problem(
                    where,
                    f"{cls.__name__} has its own schema (code on every read)",
                )
            self._queue.append(cls)
            return {"k": TypeNodeKind.MODEL, "name": _cell_name(cls)}
        for base, kind in _SCALARS:
            if issubclass(cls, base):
                if _has_schema_code(cls):
                    break
                return {"k": kind}
        else:
            named = _NAMED.get(cls.__name__)
            if named is not None and cls.__module__.startswith("pydantic"):
                return {"k": named}
            if issubclass(cls, dict):
                return {
                    "k": TypeNodeKind.DICT,
                    "key": {"k": TypeNodeKind.ANY},
                    "of": {"k": TypeNodeKind.ANY},
                }
            if issubclass(cls, list | tuple | set | frozenset):
                return {"k": TypeNodeKind.LIST, "of": {"k": TypeNodeKind.ANY}}
        return self._unknown(cls, where)

    def _enum(self, cls: type[enum.Enum], where: str) -> dict[str, Any]:
        if _has_schema_code(cls):
            self._code_finder.problem(
                where,
                f"the enum {cls.__name__} has its own schema "
                "(code on every read)",
            )
        if _missing_overridden(cls):
            self._code_finder.problem(
                where,
                f"the enum {cls.__name__} has _missing_ (code on every read)",
            )
        members: list[list[Any]] = []
        for member in cls:
            value = member.value
            if not isinstance(value, str | int | bool):
                self._code_finder.problem(
                    where,
                    f"the enum {cls.__name__} has a member value that is "
                    f"{type(value).__name__}",
                )
                value = f"<{_qualified(type(value))}>"  # never an address
            members.append([member.name, value])
        base = (
            "str"
            if issubclass(cls, str)
            else ("int" if issubclass(cls, int) else "plain")
        )
        return {
            "k": TypeNodeKind.ENUM,
            "name": cls.__name__,
            "base": base,
            "members": sorted(members, key=lambda m: m[0]),
        }

    def _unknown(self, thing: Any, where: str) -> dict[str, Any]:
        name = _qualified(thing)
        self._code_finder.problem(where, f"type {name} is not a plain type")
        return {"k": TypeNodeKind.CUSTOM, "name": name}


class _Describer:
    def __init__(self) -> None:
        self.entries: dict[str, dict[str, Any]] = {}
        self.sources: dict[str, type] = {}
        self.custom: list[CustomField] = []
        self.registered: set[str] = set()
        self.queue: list[type] = []
        self._code_finder = _CodeFinder(self.custom)
        self._type_tree = _TypeTree(
            registered=self.registered,
            queue=self.queue,
            code_finder=self._code_finder,
        )

    # -- the walk --------------------------------------------------------------

    def run(self, models: list[type]) -> ModelDescription:
        for model in models:
            if not (
                inspect.isclass(model) and issubclass(model, (Document, View))
            ):
                raise ModelDescriptionError(
                    f"{model!r} is not a Beanie document or view",
                    hint="Pass a class that inherits from beanie.Document or beanie.View, for example describe_models([Product]).",
                )
            self.registered.add(_cell_name(model))
        for model in models:
            self._add(model)
        while self.queue:
            self._add(self.queue.pop())
        entries = sorted(
            self.entries.values(),
            key=lambda e: (e.get("collection") or "", e["class"]),
        )
        return _build(entries, tuple(self.custom))

    def _add(self, cls: type) -> None:
        name = _cell_name(cls)
        known = self.sources.get(name)
        if known is not None:
            if known is not cls:
                raise ModelDescriptionError(
                    f"two classes are called {name!r} "
                    f"({known.__module__} and {cls.__module__}): the "
                    "description names classes, so each name must be one "
                    "class",
                    hint="Rename one of the two classes so that each class name is used once.",
                )
            return
        self.sources[name] = cls
        self._code_finder.check_namespace_name(name, name)
        self.entries[name] = self._entry(cls)

    def _generic_entry(self, cls: type[Any], entry: dict[str, Any]) -> None:
        """A parametrized generic (`Box[int]`) names its origin and its
        arguments; the class is called by a plain name made from them."""
        meta = getattr(cls, "__pydantic_generic_metadata__", None)
        if not meta or meta.get("origin") is None:
            return
        where = _cell_name(cls)
        entry["generic"] = {
            "name": cls.__name__,
            "origin": meta["origin"].__name__,
            "args": [
                self._type_tree.build(arg, where) for arg in meta["args"]
            ],
        }

    def _entry(self, cls: type[Any]) -> dict[str, Any]:
        entry: dict[str, Any] = {"class": _cell_name(cls)}
        self._generic_entry(cls, entry)
        if issubclass(cls, Document):
            self._document(cls, entry)
        elif issubclass(cls, View):
            self._view(cls, entry)
        else:
            entry["kind"] = "model"
        self._code_finder.check_class(cls)
        marked = {
            path for path in sensitive_fields(cls) if "." not in path
        }  # a nested model marks its own
        entry["fields"] = sorted(
            (
                self._field(cls, name, info, name in marked)
                for name, info in cls.model_fields.items()
                if not (
                    name in _SKIPPED
                    and issubclass(cls, Document)
                    and not _is_custom_id(name, info)
                )
            ),
            key=lambda f: f["name"],
        )
        return entry

    def _document(self, cls: type[Document], entry: dict[str, Any]) -> None:
        spec = model_spec(cls)
        entry["collection"] = spec.collection
        if spec.kind == "document":
            entry["kind"] = "document"
        else:
            entry["kind"] = spec.kind
            entry["class_id"] = spec.class_id
            entry["class_key"] = spec.class_key
            if spec.kind == "child" and spec.parent is not None:
                entry["parent"] = _cell_name(spec.parent)
        entry["settings"] = {
            "use_soft_delete": spec.use_soft_delete,
            "deleted_key": spec.deleted_key,
            "use_revision": spec.use_revision,
            "revision_key": spec.revision_key,
            "use_state_management": spec.use_state_management,
            "keep_nulls": spec.keep_nulls,
            "validate_on_save": spec.validate_on_save,
            "use_cache": spec.use_cache,
            "timeseries": spec.timeseries,
        }

    def _view(self, cls: type[View], entry: dict[str, Any]) -> None:
        entry["collection"] = _collection_of(cls)
        entry["kind"] = "view"

    def _field(
        self, cls: type, name: str, info: FieldInfo, sensitive: bool
    ) -> dict[str, Any]:
        where = f"{cls.__name__}.{name}"
        self._code_finder.check_field(name, info, where)
        tree = self._type_tree.build(info.annotation, where)
        if sensitive:
            tree = _hide_values(tree)
        nullable = False
        if tree.get("k") == TypeNodeKind.UNION:
            kept = [
                part
                for part in tree["of"]
                if part.get("k") != TypeNodeKind.NONE
            ]
            nullable = len(kept) != len(tree["of"])
            tree = (
                kept[0]
                if len(kept) == 1
                else {"k": TypeNodeKind.UNION, "of": kept}
            )
        elif tree.get("k") == TypeNodeKind.NONE:
            nullable = True
        out: dict[str, Any] = {
            "name": name,
            "type": tree,
            "required": info.is_required(),
            "nullable": nullable,
            "sensitive": sensitive,
        }
        if info.alias and info.alias != name:
            out["alias"] = info.alias
        original = (
            (info.json_schema_extra or {})
            if isinstance(info.json_schema_extra, dict)
            else {}
        )
        if "original_field" in original:
            out["back_link"] = str(original["original_field"])
        return out


# -- helpers ------------------------------------------------------------------------


def _cell_name(cls: Any) -> str:
    """The name a class has in the description and in a cell: its own, or for
    a parametrized generic (`Box[int]`) the name with every run of other
    characters made one underscore (`Box_int`)."""
    name = getattr(cls, "__name__", "?")
    meta = getattr(cls, "__pydantic_generic_metadata__", None)
    if meta and meta.get("origin") is not None:
        return re.sub(r"\W+", "_", name).strip("_")
    return str(name)


def _ours(decorator: Any) -> bool:
    """Whether a validator or serializer comes from Beanie itself (the base
    classes), not from the application. The class it was declared on is not
    enough (a subclass carries its parents' decorators): the module of the
    function says where the code is."""
    func = getattr(decorator, "func", None)
    func = getattr(func, "__func__", func)
    module = getattr(func, "__module__", "") or ""
    if module:
        return module.startswith("beanie.")
    reference = getattr(decorator, "cls_ref", "") or ""
    return reference.startswith("beanie.")


_TRUSTED_SCHEMA_MODULES = (
    "builtins",
    "pydantic",
    "pydantic_core",
    "annotated_types",
    "bson",
    "beanie",
)


def _has_schema_code(cls: type) -> bool:
    """Whether a class brings its own pydantic schema or validators (code that
    runs on every read) from outside pydantic, bson and beanie."""
    for hook in ("__get_pydantic_core_schema__", "__get_validators__"):
        for base in cls.__mro__:
            if hook in vars(base):
                module = getattr(base, "__module__", "") or ""
                if not module.startswith(_TRUSTED_SCHEMA_MODULES):
                    return True
                break
    return False


def _missing_overridden(cls: type[enum.Enum]) -> bool:
    found = getattr(cls._missing_, "__func__", cls._missing_)
    base = getattr(enum.Enum._missing_, "__func__", enum.Enum._missing_)
    return found is not base


def _hide_values(node: dict[str, Any]) -> dict[str, Any]:
    """The tree of a Sensitive field without the values a literal or an enum
    lists (the values may be the secret itself): the plain type instead."""
    kind = node.get("k")
    if kind == TypeNodeKind.LITERAL:
        values = [v for v in node["of"] if v is not None]
        if values and all(isinstance(v, bool) for v in values):
            return {"k": "bool"}
        if values and all(isinstance(v, int) for v in values):
            return {"k": "int"}
        if values and all(isinstance(v, str) for v in values):
            return {"k": "str"}
        return {"k": TypeNodeKind.ANY}
    if kind == TypeNodeKind.ENUM:
        return {
            "k": node["base"]
            if node["base"] in ("str", "int")
            else TypeNodeKind.ANY
        }
    if kind in (TypeNodeKind.LIST, TypeNodeKind.SET, TypeNodeKind.VARTUPLE):
        return {**node, "of": _hide_values(node["of"])}
    if kind == TypeNodeKind.DICT:
        return {
            **node,
            "key": _hide_values(node["key"]),
            "of": _hide_values(node["of"]),
        }
    if kind in (TypeNodeKind.UNION, TypeNodeKind.TUPLE):
        return {**node, "of": [_hide_values(p) for p in node["of"]]}
    return node


def _qualified(thing: Any) -> str:
    module = getattr(thing, "__module__", "") or ""
    name = getattr(thing, "__qualname__", None) or getattr(
        thing, "__name__", None
    )
    return f"{module}.{name}" if name else type(thing).__name__


def _order(value: Any) -> tuple[int, str]:
    return (
        type(value).__name__ == "NoneType",
        f"{type(value).__name__}:{value}",
    )


def _canonical(value: Any) -> str:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    )


def _version() -> str:
    """The major.minor of Beanie, digits only."""
    from beanie import __version__

    parts = []
    for piece in (__version__.split(".") + ["0", "0"])[:2]:
        digits = re.match(r"[0-9]*", piece)
        parts.append(str(int(digits.group() or 0)) if digits else "0")
    return ".".join(parts)


def _build(
    entries: list[dict[str, Any]], custom: tuple[CustomField, ...]
) -> ModelDescription:
    version = _version()
    body = _canonical(entries)
    # the format version and the version of Beanie come first, then the models
    text = f'{{"v":{FORMAT},"beanie":{_canonical(version)},"models":{body}}}'
    data = {"v": FORMAT, "beanie": version, "models": entries}
    classes = {
        entry["class"]: hashlib.sha256(_canonical(entry).encode()).hexdigest()
        for entry in entries
    }
    return ModelDescription(
        data=data,
        json=text,
        fingerprint=hashlib.sha256(text.encode("ascii")).hexdigest(),
        classes=classes,
        custom=custom,
    )
