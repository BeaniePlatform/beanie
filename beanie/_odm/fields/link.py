"""Links (module C of the contract).

`Link[Doc]` is a lazy reference to a document of another class, `BackLink[Doc]`
the virtual other end of a link. Both are pydantic field types: the validation
of a value, the dump in JSON mode and the JSON schema are set in their two
pydantic hooks.
"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from enum import StrEnum
from typing import TYPE_CHECKING, Any, ForwardRef, Generic, TypeVar, get_args
from uuid import UUID

from bson import DBRef
from pydantic import (
    BaseModel,
    GetCoreSchemaHandler,
    GetJsonSchemaHandler,
    ValidationInfo,
)
from pydantic.json_schema import JsonSchemaValue
from pydantic_core import core_schema
from pydantic_core.core_schema import CoreSchema, SerializerFunctionWrapHandler
from pymongo.asynchronous.client_session import AsyncClientSession

from beanie._codec.ids import (
    NOT_AN_ID,
    IdCodec,
    is_uuid_binary,
    replace_dbref_id,
)
from beanie._odm import binding
from beanie._odm.database_context import DatabaseRef
from beanie._odm.fields.object_id import BeanieObjectId
from beanie._odm.fields.stored_context import (
    is_self_validation,
    is_stored_row,
)
from beanie._odm.queries.scope import link_scope, scope_filter
from beanie._odm.registry import DocsRegistry
from beanie._odm.utils.typing import (
    extract_id_class,
    get_model_fields,
    is_model_class,
)
from beanie.exceptions import (
    CollectionNotInitializedError,
    LinkNotLoadedError,
    ModelError,
    UsageError,
)


class DeleteRules(StrEnum):
    DO_NOTHING = "DO_NOTHING"
    DELETE_LINKS = "DELETE_LINKS"


class RestoreRules(StrEnum):
    """What `restore()` does with the linked documents that are loaded:
    `RESTORE_LINKS` brings the marked ones back too, `DO_NOTHING` (the
    default) restores only the document itself."""

    RESTORE_LINKS = "RESTORE_LINKS"
    DO_NOTHING = "DO_NOTHING"


class WriteRules(StrEnum):
    DO_NOTHING = "DO_NOTHING"
    WRITE = "WRITE"


def check_link_rule(value: Any, rules: "type[StrEnum]") -> None:
    """Refuse a `link_rule` that is not a member of `rules`. The
    write paths compare the rule with `is`, so a text such as `"write"`
    would do nothing and say nothing."""
    if not isinstance(value, rules):
        raise UsageError(
            f"link_rule must be a member of {rules.__name__}, got {value!r}",
            hint="Pass one of "
            + ", ".join(f"{rules.__name__}.{member.name}" for member in rules)
            + ", not a text or a number.",
        )


class LinkTypes(StrEnum):
    DIRECT = "DIRECT"
    OPTIONAL_DIRECT = "OPTIONAL_DIRECT"
    LIST = "LIST"
    OPTIONAL_LIST = "OPTIONAL_LIST"

    BACK_DIRECT = "BACK_DIRECT"
    BACK_LIST = "BACK_LIST"
    OPTIONAL_BACK_DIRECT = "OPTIONAL_BACK_DIRECT"
    OPTIONAL_BACK_LIST = "OPTIONAL_BACK_LIST"

    @property
    def is_back(self) -> bool:
        """Whether this is a back link (the other side holds the reference)."""
        return self in _BACK_TYPES

    @property
    def is_list(self) -> bool:
        """Whether the field holds a list of links."""
        return self in _LIST_TYPES

    @property
    def is_optional(self) -> bool:
        """Whether the field may hold `None` (an optional link)."""
        return self in _OPTIONAL_TYPES


_BACK_TYPES = frozenset(
    {
        LinkTypes.BACK_DIRECT,
        LinkTypes.OPTIONAL_BACK_DIRECT,
        LinkTypes.BACK_LIST,
        LinkTypes.OPTIONAL_BACK_LIST,
    }
)
_LIST_TYPES = frozenset(
    {
        LinkTypes.LIST,
        LinkTypes.OPTIONAL_LIST,
        LinkTypes.BACK_LIST,
        LinkTypes.OPTIONAL_BACK_LIST,
    }
)
_OPTIONAL_TYPES = frozenset(
    {
        LinkTypes.OPTIONAL_DIRECT,
        LinkTypes.OPTIONAL_LIST,
        LinkTypes.OPTIONAL_BACK_DIRECT,
        LinkTypes.OPTIONAL_BACK_LIST,
    }
)


class LinkInfo(BaseModel):
    """What init knows about one link field. `field_name` is the Python name
    of the field, `stored_key` the key the field has in the database (its
    alias, if it has one): a pipeline that reads or writes the row uses
    `stored_key`, code that reads the attribute uses `field_name`.
    `lookup_field_name` is the key a lookup matches on: the stored key of the
    field for a link, the Python name of the field of the other class for a
    back link; `lookup_key` gives the stored key to match on."""

    field_name: str
    lookup_field_name: str
    document_class: type[BaseModel]
    link_type: LinkTypes
    nested_links: dict | None = None
    is_fetchable: bool = True
    stored_key: str = ""

    def model_post_init(self, __context: Any) -> None:
        if not self.stored_key:
            self.stored_key = self.field_name

    @property
    def lookup_key(self) -> str:
        """The key of the stored row that a lookup of this link matches on.
        For a link it is its own stored key. For a back link it is the
        stored key of the link on the other class, which is only known once
        that class is initialized, so it is read here and not at detection."""
        if not self.link_type.is_back:
            return self.lookup_field_name
        group = getattr(self.document_class, "beanie_links", None)
        found = (group.fields if group is not None else None) or {}
        info = found.get(self.lookup_field_name)
        return info.stored_key if info is not None else self.lookup_field_name


# The `(class, id)` pairs of the documents that are open in the dump that is
# running now. `documents.py` sets it for the root document of a dump, the
# serializer of a link adds the documents it expands.
_open_documents: ContextVar[tuple[Any, ...]] = ContextVar(
    "beanie_open_documents", default=()
)


T = TypeVar("T")

_REFERENCE_KEYS = frozenset({"id", "collection"})
# the shape the dump writes for a link that is not fetched (the database shape)
_DATABASE_KEYS = frozenset({"$ref", "$id"})

_LINK_JSON_SCHEMA: JsonSchemaValue = {
    "anyOf": [
        {
            "type": "object",
            "properties": {
                "$ref": {"type": "string"},
                "$id": {"type": "string"},
            },
            "required": ["$ref", "$id"],
        },
        {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "collection": {"type": "string"},
            },
            "required": ["id", "collection"],
        },
        {"type": "object", "additionalProperties": True},
    ]
}
_BACK_LINK_JSON_SCHEMA: JsonSchemaValue = {
    "type": "object",
    "additionalProperties": True,
}


# --------------------------------------------------------------- the target


def _target_resolver(
    kind: str, source_type: Any, field_name: str | None
) -> Callable[[], type[Any]]:
    """
    Make the function that answers "which class does this `Link[...]` or
    `BackLink[...]` point to?". A class written in the declaration is the
    answer at once. A name is asked from the registry on every call, so a
    class that is registered later, or registered again, is the one found.
    A declaration with no document class in it is refused on the spot.
    """
    where = f"field '{field_name}'" if field_name else "this declaration"
    arguments = get_args(source_type)
    if len(arguments) != 1:
        raise ModelError(
            f"{where}: {kind} must name the document class it points to, "
            f"as in {kind}[MyDocument]. It was used without one.",
            hint=f"Write the class in brackets, for example {kind}[Author].",
        )
    argument = arguments[0]
    if isinstance(argument, ForwardRef):

        def registered_class() -> type[Any]:
            return DocsRegistry.evaluate_fr(argument)

        return registered_class
    if not is_model_class(argument):
        raise ModelError(
            f"{where}: {kind} must name a document class, but it was given "
            f"{argument!r}.",
            hint=f"Put a document class in the brackets, for example {kind}[Author].",
        )
    return lambda: argument


def _settings(target: Any) -> Any:
    """The settings of a document class that is initialized, else None."""
    try:
        return target.beanie_model.settings
    except (AttributeError, CollectionNotInitializedError):
        return None


def _collection_name(target: Any) -> str | None:
    """The collection the documents of `target` live in (for a family the
    collection of the family, for a member of a shared collection that of the root); None if
    the class has not been initialized yet."""
    settings = _settings(target)
    return None if settings is None else settings.name


def require_collection(target: Any) -> str:
    name = _collection_name(target)
    if name is None:
        raise CollectionNotInitializedError(
            f"{target.__name__} has not been initialized. Give it to "
            "init_beanie before you build its documents or link to it.",
            hint=f"Pass {target.__name__} to init_beanie(document_models=[...]) before you build documents or links to it.",
        )
    return name


def _check_collection(target: Any, ref: DBRef) -> None:
    expected = _collection_name(target)
    if expected is None:
        return
    if ref.collection != expected:
        raise ModelError(
            f"Reference {ref.id} points into collection '{ref.collection}', "
            f"but {target.__name__} keeps its documents in '{expected}'.",
            hint=f"Use a reference to the collection '{expected}', or point the field at the class that is stored in '{ref.collection}'.",
        )
    if ref.database is not None:
        database = target.get_pymongo_database().name
        if ref.database != database:
            raise ModelError(
                f"Reference {ref.id} names the database '{ref.database}', "
                f"but {target.__name__} lives in '{database}'.",
                hint="A link reads from the database of its target class: leave the database out of the reference, or use the database of the class.",
            )


# ------------------------------------------------------------------ the id


def _id_class(target: Any) -> type[Any]:
    field = get_model_fields(target).get("id")
    if field is None:
        return BeanieObjectId
    return extract_id_class(field.annotation)


_NOT_AN_ID = NOT_AN_ID


def _id_of_class(id_class: type[Any], value: Any) -> Any:
    """`value` as an `id_class`, or `_NOT_AN_ID`."""
    return IdCodec(id_class).read(value)


def _convert_id(target: Any, value: Any) -> Any:
    """`value` as an id of the id type of the target class."""
    return IdCodec(_id_class(target)).parse(value, owner=target.__name__)


# -------------------------------------------------------------- the checks


def _build_document(
    target: Any, value: Any, *, from_stored: bool = False
) -> Any:
    """Build a document of `target` from `value` the way a row read from the
    database is built (a child class is chosen by its class id). A row fetched
    from the database (`from_stored=True`) is marked LOADED/STORED with a
    baseline snapshot; user input stays NEW/BUILT with no snapshot."""
    from beanie._odm.utils.parsing import parse_input, parse_obj

    require_collection(target)
    if from_stored:
        return parse_obj(target, value)
    return parse_input(target, value)


def _read_reference(
    link_class: type["Link[Any]"], target: Any, data: dict[Any, Any]
) -> "Link[Any]":
    """An unfetched link from a dict that has the keys `id` and
    `collection`."""
    collection, ident = data["collection"], data["id"]
    if not isinstance(collection, str):
        raise ModelError(
            "In a reference the collection has to be text; "
            f"{collection!r} is a {type(collection).__name__}.",
            hint="Write the collection of the reference as text, for example {'collection': 'authors', 'id': ...}.",
        )
    if not collection:
        raise ModelError(
            "In a reference the collection cannot be empty.",
            hint="Write the name of the collection, for example {'collection': 'authors', 'id': ...}.",
        )
    if ident is None:
        raise ModelError(
            "A reference cannot have a null id.",
            hint="Give the id of the stored document in the reference.",
        )
    ref = DBRef(collection, _convert_id(target, ident))
    _check_collection(target, ref)
    return link_class(ref, target)


def _is_stored_link(context: Any) -> bool:
    """Whether a link is being validated from a stored database row rather
    than in-memory self-validation or user input."""
    return is_stored_row(context) and not is_self_validation(context)


def _validate_link(
    link_class: type["Link[Any]"],
    target: Any,
    value: Any,
    *,
    from_stored: bool = False,
) -> Any:
    """What a field of type `Link[target]` makes of one value."""
    if value is None:
        raise ModelError(
            "Nothing to link to: expected a document, a reference or an "
            "id, but the value is None.",
            hint="Give a document, a reference or an id, or declare the field as Link[...] | None to allow None.",
        )
    if isinstance(value, Link):
        if not issubclass(value.document_class, target):
            raise ModelError(
                f"A Link to {value.document_class.__name__} cannot stand in "
                f"for a Link[{target.__name__}].",
                hint=f"Give a Link to {target.__name__} (or to a subclass of it), or declare the field as Link[{value.document_class.__name__}].",
            )
        if _collection_name(target) is not None:
            _check_collection(target, value.ref)
        return value
    if isinstance(value, DBRef):
        _check_collection(target, value)
        if is_uuid_binary(value.id) and issubclass(_id_class(target), UUID):
            value = replace_dbref_id(value, value.id.as_uuid())
        return link_class(value, target)
    if isinstance(value, target):
        return value
    if isinstance(value, dict):
        if value.keys() == _REFERENCE_KEYS:
            return _read_reference(link_class, target, value)
        if value.keys() == _DATABASE_KEYS:
            return _read_reference(
                link_class,
                target,
                {"collection": value["$ref"], "id": value["$id"]},
            )
        return _build_document(target, value, from_stored=from_stored)
    if isinstance(value, BaseModel):
        raise ModelError(
            f"A {type(value).__name__} cannot stand in for a "
            f"{target.__name__}.",
            hint=f"Pass a {target.__name__} (or its dict, reference or id) instead.",
        )
    ident = _convert_id(target, value)
    collection = _collection_name(target)
    if collection is None:
        return link_class._from_id(ident, target)
    return link_class(DBRef(collection, ident), target)


def _validate_back_link(
    back_class: type["BackLink[Any]"],
    target: Any,
    value: Any,
    json_mode: bool,
    *,
    from_stored: bool = False,
) -> Any:
    """What a field of type `BackLink[target]` makes of one value."""
    if json_mode and not isinstance(value, dict):
        raise ModelError(
            "From JSON a back link needs an object, not a "
            f"{type(value).__name__}.",
            hint="Pass a JSON object (a dict) for a back link.",
        )
    if isinstance(value, dict) and (
        ("collection" in value and set(value) <= _REFERENCE_KEYS)
        or value.keys() == _DATABASE_KEYS
    ):
        return back_class(target)
    if json_mode:
        return _build_document(target, value, from_stored=from_stored)
    if value is None or isinstance(value, BackLink | DBRef):
        return back_class(target)
    if isinstance(value, target):
        return value
    if isinstance(value, dict | BaseModel):
        return _build_document(target, value, from_stored=from_stored)
    raise ModelError(
        "A back link accepts a document, a dict, a reference or None; "
        f"a {type(value).__name__} is none of these.",
        hint="Pass a document, a dict, a reference or None.",
    )


# ---------------------------------------------------------------- the dump


class _UnsavedEntry:
    """Stands for one document that has no id. It equals the entry of that
    very object and of nothing else, whatever the fields hold."""

    __slots__ = ("document",)

    def __init__(self, document: Any):
        self.document = document

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, _UnsavedEntry):
            return NotImplemented
        return self.document is other.document

    def __hash__(self) -> int:
        return id(self.document)


def document_identity(document: Any) -> Any:
    """What `_open_documents` holds for `document`: the pair `(class, id)`
    when it has an id, else an entry that only this same object matches."""
    ident = getattr(document, "id", None)
    if ident is not None:
        return (type(document), ident)
    return _UnsavedEntry(document)


@contextmanager
def _on_the_path(document: Any) -> Iterator[bool]:
    """Put `document` on the path of the dump that is running, for the time of
    the `with`. It gives `True` when the document was on the path already (it
    is then left as it was). This is the one place that reads and sets the
    path: a private context variable, because pydantic has no other way to
    tell a serializer which documents are being written above it, and a
    variable of the task keeps two dumps at the same time apart."""
    entry = document_identity(document)
    path = _open_documents.get()
    if entry in path:
        yield True
        return
    token = _open_documents.set((*path, entry))
    try:
        yield False
    finally:
        _open_documents.reset(token)


def _reference_of(document: Any, info: Any) -> Any:
    """The shape the database stores for a link to `document`: a `DBRef` in
    the python mode, `{"$ref": collection, "$id": id}` in the JSON mode."""
    ident = getattr(document, "id", None)
    collection = type(document).beanie_model.collection_name
    if info.mode == "json":
        return {
            "$ref": collection,
            "$id": None if ident is None else str(ident),
        }
    return DBRef(collection, ident)


def _dump(
    value: Any, handler: SerializerFunctionWrapHandler, info: Any
) -> Any:
    """Write a link, a back link or a fetched document. A fetched document
    is written whole. A link that was not fetched is written in the shape the
    database stores, and so is a document that is being written above this
    place: the cycle is cut there, no error."""
    if value is None:
        return None
    if isinstance(value, Link):
        ref = value.ref  # raises when the target class is not initialized
        if info.mode == "json":
            return {"$ref": ref.collection, "$id": str(ref.id)}
        return ref
    if isinstance(value, BackLink):
        collection = require_collection(value.document_class)
        if info.mode == "json":
            return {"collection": collection}
        return handler(value)
    with _on_the_path(value) as seen:
        if seen:
            return _reference_of(value, info)
        return handler(value)


_DUMP = core_schema.wrap_serializer_function_ser_schema(
    _dump, info_arg=True, when_used="always"
)

# ------------------------------------------------------------------- Link


class _Unloaded:
    """What `Link` and `BackLink` share: a name that they do not have is
    refused with the way to load the target (it only raises; an exception to
    the rule against dynamic attributes)."""

    # not seen by type checkers: they keep refusing unknown attributes
    if not TYPE_CHECKING:

        def __getattr__(self, name):
            # `__dict__`, not the attribute: a copy or an unpickle asks for
            # names before the object is filled
            target = self.__dict__.get("document_class")
            kind = type(self).__name__
            of = f"[{target.__name__}]" if target is not None else ""
            raise LinkNotLoadedError(
                f"{kind!r} object has no attribute {name!r}: a {kind}{of} "
                "that is not loaded is not the document.",
                hint="Read with fetch_links=True, or await "
                "doc.fetch_link(Model.field) on the document that holds the "
                "link. A link whose target is gone stays unloaded.",
            )


class Link(_Unloaded, Generic[T]):
    """A lazy reference to a document of another class: `ref` is the
    `DBRef`, `document_class` the class of the target."""

    def __init__(
        self,
        ref: DBRef | None,
        document_class: type[T],
        *,
        pending_id: Any = None,
    ):
        self._ref: DBRef | None = ref
        self._pending_id: Any = pending_id
        self.document_class = document_class
        # the database of the document that holds this link, when it is known:
        # the target is read from it
        self._database_ref: DatabaseRef | None = None

    def _remember_database(self, ref: DatabaseRef) -> None:
        """Read the target from the database of `ref`: the one the document
        that holds this link was loaded from. A reference, like the one of the
        document: a copy or a pickle of the link does not take the database."""
        self._database_ref = ref

    @property
    def _database(self) -> Any:
        ref = self._database_ref
        return None if ref is None else ref.database

    @classmethod
    def _from_id(cls, ident: Any, document_class: type[T]) -> "Link[T]":
        """A link that holds only the id: its target class is not initialized
        yet, so the collection (and with it the `DBRef`) is not known."""
        return cls(None, document_class, pending_id=ident)

    @property
    def ref(self) -> DBRef:
        """The `DBRef` of the target. A link made from a bare id gets it
        here, from the collection of the target class; while that class is
        not initialized this raises `CollectionNotInitializedError`."""
        if self._ref is None:
            self._ref = DBRef(
                require_collection(self.document_class), self._pending_id
            )
        return self._ref

    @ref.setter
    def ref(self, value: DBRef) -> None:
        self._ref = value

    async def fetch(
        self,
        *,
        fetch_links: bool = False,
        session: AsyncClientSession | None = None,
        with_deleted: bool = False,
        nesting_depth: int | None = None,
        nesting_depths_per_field: dict[str, int] | None = None,
    ) -> Any:
        """Load the target. Gives the document, or this link if the target
        is gone (a soft deleted target counts as gone unless `with_deleted`
        is set).

        The four fetch methods of `Link` (`fetch`, `fetch_one`, `fetch_many`,
        `fetch_list`) take the same arguments by name: `fetch_links` (also
        load the links of the target), `session`, `with_deleted`,
        `nesting_depth` and `nesting_depths_per_field` (how deep the links
        of the target are followed)."""
        model: Any = self.document_class
        found = await model.find_one(
            {"_id": self.ref.id},
            with_children=True,
            fetch_links=fetch_links,
            session=session,
            with_deleted=with_deleted,
            nesting_depth=nesting_depth,
            nesting_depths_per_field=nesting_depths_per_field,
        )._in_database(self._database)
        if found is None:
            await self._check_missing_class_values(
                model, [self.ref.id], self._database, session, with_deleted
            )
            return self
        return found

    @classmethod
    async def fetch_one(
        cls,
        link: "Link[T]",
        *,
        fetch_links: bool = False,
        session: AsyncClientSession | None = None,
        with_deleted: bool = False,
        nesting_depth: int | None = None,
        nesting_depths_per_field: dict[str, int] | None = None,
    ) -> Any:
        """`link.fetch(...)`, written on the class (the same arguments)."""
        return await link.fetch(
            fetch_links=fetch_links,
            session=session,
            with_deleted=with_deleted,
            nesting_depth=nesting_depth,
            nesting_depths_per_field=nesting_depths_per_field,
        )

    @staticmethod
    async def _check_missing_class_values(
        model: Any,
        missing_ids: list[Any],
        database: Any,
        session: AsyncClientSession | None,
        with_deleted: bool,
    ) -> None:
        """Raise `UnknownClassValueError` when a linked row that the scoped
        query skipped carries a class value outside the target's family."""
        if not missing_ids or not binding.family_of(model).inited:
            return
        from beanie._odm.utils.encoder import native_encoder
        from beanie._odm.utils.parsing import check_known_class_value

        settings = model.beanie_model.settings
        collection = (
            database[settings.name]
            if database is not None
            else model.get_pymongo_collection()
        )
        criteria: dict[str, Any] = {"_id": {"$in": missing_ids}}
        for condition in scope_filter(model, link_scope(with_deleted)):
            criteria.update(condition)
        async for row in collection.find(
            native_encoder().encode(criteria),
            projection={settings.class_key: 1},
            session=session,
        ):
            check_known_class_value(model, row)

    @staticmethod
    async def _load_by_class(
        items: list[Any],
        fetch_links: bool,
        session: AsyncClientSession | None,
        with_deleted: bool,
        nesting_depth: int | None = None,
        nesting_depths_per_field: dict[str, int] | None = None,
    ) -> dict[Any, dict[Any, Any]]:
        """Load the targets of the unfetched links among `items`, one query
        for each target class and database (a link reads the database of its
        document). The result is `loaded[(class, database)][id]`."""
        from beanie._odm.queries.find.lookup_pipeline import (
            refuse_unknown_depth_names,
        )

        links = [item for item in items if isinstance(item, Link)]
        # a link that is not ready raises here, before any read
        refs = {id(link): link.ref for link in links}
        loaded: dict[Any, dict[Any, Any]] = {}
        keys = list(
            dict.fromkeys(
                (link.document_class, link._database) for link in links
            )
        )
        models = list(dict.fromkeys(model for model, _ in keys))
        # the dict is shared by the target classes of the batch: each class
        # gets the names it knows, and a name that no class knows is refused
        known_by_model: dict[Any, set[str]] = {
            model: {
                info.field_name
                for info in (model.beanie_links.fields or {}).values()
            }
            for model in models
        }
        if nesting_depths_per_field and fetch_links:
            refuse_unknown_depth_names(
                ", ".join(model.__name__ for model in models),
                set().union(*known_by_model.values()),
                nesting_depths_per_field,
            )
        for model, database in keys:
            query_class: Any = model
            own_depths = (
                {
                    name: depth
                    for name, depth in nesting_depths_per_field.items()
                    if name in known_by_model[model]
                }
                if nesting_depths_per_field
                else nesting_depths_per_field
            )
            ids = [
                refs[id(link)].id
                for link in links
                if link.document_class is model and link._database == database
            ]
            rows = await (
                query_class.find(
                    {"_id": {"$in": ids}},
                    with_children=True,
                    fetch_links=fetch_links,
                    session=session,
                    with_deleted=with_deleted,
                    nesting_depth=nesting_depth,
                    nesting_depths_per_field=own_depths or None,
                )
                ._in_database(database)
                .to_list()
            )
            by_id = {row.id: row for row in rows}
            missing_ids = [ident for ident in ids if ident not in by_id]
            await Link._check_missing_class_values(
                model, missing_ids, database, session, with_deleted
            )
            loaded[model, database] = by_id
        return loaded

    @classmethod
    async def fetch_many(
        cls,
        links: list["Link[T]"],
        *,
        fetch_links: bool = False,
        session: AsyncClientSession | None = None,
        with_deleted: bool = False,
        nesting_depth: int | None = None,
        nesting_depths_per_field: dict[str, int] | None = None,
    ) -> list[Any]:
        """Load many links. One result for each link, in the same order;
        a link that is gone comes back unchanged. A target met twice gives two
        equal documents, not one object. The arguments are those of
        `fetch`."""
        return await cls.fetch_list(
            links,
            fetch_links=fetch_links,
            session=session,
            with_deleted=with_deleted,
            nesting_depth=nesting_depth,
            nesting_depths_per_field=nesting_depths_per_field,
        )

    @classmethod
    async def fetch_list(
        cls,
        links: list[Any],
        *,
        fetch_links: bool = False,
        session: AsyncClientSession | None = None,
        with_deleted: bool = False,
        nesting_depth: int | None = None,
        nesting_depths_per_field: dict[str, int] | None = None,
    ) -> list[Any]:
        """Like `fetch_many`, for a list that may also hold documents that
        are loaded already. Those are passed through untouched."""
        loaded = await cls._load_by_class(
            links,
            fetch_links,
            session,
            with_deleted,
            nesting_depth,
            nesting_depths_per_field,
        )
        used: set[int] = set()
        result: list[Any] = []
        for item in links:
            if not isinstance(item, Link):
                result.append(item)
                continue
            found = loaded.get((item.document_class, item._database), {}).get(
                item.ref.id
            )
            if found is None:
                result.append(item)
                continue
            # a loaded document met again is a copy: equal, not the same
            # object (the same id of another database is another document)
            result.append(deepcopy(found) if id(found) in used else found)
            used.add(id(found))
        return result

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Link):
            return NotImplemented
        return (self.document_class, self._ident()) == (
            other.document_class,
            other._ident(),
        )

    def __hash__(self) -> int:
        return hash((self.document_class, self._ident()))

    def _ident(self) -> Any:
        """The id the link points at; known before the class is initialized,
        which the reference is not."""
        return self._pending_id if self._ref is None else self._ref.id

    def __repr__(self) -> str:
        model: Any = self.document_class
        if self._ref is None and _collection_name(model) is None:
            return f"Link({model.__name__}, {self._pending_id!r})"
        return f"Link({model.__name__}, {self.ref!r})"

    def to_ref(self) -> DBRef:
        return self.ref

    @classmethod
    def __get_pydantic_core_schema__(
        cls, source_type: Any, handler: GetCoreSchemaHandler
    ) -> CoreSchema:
        resolve = _target_resolver("Link", source_type, handler.field_name)

        def validate(value: Any, info: ValidationInfo) -> Any:
            return _validate_link(
                cls,
                resolve(),
                value,
                from_stored=_is_stored_link(info.context),
            )

        return core_schema.with_info_plain_validator_function(
            validate,
            serialization=_DUMP,
        )

    @classmethod
    def __get_pydantic_json_schema__(
        cls, schema: CoreSchema, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        return dict(_LINK_JSON_SCHEMA)


# --------------------------------------------------------------- BackLink


class BackLink(_Unloaded, Generic[T]):
    """The virtual other end of a `Link`: never stored, it holds the class of
    the documents that link here."""

    def __init__(self, document_class: type[T]):
        self.document_class = document_class

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, BackLink):
            return NotImplemented
        return self.document_class is other.document_class

    def __hash__(self) -> int:
        return hash(self.document_class)

    def __repr__(self) -> str:
        target: Any = self.document_class
        return f"BackLink({target.__name__})"

    @classmethod
    def __get_pydantic_core_schema__(
        cls, source_type: Any, handler: GetCoreSchemaHandler
    ) -> CoreSchema:
        resolve = _target_resolver("BackLink", source_type, handler.field_name)

        def validate(value: Any, info: ValidationInfo) -> Any:
            return _validate_back_link(
                cls,
                resolve(),
                value,
                info.mode == "json",
                from_stored=_is_stored_link(info.context),
            )

        return core_schema.with_info_plain_validator_function(
            validate,
            serialization=_DUMP,
        )

    @classmethod
    def __get_pydantic_json_schema__(
        cls, schema: CoreSchema, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        return dict(_BACK_LINK_JSON_SCHEMA)


class LinkStatus(StrEnum):
    """How much of a `LinkList` is loaded: nothing, some of it, all of it."""

    NOT_FETCHED = "NOT_FETCHED"
    PARTIAL = "PARTIAL"
    FETCHED = "FETCHED"


class LinkList(list[Any]):
    """The value of a field that holds a list of links (`list[Link[X]]`, also
    optional, and `list[BackLink[X]]`).

    It is a `list` and keeps its class before and after a fetch. Elements that
    are loaded are documents; the others are still `Link` (or `BackLink`), also
    a link whose target is gone. Two properties read the content each time, so
    they are right after any change of the list:

    - `fetched_count`: how many elements are documents now (not `len()`);
    - `status`: `NOT_FETCHED` when no element is a document, `FETCHED` when
      all are (also for an empty list: nothing is left to load), `PARTIAL` in
      between. A list of back links is loaded whole or not at all.
    """

    __slots__ = ("_loaded",)
    _may_be_partial = True

    def __init__(self, iterable: Any = (), /, *, loaded: bool = True) -> None:
        super().__init__(iterable)
        # an empty list of back links says nothing by itself: it is the default
        # of a document that was read without its links, and also the answer
        # of a fetch that found no one. The document says which one it is.
        self._loaded = loaded

    @property
    def fetched_count(self) -> int:
        return sum(1 for item in self if not isinstance(item, Link | BackLink))

    @property
    def status(self) -> LinkStatus:
        if not self:
            return (
                LinkStatus.FETCHED if self._loaded else LinkStatus.NOT_FETCHED
            )
        count = self.fetched_count
        if count == len(self):
            return LinkStatus.FETCHED
        if count and self._may_be_partial:
            return LinkStatus.PARTIAL
        return LinkStatus.NOT_FETCHED


class BackLinkList(LinkList):
    """The value of a field that holds a list of back links
    (`list[BackLink[X]]`). It has the interface of `LinkList`, but it is loaded
    whole or not at all, so `status` is `NOT_FETCHED` or `FETCHED`, never
    `PARTIAL`. A list that is not loaded holds the placeholder `BackLink` (or
    is empty, when the field has a default); it is `FETCHED` when the document
    was loaded with its links, also when nobody points to the document."""

    __slots__ = ()
    _may_be_partial = False
