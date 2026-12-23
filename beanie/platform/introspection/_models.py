"""
Reading user Beanie models into IR.

The conversion works on the class definitions alone, so the classes do not
need to be initialised and no database is involved. The result is marked
`source="model"`: it says what the code claims, ready to be compared with the
data by `diff_schemas`.
"""

from __future__ import annotations

import enum
import importlib
import inspect
import types
from collections.abc import Iterable, Mapping, Sequence, Set
from dataclasses import dataclass, replace
from typing import Annotated, Any, Literal, Union, get_args, get_origin

from pydantic import BaseModel, TypeAdapter
from pydantic.fields import FieldInfo

from beanie._codec.types import kind_of_type
from beanie._odm.fields import BackLink, IndexModelField, Link
from beanie._odm.fields.sensitive import sensitive_fields
from beanie._odm.fields.sensitive_value import inner_type, is_sensitive
from beanie._odm.stored_keys import (
    DELETED_FIELD,
    HIDDEN_ANNOTATIONS,
    HIDDEN_FIELDS,
    REVISION_FIELD,
    StoredKey,
    default_key,
)
from beanie._odm.utils.init import schema as init_schema
from beanie._odm.utils.init.class_setup import declared_indexes
from beanie.documents import Document, View
from beanie.exceptions import IntrospectionError
from beanie.platform.introspection._index_options import index_options
from beanie.platform.introspection._inspector import _to_json
from beanie.platform.introspection._ir import (
    AnyType,
    ArrayType,
    BsonType,
    CollectionSchema,
    DatabaseSchema,
    DynamicKeys,
    FieldSchema,
    Hints,
    IndexSpec,
    ObjectType,
    Scalar,
    ServerInfo,
    TypeRef,
)
from beanie.platform.introspection._spec import (
    ModelSpec,
    _class_id,
    _inherited,
    collection_name,
    family_root,
    model_spec,
)

_INDEXES = TypeAdapter(list[IndexModelField])
_SKIPPED_FIELDS = frozenset({"id", *HIDDEN_FIELDS})
_NONE = type(None)


class _Converted:
    """Types of one annotation, and whether None is one of them."""

    def __init__(self) -> None:
        self.types: list[TypeRef] = []
        self.nullable = False
        self.enum_values: tuple[str, ...] | None = None
        self.ref: str | None = None
        self.skip = False


def _scalar_for(cls: type) -> Scalar | None:
    kind = kind_of_type(cls)
    if kind is None:
        return None
    return Scalar(*kind)


class _AnnotationConverter:
    def __init__(self) -> None:
        self._stack: list[type] = []

    def annotation(self, annotation: Any) -> _Converted:
        out = _Converted()
        self._add(annotation, out)
        return out

    def _add(self, annotation: Any, out: _Converted) -> None:
        origin = get_origin(annotation)
        if origin is Annotated:
            self._add(get_args(annotation)[0], out)
        elif annotation is Any or annotation is object:
            out.types.append(AnyType())
        elif annotation is None or annotation is _NONE:
            out.nullable = True
        elif origin is Union or origin is types.UnionType:
            arguments = get_args(annotation)
            for argument in arguments:
                self._add(argument, out)
            if len([a for a in arguments if a is not _NONE]) > 1:
                out.enum_values = None
        elif origin is Literal:
            self._literal(get_args(annotation), out)
        elif origin is Link:
            out.types.append(Scalar(BsonType.DB_POINTER))
            target = get_args(annotation)[0] if get_args(annotation) else None
            if inspect.isclass(target) and issubclass(target, Document):
                out.ref = collection_name(target)
        elif origin is BackLink:
            out.skip = True
        elif is_sensitive(annotation):
            self._add(inner_type(annotation), out)
        elif origin is not None and inspect.isclass(origin):
            self._generic(origin, get_args(annotation), out)
        elif inspect.isclass(annotation):
            self._class(annotation, out)
        else:
            out.types.append(AnyType())

    def _literal(self, values: Sequence[Any], out: _Converted) -> None:
        strings = [v for v in values if isinstance(v, str)]
        for value in values:
            if value is None:
                out.nullable = True
            elif isinstance(value, bool):
                out.types.append(Scalar(BsonType.BOOL))
            elif isinstance(value, int):
                out.types.append(Scalar(BsonType.INT))
            elif isinstance(value, str):
                out.types.append(Scalar(BsonType.STRING))
        if strings:
            out.enum_values = tuple(sorted(strings))

    def _generic(
        self, origin: type, args: tuple[Any, ...], out: _Converted
    ) -> None:
        if issubclass(origin, Mapping):
            value = self.annotation(args[1]) if len(args) == 2 else _any()
            out.types.append(
                ObjectType(
                    fields=(),
                    dynamic_keys=DynamicKeys(None, tuple(value.types)),
                )
            )
        elif issubclass(origin, str | bytes):
            self._class(origin, out)
        elif issubclass(origin, list | tuple | Set | Sequence):
            items: list[TypeRef] = []
            nullable = False
            skipped = False
            for arg in args:
                if arg is Ellipsis:
                    continue
                item = self.annotation(arg)
                if item.skip:
                    skipped = True
                    continue
                for typ in item.types:
                    if typ not in items:
                        items.append(typ)
                if out.ref is None and item.ref is not None:
                    out.ref = item.ref
                nullable = nullable or item.nullable
            if skipped and not items:
                out.skip = True
                return
            if nullable and Scalar(BsonType.NULL) not in items:
                items.append(Scalar(BsonType.NULL))
            out.types.append(ArrayType(items=tuple(items)))
        else:
            out.types.append(AnyType())

    def _class(self, cls: type, out: _Converted) -> None:
        if issubclass(cls, enum.Enum):
            members = [m.value for m in cls]
            for value in members:
                if isinstance(value, bool):
                    out.types.append(Scalar(BsonType.BOOL))
                elif isinstance(value, int):
                    out.types.append(Scalar(BsonType.INT))
                elif isinstance(value, str):
                    out.types.append(Scalar(BsonType.STRING))
            strings = [v for v in members if isinstance(v, str)]
            if strings:
                out.enum_values = tuple(sorted(strings))
            return
        scalar = _scalar_for(cls)
        if scalar is not None:
            out.types.append(scalar)
        elif issubclass(cls, BaseModel):
            out.types.append(self.model(cls))
        elif issubclass(cls, Mapping | dict):
            out.types.append(
                ObjectType(fields=(), dynamic_keys=DynamicKeys(None, ()))
            )
        elif issubclass(cls, list | tuple | Set):
            out.types.append(ArrayType(items=()))
        else:
            out.types.append(AnyType())

    def model(self, cls: type[BaseModel]) -> TypeRef:
        if cls in self._stack:
            return AnyType()
        self._stack.append(cls)
        try:
            return ObjectType(fields=tuple(self.fields(cls)))
        finally:
            self._stack.pop()

    def fields(self, cls: type[BaseModel]) -> list[FieldSchema]:
        found: list[FieldSchema] = []
        # the fields this class itself marks `Sensitive[T]`; a nested
        # model marks its own when its fields are read
        marked = {path for path in sensitive_fields(cls) if "." not in path}
        for name, info in cls.model_fields.items():
            if name in _SKIPPED_FIELDS and issubclass(cls, Document):
                continue
            if issubclass(cls, View) and (info.alias or name) == "_id":
                continue
            if info.exclude is True:
                continue
            field = self.field(name, info, sensitive=name in marked)
            if field is not None:
                found.append(field)
        return found

    def field(
        self, name: str, info: FieldInfo, *, sensitive: bool = False
    ) -> FieldSchema | None:
        converted = self.annotation(info.annotation)
        if converted.skip:
            return None
        return FieldSchema(
            name=info.alias or name,
            types=tuple(converted.types) or (AnyType(),),
            required=info.is_required(),
            nullable=converted.nullable,
            source="model",
            hints=Hints(
                enum_values=None if sensitive else converted.enum_values,
                ref_collection=converted.ref,
                sensitive=sensitive,
            ),
        )


def _any() -> _Converted:
    out = _Converted()
    out.types.append(AnyType())
    return out


@dataclass(frozen=True, slots=True)
class _Member:
    """One class of a collection and the id its documents carry."""

    cls: type[Document]
    class_id: str


def _clash(name: str) -> IntrospectionError:
    return IntrospectionError(
        f"more than one model uses the collection {name!r}",
        hint="Keep one model per collection, or give the second model its own collection name in Settings.",
    )


def _members(models: Sequence[type[Document]]) -> dict[str, list[_Member]]:
    """The classes of every collection; a root is always one of its own."""
    groups: dict[str, list[_Member]] = {}
    roots: dict[str, type[Document]] = {}
    plain: dict[str, int] = {}
    for model in models:
        spec = model_spec(model)
        name, root = spec.collection, spec.root
        group = groups.setdefault(name, [])
        if root is None:
            plain[name] = plain.get(name, 0) + 1
            if all(m.cls is not model for m in group):
                group.append(_Member(model, model.__name__))
        else:
            if roots.setdefault(name, root) is not root:
                raise _clash(name)
            for cls in (root, model):
                if all(m.cls is not cls for m in group):
                    group.append(_Member(cls, _class_id(cls, root)))
    for name in groups:
        if plain.get(name, 0) > 1 or (name in roots and name in plain):
            raise _clash(name)
    return groups


def _merged_fields(
    converter: _AnnotationConverter, group: list[_Member]
) -> list[FieldSchema]:
    """The fields of all classes of a collection, each marked by its classes."""
    ordered = sorted(group, key=lambda m: (m.class_id.count("."), m.class_id))
    seen: dict[str, list[tuple[str, FieldSchema]]] = {}
    for member in ordered:
        for item in converter.fields(member.cls):
            seen.setdefault(item.name, []).append((member.class_id, item))
    if len(ordered) == 1:
        return [found[0][1] for found in seen.values()]
    fields: list[FieldSchema] = []
    for found in seen.values():
        first = found[0][1]
        values: set[str] = set()
        for _, item in found:
            values.update(item.hints.enum_values or ())
        everywhere = len(found) == len(ordered)
        # a mark of any class counts: sensitive wins, so no class can leave
        # a field unprotected, and a link of one class is a link of the field
        sensitive = any(item.hints.sensitive for _, item in found)
        ref = next(
            (
                i.hints.ref_collection
                for _, i in found
                if i.hints.ref_collection
            ),
            None,
        )
        fields.append(
            replace(
                first,
                types=tuple(t for _, item in found for t in item.types),
                required=everywhere and all(i.required for _, i in found),
                nullable=any(i.nullable for _, i in found),
                hints=replace(
                    first.hints,
                    enum_values=None
                    if sensitive
                    else tuple(sorted(values)) or None,
                    ref_collection=ref,
                    sensitive=sensitive,
                    classes=None
                    if everywhere
                    else tuple(sorted(c for c, _ in found)),
                ),
            )
        )
    return fields


def _service_fields(
    converter: _AnnotationConverter, spec: ModelSpec
) -> list[FieldSchema]:
    """Stored revision and soft-delete fields declared by Settings."""
    extra: list[FieldSchema] = []
    if spec.use_revision:
        key = spec.revision_key or default_key(StoredKey.REVISION)
        converted = converter.annotation(HIDDEN_ANNOTATIONS[REVISION_FIELD])
        extra.append(
            FieldSchema(
                name=key,
                types=tuple(converted.types),
                required=False,
                nullable=converted.nullable,
                source="model",
            )
        )
    if spec.use_soft_delete:
        key = spec.deleted_key or default_key(StoredKey.DELETED)
        converted = converter.annotation(HIDDEN_ANNOTATIONS[DELETED_FIELD])
        extra.append(
            FieldSchema(
                name=key,
                types=tuple(converted.types),
                required=False,
                nullable=converted.nullable,
                source="model",
            )
        )
    return extra


def _class_id_field(group: list[_Member], key: str) -> FieldSchema:
    return FieldSchema(
        name=key,
        types=(Scalar(BsonType.STRING),),
        required=True,
        source="model",
        hints=Hints(enum_values=tuple(sorted(m.class_id for m in group))),
    )


def class_models(
    models: Iterable[type[Document] | type[View]],
) -> dict[str, type[Document]]:
    """The classes of one family by class id (`Animal.Dog` -> Dog)."""
    found = [
        m for m in models if isinstance(m, type) and issubclass(m, Document)
    ]
    out: dict[str, type[Document]] = {}
    for group in _members(found).values():
        if len(group) > 1 or family_root(group[0].cls) is not None:
            out.update({m.class_id: m.cls for m in group})
    return out


@dataclass(frozen=True, slots=True)
class _IndexSettings:
    """What `declared_indexes` reads of the settings of a class that nobody
    initialised."""

    indexes: list[IndexModelField]
    merge_indexes: bool


def _index_settings(cls: type) -> _IndexSettings:
    try:
        indexes = _INDEXES.validate_python(_inherited(cls, "indexes") or [])
    except ValueError as error:
        raise IntrospectionError(
            f"{cls.__name__}.Settings.indexes is not valid: {error}",
            hint="Give each index as an IndexModel or as the keys of one, "
            "for example [('name', 1)].",
        ) from error
    return _IndexSettings(
        indexes=indexes, merge_indexes=bool(_inherited(cls, "merge_indexes"))
    )


def declared_indexes_of(
    classes: list[type[Document]],
) -> list[IndexModelField]:
    """The indexes that the classes of one collection declare (a field
    `Indexed(...)`, `Settings.indexes`, with `merge_indexes`), one entry for
    each key, as init_beanie reads them. A class nobody initialised is read
    from its `Settings`."""
    found: dict[Any, IndexModelField] = {}
    for cls in classes:
        for index in declared_indexes(
            cls, _index_settings(cls), _index_settings
        ):
            found.setdefault(index.keys, index)
    return list(found.values())


def _index_spec(index: IndexModelField) -> IndexSpec:
    """The declared index as IR; the options that IR knows."""
    document = index.index.document
    return IndexSpec(
        name=index.name,
        keys=index.keys,
        unique=bool(document.get("unique", False)),
        sparse=bool(document.get("sparse", False)),
        expire_after_seconds=document.get("expireAfterSeconds"),
        partial_filter=(
            _to_json(document["partialFilterExpression"])
            if "partialFilterExpression" in document
            else None
        ),
        collation=(
            _to_json(document["collation"])
            if "collation" in document
            else None
        ),
        options=index_options(document),
    )


def _declared_validator(
    first: type[Document], classes: list[type[Document]]
) -> str | None:
    """The `$jsonSchema` validator that init writes for the collection, only
    for a root class that asks for it with `manage_schema = True` in its
    Settings: the argument of `init_beanie` is not known here, so a validator
    that only it asked for is not claimed."""
    if _inherited(first, "manage_schema") is not True:
        return None
    if _inherited(first, "timeseries") is not None:
        return None
    validator = init_schema.collection_validator(classes)
    return None if validator is None else _to_json(validator)


def _view_source(cls: type[View]) -> str | None:
    """The source collection name declared in `View.Settings.source`, if any."""
    source = _inherited(cls, "source")
    if isinstance(source, str) and source:
        return source
    if inspect.isclass(source) and issubclass(source, (Document, View)):
        return collection_name(source)
    return None


def _view_id_type(
    converter: _AnnotationConverter, cls: type[View]
) -> tuple[TypeRef, ...]:
    """The `_id` type declared on a View via an `_id` alias, or empty."""
    for name, info in cls.model_fields.items():
        if (info.alias or name) == "_id":
            return tuple(converter.annotation(info.annotation).types)
    return ()


def _view_schema(
    converter: _AnnotationConverter, cls: type[View], name: str
) -> CollectionSchema:
    return CollectionSchema(
        name=name,
        kind="view",
        source="model",
        id_type=_view_id_type(converter, cls),
        root=ObjectType(fields=tuple(converter.fields(cls))),
        indexes=(),
        validator=None,
        view_of=_view_source(cls),
    )


def from_models(models: Iterable[type]) -> DatabaseSchema:
    """
    The schema that the given Beanie documents and views declare.

    A root class and its children make one collection: the fields are the
    union of all the classes, a field that not every class has is marked with
    the classes that do (`hints.classes`), and the class id field lists the
    classes.

    A root class with `manage_schema = True` in its Settings also carries the
    `$jsonSchema` validator that `init_beanie` writes for the collection; the
    argument `init_beanie(manage_schema=True)` alone is not known here.

    A `View` class produces a `CollectionSchema` with `kind="view"`, no
    indexes or validator, `view_of` from `Settings.source`, and `id_type`
    from an `_id`-aliased field if declared.
    """
    converter = _AnnotationConverter()
    documents: list[type[Document]] = []
    views: list[type[View]] = []
    for model in models:
        if inspect.isclass(model) and issubclass(model, Document):
            documents.append(model)
        elif inspect.isclass(model) and issubclass(model, View):
            views.append(model)
        else:
            raise IntrospectionError(
                f"{model!r} is not a Beanie Document or View class",
                hint="Pass a class that inherits from beanie.Document or beanie.View, for example Product.",
            )
    doc_groups = _members(documents)
    seen_views: dict[str, type[View]] = {}
    for view_cls in views:
        name = collection_name(view_cls)
        if name in doc_groups or name in seen_views:
            raise _clash(name)
        seen_views[name] = view_cls
    collections: list[CollectionSchema] = []
    for name, group in doc_groups.items():
        # the same class whatever the order of the input
        first = min(
            group, key=lambda m: (m.class_id.count("."), m.class_id)
        ).cls
        id_info = first.model_fields.get("id")
        id_type: tuple[TypeRef, ...] = (Scalar(BsonType.OBJECT_ID),)
        if id_info is not None:
            converted = converter.annotation(id_info.annotation)
            if converted.types:
                id_type = tuple(converted.types)
        fields = _merged_fields(converter, group)
        spec = model_spec(first)
        fields.extend(_service_fields(converter, spec))
        if spec.root is not None and spec.class_key is not None:
            fields.insert(0, _class_id_field(group, spec.class_key))
        collections.append(
            CollectionSchema(
                name=name,
                kind="collection",
                source="model",
                id_type=id_type,
                root=ObjectType(fields=tuple(fields)),
                indexes=tuple(
                    _index_spec(index)
                    for index in declared_indexes_of([m.cls for m in group])
                ),
                validator=_declared_validator(first, [m.cls for m in group]),
            )
        )
    for name, view_cls in seen_views.items():
        collections.append(_view_schema(converter, view_cls, name))
    return DatabaseSchema(
        database="",
        generated_at="",
        server=ServerInfo(version="", is_atlas=False, topology=""),
        collections=tuple(collections),
    )


def load_models(modules: Iterable[str]) -> list[type[Document] | type[View]]:
    """
    Import modules and collect the Beanie documents and views they define or import.

    The import path is not changed: the folder of the project must already be
    importable (run from the project root, set `PYTHONPATH`, or give `--root`
    to the `beanie` command, which adds the folder once at start).
    """
    found: dict[int, type[Document] | type[View]] = {}
    for name in modules:
        try:
            module = importlib.import_module(name)
        except ModuleNotFoundError as error:
            if error.name and (
                name == error.name or name.startswith(error.name + ".")
            ):
                raise IntrospectionError(
                    f"could not import {name!r}: {error}. Run from the "
                    "project root, set PYTHONPATH, or pass --root to the "
                    "beanie command.",
                    hint="Run from the project root, set PYTHONPATH, or pass --root.",
                ) from error
            raise IntrospectionError(
                f"could not import {name!r}: {error}",
                hint="Check the dotted name and that the module imports without an error.",
            ) from error
        except Exception as error:
            raise IntrospectionError(
                f"could not import {name!r}: {type(error).__name__}: {error}",
                hint="Check the dotted name and that the module imports without an error.",
            ) from error
        for value in vars(module).values():
            if (
                inspect.isclass(value)
                and issubclass(value, (Document, View))
                and not value.__module__.startswith("beanie.")
            ):
                found[id(value)] = value
    return sorted(found.values(), key=lambda cls: cls.__name__)
