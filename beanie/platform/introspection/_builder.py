"""
Building runtime Beanie `Document` classes from the IR.

The built classes are meant to read and write data that nobody wrote a model
for, so they are deliberately forgiving:

- unknown fields are kept (`extra="allow"`), so loading and saving a document
  never drops a field the sample did not see,
- fields that were not seen in every document are optional,
- value constraints from validators are not enforced (they stay in the IR),
- enum hints are ignored unless `enums=True`, and never used for fields
  flagged as sensitive.

Explicit nulls follow Beanie's default (`keep_nulls=True`): saving a loaded
document may add `None` for optional fields that were absent, but never
changes or drops a stored value.

Links found in the data are built as `Link["Target"]`. The classes are
registered by name, so Beanie finds the target of a link.

Views are not built yet.
"""

from __future__ import annotations

import enum
import functools
import operator
import types
from collections.abc import Iterable, Sequence
from types import GenericAlias
from typing import Any, ForwardRef

from pydantic import BaseModel, ConfigDict, Field, create_model
from pymongo import IndexModel

from beanie._odm.fields import Link
from beanie._rights_patterns import Matcher
from beanie.documents import Document
from beanie.platform.introspection._index_options import index_spec_options
from beanie.platform.introspection._ir import (
    DatabaseSchema,
    IndexSpec,
)
from beanie.platform.introspection._naming import (
    assign_class_names,
)
from beanie.platform.introspection._resolve import (
    Choice,
    Dictionary,
    Listing,
    Member,
    Plain,
    Reference,
    Resolved,
    Resolver,
    Shape,
    Unknown,
    scalar_spec,
)
from beanie.platform.introspection._select import select_collections

_MODULE = "beanie_inferred"
_RESERVED_CLASS_NAMES = ("Document", "BaseModel", "Settings")


class InferredModel(BaseModel):
    """Base of nested models built from the IR."""

    model_config = ConfigDict(extra="allow", populate_by_name=True)


def _document_base() -> type[Document]:
    """
    A fresh, private base for one built document class.

    `init_beanie` also initialises every ancestor of a model and rewrites its
    class attributes, so a base shared between built classes would leak the
    state of the first initialisation into the next build.
    """

    def fill(namespace: dict[str, Any]) -> None:
        namespace["__module__"] = _MODULE
        namespace["__beanie_inferred__"] = True
        namespace["model_config"] = ConfigDict(
            extra="allow", populate_by_name=True
        )

    return types.new_class("InferredDocument", (Document,), {}, fill)


def _union(types: Sequence[Any]) -> Any:
    if not types:
        return Any
    return functools.reduce(operator.or_, types)


class _Build:
    """Makes classes from the resolved types of `resolve.Resolver`."""

    def __init__(self, resolver: Resolver) -> None:
        self.resolver = resolver
        self.models: dict[str, type[BaseModel]] = {}

    def annotation(
        self, types: Iterable[Resolved], *, for_id: bool = False
    ) -> Any:
        return _union([self.single(t, for_id=for_id) for t in types])

    def single(self, node: Resolved, *, for_id: bool = False) -> Any:
        if isinstance(node, Plain):
            return scalar_spec(node.scalar, for_id=for_id).runtime_type
        if isinstance(node, Reference):
            return GenericAlias(Link, (ForwardRef(node.target),))
        if isinstance(node, Unknown):
            return Any
        if isinstance(node, Choice):
            return enum.Enum(
                node.name,
                dict(node.members),
                type=str,
                module=_MODULE,
            )
        if isinstance(node, Listing):
            return GenericAlias(list, (self.annotation(node.items),))
        if isinstance(node, Dictionary):
            return GenericAlias(dict, (str, self.annotation(node.values)))
        return self.nested(node)

    def nested(self, shape: Shape) -> Any:
        known = self.models.get(shape.name)
        if known is None:
            known = self.model(shape.name, shape.members, InferredModel)
            self.models[shape.name] = known
        return known

    def model(
        self,
        name: str,
        members: Sequence[Member],
        base: type[BaseModel],
        id_annotation: Any = None,
    ) -> Any:
        definitions: dict[str, Any] = {}
        for member in members:
            annotation = self.annotation(member.types)
            if member.optional:
                annotation = annotation | None
            default = ... if member.field.required else None
            definitions[member.name.name] = (
                annotation,
                Field(default, alias=member.name.alias),
            )
        if id_annotation is not None:
            definitions["id"] = (
                id_annotation | None,
                Field(default=None, alias="_id"),
            )
        return create_model(
            name, __base__=base, __module__=_MODULE, **definitions
        )


def _index_models(specs: Iterable[IndexSpec]) -> list[IndexModel]:
    """The index models of the specs."""
    return [
        IndexModel(list(spec.keys), **index_spec_options(spec))
        for spec in specs
        if spec.name != "_id_"
    ]


def build_documents(
    schema: DatabaseSchema,
    *,
    only: Sequence[Matcher] | None = None,
    exclude: Sequence[Matcher] = (),
    enums: bool = False,
) -> dict[str, type[Document]]:
    """
    Build one `Document` class per collection, keyed by collection name.

    Classes are not initialised: pass them to `init_beanie`, with
    `skip_indexes=True` when pointing at a database you do not own.
    """
    collections = select_collections(schema, only, exclude)
    class_names = assign_class_names(
        (c.name for c in collections), reserved=_RESERVED_CLASS_NAMES
    )
    build = _Build(
        Resolver(
            enums,
            set(class_names.values()) | set(_RESERVED_CLASS_NAMES),
            links=class_names,
        )
    )
    built: dict[str, type[Document]] = {}
    for collection in collections:
        root = build.resolver.root(collection, class_names[collection.name])
        id_annotation = (
            build.annotation(root.id_types, for_id=True)
            if root.id_types is not None
            else None
        )
        model = build.model(
            root.name,
            root.members,
            _document_base(),
            id_annotation=id_annotation,
        )

        class Settings:
            name = collection.name
            indexes = _index_models(collection.indexes)

        model.Settings = Settings
        built[collection.name] = model
    names = {model.__name__: model for model in built.values()}
    for nested in build.models.values():
        nested.model_rebuild(force=True, _types_namespace=names)
    for model in built.values():
        model.model_rebuild(force=True, _types_namespace=names)
    return built
